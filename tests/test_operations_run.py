"""Run the operations playbooks with ansible-playbook against stand-in machines; nothing contacts a host."""

import ctypes
import ctypes.util
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

import test_playbook_contracts as contracts

ROOT = Path(__file__).resolve().parents[1]

# Every command that a stand-in machine answers itself. Beside the machine's folder, "calls" lists what
# ran, with its arguments. In the folder, "shadow" holds the account's hash, and a file named after a
# command holds what it prints: "systemctl", or "systemctl --state=failed" for a call with that argument.
# With ".stderr" at its end it goes to standard error, and with ".fails" the command fails with it. The
# machine is switched off while it has a file "off", which "chpasswd.last" makes when that command is done.
# With "chpasswd.cuts" the connection ends while that command runs, after it has written the hash.
COMMAND = '''#!{python}
import ctypes
import ctypes.util
import os
from pathlib import Path
import sys

name, machine = Path(sys.argv[0]).name, Path(sys.argv[0]).resolve().parent.parent
shadow = machine / "shadow"
with (machine.parent / "calls").open("a") as calls:
    print(machine.name, name, *sys.argv[1:], file=calls)


def line():
    """One line of standard input. What follows it belongs to the command that sudo runs."""
    text = b""
    while (byte := os.read(0, 1)) not in (b"", b"\\n"):
        text += byte
    return text


def accepts(password):
    crypt = ctypes.CDLL(ctypes.util.find_library("crypt")).crypt
    crypt.restype = ctypes.c_char_p
    return crypt(password, shadow.read_bytes()) == shadow.read_bytes()


proof = name == "sudo" and "-v" in sys.argv
if name == "sudo" and not proof:
    # How Ansible becomes root: -p has the prompt it waits for, and the command follows the account.
    while "-p" in sys.argv:
        sys.stderr.write(sys.argv[sys.argv.index("-p") + 1])
        sys.stderr.flush()
        if accepts(line()):
            break
        print("Sorry, try again.", file=sys.stderr, flush=True)
    command = sys.argv[sys.argv.index("root") + 1:]
    os.execvp(command[0], command)
if (machine / (name + ".fails")).exists():
    sys.exit((machine / (name + ".fails")).read_text())
if proof and not accepts(line()):
    sys.exit("sudo: 1 incorrect password attempt")
if name == "chpasswd":
    shadow.write_bytes(line().split(b":", 1)[1])
    if (machine / "chpasswd.last").exists():
        (machine / "off").touch()
    if (machine / "chpasswd.cuts").exists():
        (machine / "cut").touch()
for text in [*(name + " " + argument for argument in sys.argv[1:]), name]:
    if (machine / text).is_file():
        print((machine / text).read_text(), end="")
        break
if (machine / (name + ".stderr")).exists():
    print((machine / (name + ".stderr")).read_text(), end="", file=sys.stderr)
'''


def hashed(password, setting=b"$6$rounds=5000$standin"):
    crypt = ctypes.CDLL(ctypes.util.find_library("crypt")).crypt
    crypt.restype = ctypes.c_char_p
    return crypt(password.encode(), setting)


@unittest.skipUnless(shutil.which("ansible-playbook") and os.access("/usr/bin/python3", os.X_OK),
                     "needs ansible-playbook, as CI installs it, and /usr/bin/python3")
class StandInMachines(unittest.TestCase):
    """Three machines in Lab, each a folder with the commands that a playbook runs there."""

    NAMES = ("web1", "web2", "web3")
    COMMANDS = ("sudo", "passwd", "chpasswd", "chage", "df", "systemctl", "timedatectl", "rpm", "dnf")
    FACTS = {"ansible_distribution": "AlmaLinux", "ansible_distribution_version": "9.8", "ansible_os_family": "RedHat",
             "ansible_distribution_major_version": "9", "ansible_service_mgr": "systemd", "ansible_kernel": "5.14.0-687.el9"}
    # What a machine in good order answers.
    ANSWERS = {"df": "1M-blocks  Used Avail Use% Mounted on\n 19940 4567 14340 25% /\n 1014 300 714 30% /boot\n",
               "timedatectl": "NTP=yes\nNTPSynchronized=yes\n", "rpm": "1798000000 5.14.0-687.el9\n",
               "dnf.stderr": "Last metadata expiration check: 0:30:12 ago on Fri Dec 25 07:29:48 2026.\n",
               "chage": "Password expires\t\t\t\t\t: never\n", "passwd": "svc_ansible PS 2026-12-01 1 60 7 35\n"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name).resolve()
        self.lab, self.machines = self.work / "lab", self.work / "machines"
        shutil.copytree(ROOT / "playbooks", self.lab / "playbooks")
        shutil.copy(ROOT / "ansible.cfg", self.lab)
        (self.work / "modules").mkdir()
        (self.work / "modules" / "dnf.py").write_text("")
        (self.work / "report.py").write_text(contracts.REPORT_FACTS)
        (self.work / "facts.json").write_text(json.dumps(self.FACTS))
        for name in self.NAMES:
            commands = self.machines / name / "bin"
            commands.mkdir(parents=True)
            for command in self.COMMANDS:
                (commands / command).write_text(COMMAND.format(python=sys.executable))
                (commands / command).chmod(0o755)
            self.answers(name, **self.ANSWERS)
            interpreter = self.machines / name / "python"
            python, report, facts = (shlex.quote(str(path)) for path in
                                     (sys.executable, self.work / "report.py", self.work / "facts.json"))
            interpreter.write_text(f"#!/bin/bash\nset -o pipefail\nexport PATH={shlex.quote(str(commands))}:$PATH "
                                   f"PYTHONPATH={shlex.quote(str(self.work / 'modules'))}\n"
                                   f'{python} "$@" | {python} -I {report} {facts}\n')
            interpreter.chmod(0o755)
        # The last two arguments of ssh are the machine and the command for it. A real one hands over nothing of
        # the environment that Ansible runs in.
        (self.work / "ssh").write_text(f"""#!/bin/sh
for argument; do machine=$command command=$argument; done
if [ -e {shlex.quote(str(self.machines))}/"$machine"/off ]; then
  echo 'ssh: connect to host port 22: No route to host' >&2; exit 255
fi
env -i PATH="$PATH" HOME="$HOME" /bin/sh -c "$command"
code=$?
if [ -e {shlex.quote(str(self.machines))}/"$machine"/cut ]; then
  rm {shlex.quote(str(self.machines))}/"$machine"/cut; touch {shlex.quote(str(self.machines))}/"$machine"/off
  echo 'Connection closed by remote host' >&2; exit 255
fi
exit $code
""")
        (self.work / "ssh").chmod(0o755)
        self.inventory()

    def answers(self, name, **texts):
        for file, text in texts.items():
            (self.machines / name / file).write_text(text)

    def inventory(self, off=(), **variables):
        lines = ["[lab]"]
        for name in self.NAMES:
            machine = self.machines / name
            (machine / "off").unlink(missing_ok=True)
            if name in off:
                (machine / "off").touch()
            lines.append(f"{name} ansible_ssh_executable={self.work}/ssh ansible_python_interpreter={machine}/python "
                         f"ansible_become_exe={machine}/bin/sudo {variables.get(name, '')}")
        (self.lab / "lab.ini").write_text("\n".join(lines) + "\n")

    def run_playbook(self, playbook, *options, limit="lab", **environment):
        result = subprocess.run(["ansible-playbook", "-i", "lab.ini", f"playbooks/{playbook}", "--limit", limit, *options],
                                env=dict(os.environ, HOME=str(self.work), ANSIBLE_CONFIG=str(self.lab / "ansible.cfg"),
                                         **environment),
                                cwd=self.lab, capture_output=True, text=True, timeout=180)
        return result.returncode, result.stdout + result.stderr

    def calls(self, *commands):
        """What ran on the machines, in order, as the machine and the command."""
        log = self.machines / "calls"
        lines = [line.split(" ", 2) for line in log.read_text().splitlines()] if log.exists() else []
        return [" ".join(line[:2]) for line in lines if not commands or line[1] in commands]


@unittest.skipUnless(shutil.which("ansible-playbook") and os.access("/usr/bin/python3", os.X_OK),
                     "needs ansible-playbook, as CI installs it, and /usr/bin/python3")
class LoginFactTests(unittest.TestCase):
    def test_the_login_is_the_one_ansible_uses_also_where_an_inventory_switches_sudo_on(self):
        """A variable beats the keyword become: false, and then user_id named root and the STIG list checked root's password."""
        task = next(task for task in yaml.safe_load((ROOT / "playbooks/tasks/preflight.yml").read_text())
                    if task["name"] == "Gather operating-system facts")
        with tempfile.TemporaryDirectory() as work:
            Path(work, "ansible.cfg").touch()
            Path(work, "inventory").write_text("[lab]\nhere ansible_connection=local ansible_python_interpreter=/usr/bin/python3\n"
                                               "[lab:vars]\nansible_become=true\nansible_become_exe=/bin/false\n")
            Path(work, "play.yml").write_text(yaml.safe_dump([{"hosts": "lab", "gather_facts": False, "tasks": [
                task, {"ansible.builtin.debug": {"msg": "login {{ ansible_facts['user_id'] }}."}}]}]))
            done = subprocess.run(["ansible-playbook", "-i", f"{work}/inventory", f"{work}/play.yml"], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "HOME": work, "ANSIBLE_LOCAL_TEMP": f"{work}/tmp", "ANSIBLE_CONFIG": f"{work}/ansible.cfg",
                                       "ANSIBLE_REMOTE_TEMP": f"{work}/remote"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"login {pwd.getpwuid(os.getuid()).pw_name}.", done.stdout)


class HealthReportTests(StandInMachines):
    """report.yml ends green, or in error for the machines that need attention when that was asked for."""

    def report(self, **variables):
        # The memory of the machine that runs the tests is no matter here.
        code, output = self.run_playbook("operations/report.yml", "-e", json.dumps({"report_memory_limit": 101, **variables}))
        return code, output, dict(re.findall(r'"msg": "(web\d): (.*)"', output))

    def test_the_job_ends_in_error_only_when_that_was_asked_for_and_after_every_report(self):
        # The file system of the audit log, which a report on / and /var would not see.
        self.answers("web1", df=self.ANSWERS["df"] + "  5110  4900   210  96% /var/log/audit\n")
        self.answers("web2", dnf="bash.x86_64\nkernel-core.x86_64\n")
        self.answers("web3", **{"systemctl --state=failed": "nginx.service loaded failed failed nginx\n"})
        verdicts = {"web1": "needs attention: file system /var/log/audit 96% full",
                    "web2": "needs attention: 2 package update(s) pending", "web3": "needs attention: 1 failed systemd unit(s)"}
        code, output, said = self.report()
        self.assertEqual((code, said), (0, verdicts), output)
        # For a daily run with a message, where the updates wait for the weekly Patch.
        verdicts["web2"] = "OK"
        code, output, said = self.report(report_attention_fails=True, report_update_limit=0)
        self.assertEqual((code, said), (2, verdicts), output)
        self.assertIn("Pending package updates: 2 (package data 0 d 0 h old)", output)
        self.assertEqual(sorted(re.findall(r"\[(web\d)\]: FAILED!", output)), ["web1", "web3"])
        # The reasons come last, after the report of every machine, and one machine does not stop another's.
        self.assertLess(output.rindex('"web2: OK"'), output.index("FAILED!"))
        self.assertIn("web1 needs attention: file system /var/log/audit 96% full", output[output.index("FAILED!"):])
        self.assertRegex(output, r"web2 +: .*failed=0")
        # A machine that is off fails as before, and the others report. A survey hands the setting over as text.
        self.inventory(off=("web2",))
        code, output, said = self.report(report_attention_fails="true")
        self.assertNotEqual(code, 0)
        self.assertEqual(said, {name: verdicts[name] for name in ("web1", "web3")}, output)


class PatchStopTests(StandInMachines):
    """patch.yml goes on to the next machine only while the services of this one still run."""

    def test_a_service_that_no_longer_runs_ends_the_run_before_the_next_machine(self):
        # The real start and end of the playbook, with a harmless task in place of the updates.
        lesson = self.lab / "playbooks/patching/patch.yml"
        play, = yaml.safe_load(lesson.read_text())
        play["pre_tasks"] = [contracts.named(play["pre_tasks"], name) for name in ("Require the controller", "List the units")]
        play["tasks"] = [{"name": "Stand in for the updates", "ansible.builtin.debug": {"msg": "updated {{ inventory_hostname }}"}},
                         *play["tasks"][-1:]]
        lesson.write_text(yaml.safe_dump([play], sort_keys=False))
        active = "  nginx.service loaded active running nginx\n  NetworkManager-wait-online.service loaded active exited Wait\n"
        wait = "● NetworkManager-wait-online.service loaded failed failed Wait\n"
        for name in self.NAMES:
            self.answers(name, **{"systemctl --state=active": active, "systemctl": "degraded\n"})
        # On the first machine nothing broke: mcelog has failed from its first start on, as on Azure's image of RHEL,
        # so it is not in the list from before the updates. The other one only waits for the network.
        self.answers("web1", **{"systemctl --state=failed": "● mcelog.service loaded failed failed Machine Check\n" + wait})
        self.answers("web2", **{"systemctl --state=failed": "● nginx.service loaded failed failed nginx\n" + wait})
        code, output = self.run_playbook("patching/patch.yml", "--check")
        self.assertEqual((code, self.calls()), (0, []), output)
        code, output = self.run_playbook("patching/patch.yml")
        self.assertNotEqual(code, 0)
        self.assertEqual(re.findall(r'"msg": "updated (web\d)"', output), ["web1", "web2"])
        self.assertIn("web2 has its updates, and these ran before them and have failed since: nginx.service. Look at them there "
                      "with systemctl status before the next machine gets the same updates.", output)
        self.assertIn("The patch job stopped: web2 failed or did not answer, and the error above says why. Not started: web3.",
                      output)


class SudoPasswordTests(StandInMachines):
    """password.yml gives every machine one password, or stops before the first change."""

    FORMER, NEW = "0ld-one-of-the-lab", "f1fteen+ {{ 1 + 1 }} $HOME '\"\\ ü"

    def setUp(self):
        super().setUp()
        self.former = hashed(self.FORMER)
        for name in self.NAMES:
            (self.machines / name / "shadow").write_bytes(self.former)
            self.answers(name, chage="Password expires\t\t\t\t\t: 2027-02-25\n")
        (self.work / "become").write_text(self.FORMER + "\n")

    def job(self, *options, entries=(NEW, NEW), **arguments):
        environment = dict(zip(("NEW_SUDO_PASSWORD", "NEW_SUDO_PASSWORD_AGAIN"), entries))
        code, output = self.run_playbook("operations/password.yml", "--become-password-file", str(self.work / "become"),
                                         *options, **arguments, **environment)
        # Neither a password nor its hash is in the log or in the arguments of a command, whatever happens.
        log = self.machines / "calls"
        for text in (output, log.read_text() if log.exists() else ""):
            for secret in (self.FORMER, "f1fteen", "$6$", *filter(None, entries)):
                self.assertNotIn(secret, text)
        return code, output

    def holds(self, password):
        """The machines whose account has this password."""
        shadows = {name: (self.machines / name / "shadow").read_bytes() for name in self.NAMES}
        return [name for name, shadow in shadows.items() if hashed(password, shadow) == shadow]

    def test_the_run_dialog_hands_over_what_the_playbook_reads(self):
        text = (ROOT / "playbooks/operations/password.yml").read_text()
        prompt = contracts.load("seed-semaphore").SUDO_PASSWORD_PROMPT
        self.assertEqual({field["name"] for field in prompt}, set(re.findall(r"builtin\.env', '(\w+)'", text)))
        for field in prompt:
            # Without the target Semaphore passes the answer as an extra variable, in the process list.
            self.assertEqual((field["type"], field["target"], field["required"]), ("secret", "env", True))
        tasks = [task for play in yaml.safe_load(text) for task in contracts.walk(play["tasks"])]
        for task in tasks:
            if re.search(r"\bpassword_(new|again)\b", json.dumps(task)):
                with self.subTest(task=task["name"]):
                    self.assertIs(task["no_log"], True)
        # After the change the password that Semaphore holds is the former one, so nothing may use sudo any more.
        self.assertEqual([task["name"] for task in tasks if task.get("become")],
                         ["Use sudo with the present password", "Set the password"])

    def test_every_machine_gets_it_and_proves_it_before_the_next_one(self):
        # With the details that a debug run shows, which job() searches for the passwords and their hashes.
        code, output = self.job("-vvv")
        self.assertEqual(code, 0, output)
        self.assertEqual((self.holds(self.NEW), self.holds(self.FORMER)), (list(self.NAMES), []))
        # First every machine shows that the present password works. Then one after the other gets the new one and
        # has to take it. sudo runs twice for that: to become root, and for the proof.
        calls = self.calls("passwd", "chpasswd", "sudo")
        self.assertEqual(sorted(calls[:6]), sorted(f"{name} {command}" for name in self.NAMES for command in ("sudo", "passwd")))
        self.assertEqual(calls[6:], [f"{name} {command}" for name in self.NAMES for command in ("sudo", "chpasswd", "sudo")])
        self.assertEqual(output.count(": sudo takes the password you typed. Its last day is 2027-02-25."), 3)
        self.assertTrue(output.rstrip().endswith("""Every selected machine has the password you typed: web1, web2, web3.
If it is the present one, nothing is left to do. If it is a new one, first run this job for every other machine with the \
same Sudo Credentials, in Lab and in Prod. Then store it in Semaphore, before any other job runs: under Key Store, or for \
the key Target sudo password on the controller, in the guide's folder, with
    sudo python3.12 controller/lab-sudo.py --replace"""), output[-900:])

    def test_the_present_password_starts_its_days_anew(self):
        code, output = self.job(entries=(self.FORMER, self.FORMER), limit="lab,!web2")
        self.assertEqual((code, self.holds(self.FORMER)), (0, list(self.NAMES)), output)
        changed = [name for name in self.NAMES if (self.machines / name / "shadow").read_bytes() != self.former]
        self.assertEqual(changed, ["web1", "web3"])

    def test_a_machine_that_is_off_ends_the_run_before_the_first_change(self):
        self.inventory(off=("web2", "web3"))
        code, output = self.job()
        self.assertNotEqual(code, 0)
        self.assertIn("No route to host", output)
        self.assertTrue(output.rstrip().endswith(
            "The password job stopped, and the error above says why. No machine was changed. To renew the present password "
            "without web2, web3, run the job with Limit lab,!web2,!web3."), output[-600:])
        # Ansible goes on to the second play when a machine does not answer, but with none of the others.
        self.assertEqual((self.holds(self.NEW), self.calls("chpasswd")), ([], []))

    def test_a_machine_with_another_password_ends_the_run_before_the_first_change(self):
        (self.machines / "web3" / "shadow").write_bytes(hashed("somebody changed this one"))
        code, output = self.job()
        self.assertNotEqual(code, 0)
        self.assertRegex(output, r"\[web3\]: FAILED! .*Incorrect sudo password")
        self.assertTrue(output.rstrip().endswith("No machine was changed."), output[-600:])
        self.assertEqual((self.holds(self.NEW), self.calls("chpasswd")), ([], []))

    def test_the_entries_are_checked_before_any_connection(self):
        for entries, problem in (((self.NEW, self.NEW + " "), "The two entries differ."),
                                 (("fourteen chars", "fourteen chars"), "The password has fewer than 15 characters"),
                                 (("a" * 129, "a" * 129), "The password is longer than 128 bytes."),
                                 # Counted in bytes, as sudo counts: 65 letters of two bytes each.
                                 (("é" * 65, "é" * 65), "The password is longer than 128 bytes.")):
            with self.subTest(problem=problem):
                code, output = self.job(entries=entries)
                self.assertNotEqual(code, 0)
                self.assertRegex(output, re.escape(problem) + r"[^\n]* Nothing was changed\.")
                # Said once, however many machines the run selects.
                self.assertEqual((output.count("FAILED!"), self.calls()), (1, []), output)
                self.assertNotIn("Gather operating-system facts", output)

    def test_the_longest_password_that_is_allowed_is_set(self):
        # 128 bytes, here 64 letters of two bytes each. One byte more is refused above, before any connection.
        longest = "é" * 64
        code, output = self.job(entries=(longest, longest))
        self.assertEqual(code, 0, output)
        self.assertEqual((self.holds(longest), self.holds(self.FORMER)), (list(self.NAMES), []))

    def test_a_password_in_a_file_of_the_inventory_is_refused(self):
        # Each of the three names that the sudo plugin reads.
        for variable in ("ansible_become_password", "ansible_become_pass", "ansible_sudo_pass"):
            with self.subTest(variable=variable):
                self.inventory(web2=f"{variable}=its-own")
                code, output = self.job()
                self.assertNotEqual(code, 0)
                self.assertIn("web2 has a sudo password of its own in the inventory", output)
                self.assertEqual(self.calls(), [])

    def test_sudo_switched_on_in_the_inventory_does_not_reach_the_proof(self):
        """ansible_become=true beats the play's keyword. The proof then ran as root, with the former password."""
        self.inventory(web1="ansible_become=true")
        code, output = self.job()
        self.assertEqual(code, 0, output)
        self.assertEqual((self.holds(self.NEW), self.holds(self.FORMER)), (list(self.NAMES), []))
        # As on every other machine: sudo to become root for chpasswd, then sudo once, for the proof.
        calls = self.calls("passwd", "chpasswd", "sudo")
        self.assertEqual(calls[6:], [f"{name} {command}" for name in self.NAMES for command in ("sudo", "chpasswd", "sudo")])
        proof = [line for line in (self.machines / "calls").read_text().splitlines() if line.startswith("web1 sudo -k")]
        self.assertEqual(len(proof), 1, proof)

    def test_a_run_that_stops_names_the_machines_that_are_done(self):
        self.answers("web2", **{"chpasswd.fails": "chpasswd: cannot lock /etc/passwd; try again later."})
        code, output = self.job()
        self.assertNotEqual(code, 0)
        self.assertIn("The password was not set on web2, which still has the former one. chpasswd said: chpasswd: cannot "
                      "lock /etc/passwd; try again later.", output)
        self.assertTrue(output.rstrip().endswith(
            "The password job stopped, and the error above says why. web1 got the password you typed, web2, web3 did not. "
            "Repair the cause, then run the job again with the same password and Limit lab,!web1. Store a new password in "
            "Semaphore only after that, because the job needs the former one until then."), output[-600:])
        self.assertEqual((self.holds(self.NEW), self.holds(self.FORMER)), (["web1"], ["web2", "web3"]))
        # As the message says: the others get the same password, with the former one still in Semaphore.
        (self.machines / "web2" / "chpasswd.fails").unlink()
        code, output = self.job(limit="lab,!web1")
        self.assertEqual((code, self.holds(self.NEW)), (0, list(self.NAMES)), output)

    def test_a_machine_whose_sudo_does_not_take_it_ends_the_run(self):
        self.answers("web2", **{"sudo.fails": "sudo: account validation failure, is your account locked?"})
        code, output = self.job()
        self.assertNotEqual(code, 0)
        self.assertIn("The password was set on web2, but sudo there does not take it: sudo: account validation failure", output)
        self.assertIn("web1, web2 got the password you typed, web3 did not.", output)
        self.assertEqual(self.holds(self.FORMER), ["web3"])

    def test_a_machine_that_goes_off_half_way_ends_the_run_there(self):
        # Right after its password was set, so nobody has tried it yet.
        self.answers("web2", **{"chpasswd.last": ""})
        code, output = self.job()
        self.assertNotEqual(code, 0)
        self.assertRegex(output, r"\[web2\]: UNREACHABLE!")
        self.assertIn("web1, web2 got the password you typed, web3 did not.", output)
        self.assertEqual((self.holds(self.NEW), self.holds(self.FORMER)), (["web1", "web2"], ["web3"]))

    def test_a_connection_that_ends_while_the_password_is_set_leaves_that_machine_open(self):
        # The hash is written, and no answer comes back: nobody knows which password the machine has.
        self.answers("web2", **{"chpasswd.cuts": ""})
        code, output = self.job()
        self.assertNotEqual(code, 0)
        self.assertRegex(output, r"\[web2\]: UNREACHABLE!")
        self.assertIn("web1 got the password you typed, web3 did not. web2 stopped answering while the password was being "
                      "set there and may have either one: try sudo there with both before you go on. Repair the cause, then "
                      "run the job again with the same password and Limit lab,!web1,!web2. Store a new password in "
                      "Semaphore only after that, because the job needs the former one until then.", output)
        self.assertEqual((self.holds(self.NEW), self.holds(self.FORMER)), (["web1", "web2"], ["web3"]))

    def test_a_dry_run_looks_at_every_machine_and_sets_nothing(self):
        code, output = self.job("--check")
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("answers, and sudo there takes the present password."), 3)
        self.assertEqual((self.holds(self.FORMER), self.calls("chpasswd")), (list(self.NAMES), []))
        # Nor does it say so, at the machine or in the last lines.
        self.assertNotRegex(output, "the password you typed(?! for)")

    def test_a_run_that_leaves_out_the_comparison_sets_nothing(self):
        # Without entries that would be an empty password on every machine.
        code, output = self.job("--start-at-task", "Gather operating-system facts", entries=())
        self.assertNotEqual(code, 0)
        self.assertIn("'password_problem' is undefined", output)
        self.assertEqual((self.holds(self.FORMER), self.calls("chpasswd")), (list(self.NAMES), []), output)


if __name__ == "__main__":
    unittest.main()
