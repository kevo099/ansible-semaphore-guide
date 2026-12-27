"""controller/onboard-target.sh, with ssh, scp and sudo simulated, and onboard-linux.sh's options."""

import os
import pty
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from test_update_controller import load


ROOT = Path(__file__).resolve().parents[1]
move = load("move-target")
WRAPPER = ROOT / "controller" / "onboard-target.sh"
ONBOARD = ROOT / "onboard" / "existing" / "onboard-linux.sh"
BASH = shutil.which("bash") or "/bin/bash"
PASSWORD = "correct horse battery"
# A documentation network, assembled so that the repository holds no literal address.
NET = ".".join(("192", "0", "2"))
FIRST, SECOND, REPORTED = f"{NET}.13", f"{NET}.14", f"{NET}.99"
FINGERPRINT = "SHA256:" + "A" * 43

# What onboard-linux.sh prints at the end, as a terminal shows it.
REPORT = ("host: lab-alma (AlmaLinux 9.8)\r\npassword: set from PASSWORD_HASH\r\n"
          "Add this VM on the controller: in the guide's folder, run\r\n"
          "  sudo bash controller/add-target.sh --from-info\r\nthen paste these lines and press Ctrl-D:\r\n"
          f"name=lab-alma\r\naddress={REPORTED}\r\ngroup=enterprise_linux\r\nfingerprint={FINGERPRINT}\r\n")

# FAKE_FAULTS holds words such as login:ADDRESS: that machine, and no other, has that fault.
FAULT = r'''
fault() { local kind=$1 word; shift; for word in ${FAKE_FAULTS:-}; do [[ $word != "$kind:"* || " ${*//@/ } " != *" ${word#*:} "* ]] || return 0; done; return 1; }
'''

FAKE_SSH = r'''#!/bin/bash''' + FAULT + r'''
# Stands in for ssh: logs its arguments and plays the machine's part.
printf '%s\n' "$*" >> "$FAKE_LOG/ssh"
command=${!#}
case "$*" in
  *"-O exit"*) exit 0 ;;
esac
case "$command" in
  *"mktemp -d"*)
    ! fault login "$@" || { echo "ssh: connect to host port 22: Connection refused" >&2; exit 255; }
    ! fault full "$@" || { echo "mktemp: failed to create directory: No space left on device" >&2; exit 1; }
    [[ "$command" == *"mktemp -d /tmp/ansible-onboard.XXXXXXXXXX"* ]] || exit 2
    if [ -n "${FAKE_REMOTE_DIR:-}" ]; then printf '%s\r\n' "$FAKE_REMOTE_DIR"; else mkdir -p "$FAKE_LOG/remote" && printf '%s\r\n' /tmp/ansible-onboard.aB01234567; fi ;;
  *"sudo bash onboard-linux.sh"*)
    printf '%s' "$FAKE_REPORT"
    ! fault script "$@" || { printf 'RESULT: FAILED: AllowUsers does not list svc_ansible\r\n\r\n'; exit 1; }
    ! fault lost "$@" || { printf '[sudo] password for labadmin: '; echo "client_loop: send disconnect: Broken pipe" >&2; exit 255; }
    ! fault cleanup "$@" || { printf 'RESULT: OK\r\n'; exit 1; }
    printf 'RESULT: %s\r\n' "${FAKE_RESULT:-OK}"
    [ "${FAKE_RESULT:-OK}" = OK ] || exit 1 ;;
  *"rm -rf"*) exit 2 ;;
  *) exit 0 ;;
esac
'''

FAKE_SCP = r'''#!/bin/bash
printf '%s\n' "$*" >> "$FAKE_LOG/scp"
[ -z "${FAKE_SCP_FAILS:-}" ] || exit 1
destination=${!#}
[[ "$destination" == *":/tmp/ansible-onboard.aB01234567/" ]] || exit 2
directory="$FAKE_LOG/remote"
for argument in "$@"; do
  [ -f "$argument" ] && cp -p -- "$argument" "$directory" || true
done
'''

FAKE_SSH_KEYGEN = r'''#!/bin/bash
# ssh-keygen reads the account's real known hosts, whatever HOME says: answer -F from the test's own list.
if [ "$1" = -F ]; then
  grep -q -x -F -- "$2" "$FAKE_LOG/known" 2>/dev/null
  exit
fi
exec "$REAL_SSH_KEYGEN" "$@"
'''

FAKE_SUDO = r'''#!/bin/bash''' + FAULT + r'''
# sudo cat KEY prints the service key; sudo bash add-target.sh logs options and input.
if [ "$1" = cat ]; then
  [ -z "${FAKE_NO_KEY:-}" ] || exit 1
  cat "$FAKE_LOG/service-key.pub"
  exit 0
fi
if [ "$1" = python3.12 ]; then
  printf '%s\n' "$*" >> "$FAKE_LOG/check"
  exit "${FAKE_SELECTION_STATUS:-0}"
fi
# sudo -u OWNER -- COMMAND: another administrator looks into the lab folder as its owner.
if [ "$1 $3" = "-u --" ]; then
  printf '%s\n' "$*" >> "$FAKE_LOG/as-owner"
  shift 3
  exec "$@"
fi
printf '%s\n' "$*" >> "$FAKE_LOG/sudo"
cat >> "$FAKE_LOG/add-target-input"
printf -- '---\n' >> "$FAKE_LOG/add-target-input"
if fault add "$@"; then
  echo "Using name=lab-alma group=enterprise_linux"
  echo "lab-alma: retained host_vars found. Checking the destination. Review account settings before Ping."
  echo "Connection conflict for lab-alma. Check host_vars and group_vars." >&2
  echo "a hint in the next line"
  exit 1
fi
echo "Enrollment added lab-alma"
echo "Added by the simulated add-target.sh"
exit "${FAKE_ADD_STATUS:-0}"
'''


def run_in_terminal(arguments, env, typed=(), timeout=60):
    """Run a command with a pseudo-terminal as standard input, typing each line when asked."""
    controller, terminal = pty.openpty()
    process = subprocess.Popen(arguments, stdin=terminal, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                               start_new_session=True)
    os.close(terminal)
    for line in typed:
        os.write(controller, (line + "\n").encode())
    output, _ = process.communicate(timeout=timeout)
    # Drain what the terminal echoed, so closing it cannot block.
    while select.select([controller], [], [], 0)[0]:
        try:
            if not os.read(controller, 4096):
                break
        except OSError:
            break
    os.close(controller)
    return process.returncode, output.decode()


class OnboardTargetTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        work = Path(self.directory.name)
        self.log, self.bin, self.home = work / "log", work / "bin", work / "home"
        for folder in (self.log, self.bin, self.home / ".ssh"):
            folder.mkdir(parents=True)
        for name, text in (("ssh", FAKE_SSH), ("scp", FAKE_SCP), ("sudo", FAKE_SUDO), ("ssh-keygen", FAKE_SSH_KEYGEN)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        subprocess.run(["ssh-keygen", "-q", "-t", "rsa", "-b", "2048", "-N", "", "-C", "ansible-guide",
                        "-f", str(work / "service-key")], check=True)
        shutil.copy(work / "service-key.pub", self.log / "service-key.pub")
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.home), "FAKE_LOG": str(self.log),
                    "FAKE_REPORT": REPORT, "REAL_SSH_KEYGEN": shutil.which("ssh-keygen")}

    def run_wrapper(self, *arguments, typed=None, **extra):
        env = {**self.env, **extra}
        command = [BASH, str(WRAPPER), *arguments]
        if typed is None:
            result = subprocess.run(command, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
            return result.returncode, result.stdout + result.stderr
        return run_in_terminal(command, env, typed)

    def logged(self, name):
        path = self.log / name
        return path.read_text() if path.exists() else ""

    def lab_folder(self, *lines, prod=False):
        """A lab folder of this account with these lines in lab.ini, and with Prod and All as the setup makes them."""
        lab = Path(self.directory.name) / "lab"
        inventories = lab / "inventories"
        inventories.mkdir(parents=True, exist_ok=True)
        inventories.chmod(0o750)
        text = (ROOT / "inventories/lab.ini.example").read_text()
        text = "".join(line for line in text.splitlines(keepends=True) if " ansible_host=" not in line)
        (inventories / "lab.ini").write_text(text.replace("[ubuntu]\n", "\n".join(["[ubuntu]", *lines, ""]), 1))
        if prod:
            (inventories / "prod.ini").write_text(move.PROD)
            move.links(inventories / "all", create=True)
        for file in inventories.glob("*.ini"):
            file.chmod(0o640)
        return lab

    def test_one_machine_is_prepared_and_added_with_the_typed_address(self):
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password")
        self.assertEqual(status, 0, output)
        self.assertIn(f"Prepared and in the inventory: labadmin@{FIRST}", output)
        # Every machine but the first finds the password in Semaphore already. The last sudo of the run is announced.
        self.assertEqual(output.splitlines()[-3:], [
            "Checking which machines Ping selects, which needs sudo here:",
            "Next, only if Semaphore does not have the sudo password yet: sudo python3.12 controller/lab-sudo.py",
            "Then run the Ping and Baseline preview templates."])
        # add-target.sh gets the machine's name, group and fingerprint as data, and the address typed here.
        self.assertEqual(self.logged("sudo").split()[-3:], ["--from-info", "--address", f"{FIRST}"])
        self.assertEqual(self.logged("add-target-input"),
                         f"name=lab-alma\ngroup=enterprise_linux\nfingerprint={FINGERPRINT}\n---\n")
        # The script, the key and nothing else were copied; the remote folder is removed afterwards.
        copied = self.logged("scp")
        self.assertIn("onboard-linux.sh", copied)
        self.assertIn("svc_ansible.pub", copied)
        self.assertNotIn("hash", copied)
        run = [line for line in self.logged("ssh").splitlines() if "onboard-linux.sh" in line][0]
        self.assertIn("sudo bash onboard-linux.sh --keys svc_ansible.pub --controller-address", run)
        self.assertIn('"${SSH_CONNECTION%% *}"', run)
        self.assertNotIn("rm -rf", run)
        self.assertIn("rm -f -- sudo-password.hash svc_ansible.pub onboard-linux.sh", run)
        self.assertIn('trap "cleanup; exit 130" HUP INT TERM', run)
        self.assertRegex(run, r"; status=\$\?; cleanup \|\| exit 1; exit \$status'$")
        self.assertIn(" -t ", " " + run)

    def sent_command(self):
        """What the wrapper asked the machine to run, after a run that left the copied files in place."""
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password")
        self.assertEqual(status, 0, output)
        run = [line for line in self.logged("ssh").splitlines() if "onboard-linux.sh" in line][0]
        # Map the simulated target's private directory into this test's temporary root.
        command = run[run.index("sh -c 'cleanup()"):]
        return command.replace("/tmp/ansible-onboard.aB01234567", str(self.log / "remote"))

    def machine(self, sudo_body):
        """A PATH whose sudo is a stand-in, and the environment sshd gives a command."""
        there = Path(self.directory.name) / "there"
        there.mkdir(exist_ok=True)
        (there / "sudo").write_text(f"#!/bin/sh\n{sudo_body}\n")
        (there / "sudo").chmod(0o755)
        return {"PATH": f"{there}:{os.environ['PATH']}", "SSH_CONNECTION": f"{NET}.1 50000 {FIRST} 22",
                "SEEN": str(self.log / "seen")}

    def test_the_command_sent_runs_as_written_in_a_real_shell(self):
        # sshd hands the command to the account's shell; the stand-in for ssh never did.
        command = self.sent_command()
        remote = self.log / "remote"
        for shell in filter(shutil.which, ("sh", "bash", "dash")):
            with self.subTest(shell=shell):
                remote.mkdir(exist_ok=True)
                (remote / "sudo-password.hash").write_text("left behind\n")
                env = self.machine('pwd > "$SEEN"; printf "%s\\n" "$@" >> "$SEEN"; exit 7')
                result = subprocess.run([shell, "-c", command], env=env, capture_output=True, text=True, timeout=30)
                # The script's own exit status comes back, it ran in the folder with its
                # options whole, and the folder is gone.
                self.assertEqual(result.returncode, 7, result.stderr)
                self.assertEqual(self.logged("seen").splitlines(), [
                    str(remote), "bash", "onboard-linux.sh", "--keys", "svc_ansible.pub",
                    "--controller-address", f"{NET}.1"])
                self.assertFalse(remote.exists())

    def test_ctrl_c_at_the_machines_sudo_prompt_still_removes_the_folder(self):
        command = self.sent_command()
        remote = self.log / "remote"
        for shell in filter(shutil.which, ("sh", "bash", "dash")):
            with self.subTest(shell=shell):
                remote.mkdir(exist_ok=True)
                (remote / "sudo-password.hash").write_text("left behind\n")
                (self.log / "seen").unlink(missing_ok=True)
                env = self.machine('echo waiting > "$SEEN"; exec sleep 30')
                # A new session, as under sshd, and Ctrl-C reaches the whole foreground group.
                process = subprocess.Popen([shell, "-c", command], env=env, start_new_session=True,
                                           preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    for _ in range(100):
                        if (self.log / "seen").exists():
                            break
                        time.sleep(0.05)
                    os.killpg(process.pid, signal.SIGINT)
                    # The account's shell runs the command: bash becomes it and reports 130;
                    # dash stays its parent and dies of the signal, and the command still
                    # cleans up behind it.
                    self.assertIn(process.wait(timeout=20), (130, -signal.SIGINT))
                    for _ in range(100):
                        if not remote.exists():
                            break
                        time.sleep(0.05)
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                self.assertFalse(remote.exists())

    def test_replaced_remote_folder_is_neither_run_nor_cleaned_through_a_link(self):
        command = self.sent_command()
        remote = self.log / "remote"
        moved = remote.rename(self.log / "preserve")
        remote.symlink_to(moved, target_is_directory=True)
        result = subprocess.run(["sh", "-c", command], env=self.machine('echo ran > "$SEEN"'),
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.log / "seen").exists())
        self.assertTrue((moved / "onboard-linux.sh").exists())
        self.assertTrue(remote.is_symlink())

    def test_cleanup_keeps_unrelated_files_and_stops_enrollment(self):
        command = self.sent_command()
        remote = self.log / "remote"
        (remote / "unrelated").write_text("keep")
        (remote / "sudo-password.hash").write_text("test")
        result = subprocess.run(["sh", "-c", command], env=self.machine("exit 0"),
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([p.name for p in remote.iterdir()], ["unrelated"])

    def test_a_failed_run_asks_once_more_for_the_folder_to_be_removed(self):
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", FAKE_RESULT="FAILED: run as root")
        self.assertEqual(status, 1, output)
        last = self.logged("ssh").splitlines()[-2]
        self.assertIn("BatchMode=yes", last)
        self.assertIn("rmdir -- /tmp/ansible-onboard.aB01234567", last)
        self.assertNotIn("rm -rf", last)

    def test_an_ipv6_address_is_copied_to_in_brackets(self):
        address = ":".join(("2001", "db8", "", "5"))
        status, output = self.run_wrapper(f"labadmin@{address}", "--keep-password")
        self.assertEqual(status, 0, output)
        self.assertRegex(self.logged("scp").splitlines()[-1], rf" labadmin@\[{address}\]:/tmp/ansible-onboard\.aB01234567/$")
        self.assertTrue((self.log / "remote" / "onboard-linux.sh").exists())
        # ssh and add-target.sh take the address as typed.
        self.assertIn(f" labadmin@{address} ", self.logged("ssh"))
        self.assertEqual(self.logged("sudo").split()[-3:], ["--from-info", "--address", address])

    def test_an_entra_id_login_keeps_its_own_at_sign(self):
        login, address = "first.last@corp.example", ":".join(("2001", "db8", "", "5"))
        for target, given, copied_to in ((FIRST, FIRST, f"{login}@{FIRST}"), (address, address, f"{login}@[{address}]")):
            with self.subTest(target=target):
                status, output = self.run_wrapper(f"{login}@{target}", "--keep-password")
                self.assertEqual(status, 0, output)
                self.assertIn(f"Prepared and in the inventory: {login}@{target}", output)
                self.assertEqual(self.logged("sudo").split()[-3:], ["--from-info", "--address", given])
                self.assertIn(f" {copied_to}:/tmp/ansible-onboard.aB01234567/", self.logged("scp"))
        self.assertIn("Repeated address", self.run_wrapper(f"{login}@{FIRST}", f"labadmin@{FIRST}", "--keep-password")[1])
        # Some organizations use employee numbers.
        self.assertEqual(self.run_wrapper(f"4711@corp.example@{FIRST}", "--keep-password")[0], 0)
        self.assertEqual(self.run_wrapper(f"-oProxyCommand=x@{FIRST}", "--keep-password")[0], 2)

    def test_an_unknown_host_is_asked_for_its_rsa_key_and_a_known_one_is_not(self):
        self.run_wrapper(f"labadmin@{FIRST}", "--keep-password")
        self.assertIn("HostKeyAlgorithms=rsa-sha2-512,rsa-sha2-256", self.logged("ssh"))
        (self.log / "ssh").unlink()
        (self.log / "known").write_text(f"{FIRST}\n")
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password")
        self.assertEqual(status, 0, output)
        self.assertNotIn("HostKeyAlgorithms", self.logged("ssh"))
        self.assertNotIn("has not connected", output)

    def test_one_check_per_batch_and_selection_errors_are_reported_after_save(self):
        status, output = self.run_wrapper(f"labadmin@{FIRST}", f"ops@{SECOND}", "--keep-password",
                                          FAKE_SELECTION_STATUS="1")
        self.assertEqual(status, 1, output)
        self.assertIn("Inventory and trust saved", output)
        self.assertIn("Recheck without repeating onboarding", output)
        self.assertEqual(len(self.logged("check").splitlines()), 1)
        for address in (FIRST, SECOND):
            self.assertIn(f"--expect lab-alma={address}", self.logged("check"))

    def test_name_replaces_the_machines_own_name(self):
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", "--name", "lab-rocky",
                                          "--lab-dir", "/srv/ansible-lab")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.logged("sudo").split()[-7:],
                         ["--from-info", "--address", f"{FIRST}", "--name", "lab-rocky", "--lab-dir", "/srv/ansible-lab"])
        self.assertNotIn("name=", self.logged("add-target-input"))

    def test_reserved_aliases_stop_before_ssh_even_without_prod(self):
        for name in ("localhost", "127.0.0.1", "ALL", "ungrouped", "LAB.", "ubuntu", "enterprise_linux",
                     "Prod", "prod_ubuntu", "PROD_ENTERPRISE_LINUX.."):
            with self.subTest(name=name):
                status, output = self.run_wrapper(f"ubuntu@{FIRST}", "--name", name, "--keep-password",
                                                  FAKE_NO_KEY="1")
                self.assertEqual(status, 2, output)
                self.assertIn("Reserved inventory name", output)
                for program in ("ssh", "scp", "sudo"):
                    self.assertEqual(self.logged(program), "")

    def test_cloud_aliases_pass_to_add_target_unchanged(self):
        for alias in ("ip-192-0-2-5", "i-0123456789abcdef0", "Prod-web"):
            with self.subTest(alias=alias):
                status, output = self.run_wrapper(f"ubuntu@{FIRST}", "--keep-password", "--name", alias)
                self.assertEqual(status, 0, output)
                self.assertEqual(self.logged("sudo").split()[-2:], ["--name", alias])

    def test_the_password_is_asked_once_and_only_its_hash_travels(self):
        status, output = self.run_wrapper(f"labadmin@{FIRST}", f"ops@{SECOND}", typed=[PASSWORD, PASSWORD])
        self.assertEqual(status, 0, output)
        self.assertEqual(output.count("Sudo password for svc_ansible"), 1)
        self.assertIn("If Semaphore has it already, type exactly that one. For the first machine choose it now,", output)
        stored = (self.log / "remote" / "sudo-password.hash")
        self.assertRegex(stored.read_text().strip(), r"^\$6\$[./A-Za-z0-9]{1,16}\$[./A-Za-z0-9]{86}$")
        self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
        for name in ("ssh", "scp", "sudo", "add-target-input"):
            self.assertNotIn(PASSWORD, self.logged(name))
            self.assertNotIn("$6$", self.logged(name))
        self.assertNotIn(PASSWORD, output)
        runs = [line for line in self.logged("ssh").splitlines() if "onboard-linux.sh" in line]
        self.assertEqual(len(runs), 2)
        for run in runs:
            self.assertIn("--keys svc_ansible.pub --password-hash-file sudo-password.hash --controller-address", run)

    def test_extra_keys_are_authorized_beside_the_service_key(self):
        work = Path(self.directory.name)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "my own key", "-f", str(work / "mine")], check=True)
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", "--extra-key", str(work / "mine.pub"))
        self.assertEqual(status, 0, output)
        copied = (self.log / "remote" / "svc_ansible.pub").read_text().splitlines()
        self.assertEqual(copied, [(self.log / "service-key.pub").read_text().strip(), (work / "mine.pub").read_text().strip()])
        # A file without a final line break, or with CRLF, does not run into the next key.
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "second", "-f", str(work / "two")], check=True)
        mine, two = (work / "mine.pub").read_text().strip(), (work / "two.pub").read_text().strip()
        (work / "mine.pub").write_text(mine)
        (work / "two.pub").write_text(two + "\r\n\r\n")
        (self.log / "service-key.pub").write_text((self.log / "service-key.pub").read_text().strip())
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", "--extra-key", str(work / "mine.pub"),
                                          "--extra-key", str(work / "two.pub"))
        self.assertEqual(status, 0, output)
        self.assertEqual((self.log / "remote" / "svc_ansible.pub").read_text(),
                         "".join(line + "\n" for line in ((self.log / "service-key.pub").read_text(), mine, two)))
        for arguments, message in ((("--extra-key", str(work / "missing.pub")), "Cannot read the key file"),
                                   (("--extra-key", str(work / "mine")), "is a private key; give its .pub file."),
                                   (("--extra-key", str(self.log / "ssh")), "is not a public key ssh-keygen can read.")):
            with self.subTest(arguments=arguments):
                (self.log / "ssh").write_text("not a key\n")
                status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", *arguments)
                self.assertEqual(status, 1, output)
                self.assertIn(message, output)
                self.assertEqual(self.logged("ssh"), "not a key\n")

    def test_the_password_length_counts_characters(self):
        # Eleven two-byte characters are 22 bytes and still too short.
        status, output = self.run_wrapper(f"labadmin@{FIRST}", typed=["é" * 11, "é" * 11])
        self.assertEqual(status, 1, output)
        self.assertIn("fewer than 12 characters", output)
        self.assertEqual(self.logged("ssh"), "")

    def test_passwords_that_differ_or_are_short_change_nothing(self):
        for typed, reason in (([PASSWORD, PASSWORD + "x"], "The two entries differ"),
                              (["short", "short"], "fewer than 12 characters")):
            with self.subTest(reason=reason):
                status, output = self.run_wrapper(f"labadmin@{FIRST}", typed=typed)
                self.assertEqual(status, 1, output)
                self.assertIn(reason, output)
                self.assertEqual(self.logged("ssh"), "")

    def test_without_a_terminal_it_asks_for_keep_password(self):
        status, output = self.run_wrapper(f"labadmin@{FIRST}")
        self.assertEqual(status, 1)
        self.assertIn("Run it from a terminal to be asked for the sudo password, or pass --keep-password.", output)
        self.assertEqual(self.logged("ssh"), "")

    def test_a_failed_script_is_not_added(self):
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", FAKE_RESULT="FAILED: run as root")
        self.assertEqual(status, 1, output)
        self.assertIn(f"Not finished: labadmin@{FIRST}", output)
        self.assertEqual(self.logged("sudo"), "")

    def test_a_report_without_the_result_line_is_not_added(self):
        # The last line decides, whatever came before it.
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password",
                                          FAKE_REPORT=REPORT + "RESULT: OK\r\nsomething after it\r\n", FAKE_RESULT="FAILED: x")
        self.assertEqual(status, 1, output)
        self.assertEqual(self.logged("sudo"), "")

    def test_a_folder_name_that_is_not_one_stops_before_anything_is_copied(self):
        for answer in ("/tmp", "/", "/tmp/ansible-onboard.aB01234567/..", "/tmp/other",
                       "/tmp/x; touch /tmp/owned", "/tmp/a b", "$(id)", "relative/path", ""):
            with self.subTest(answer=answer):
                for name in ("ssh", "scp"):
                    (self.log / name).unlink(missing_ok=True)
                status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", FAKE_REMOTE_DIR=answer or " ")
                self.assertEqual(status, 1, output)
                self.assertIn("did not return the expected temporary folder name", output)
                self.assertEqual(self.logged("scp"), "")
                self.assertNotIn("onboard-linux.sh", self.logged("ssh"))

    def test_the_last_lines_name_each_machine_that_is_not_finished_and_why(self):
        login, full, script, lost, cleanup, add = (f"{NET}.{number}" for number in range(21, 27))
        machines = [f"labadmin@{address}" for address in (login, full, FIRST, script, lost, cleanup, add)]
        status, output = self.run_wrapper(
            *machines, "--keep-password",
            FAKE_FAULTS=f"login:{login} full:{full} script:{script} lost:{lost} cleanup:{cleanup} add:{add}")
        self.assertEqual(status, 1, output)
        # The last lines of standard output; standard error follows them here.
        self.assertEqual(output[output.index("Prepared and in the inventory:"):].splitlines()[:10], [
            f"Prepared and in the inventory: labadmin@{FIRST}",
            f"Added or trust repaired: labadmin@{FIRST}",
            f"Prepared only: labadmin@{add}",
            "Checking which machines Ping selects, which needs sudo here:",
            f"Not finished: labadmin@{login}: could not log in; SSH's message is above, under === labadmin@{login}",
            f"Not finished: labadmin@{full}: could not make a folder in its /tmp; the message is above, under === labadmin@{full}",
            f"Not finished: labadmin@{script}: AllowUsers does not list svc_ansible",
            # The last line there would be sudo's prompt, which is no reason.
            f"Not finished: labadmin@{lost}: lost the connection; SSH's message is above, under === labadmin@{lost}",
            f"Not finished: labadmin@{cleanup}: could not remove /tmp/ansible-onboard.aB01234567 there",
            f"Not finished: labadmin@{add}: prepared, but not added: Connection conflict for lab-alma. "
            "Check host_vars and group_vars."])
        self.assertIn(f"Logged in to labadmin@{full}, but could not make a folder in its /tmp", output)
        self.assertNotIn(f"Could not log in to labadmin@{full}", output)
        self.assertEqual(len(self.logged("sudo").splitlines()), 2)

    def test_a_login_or_copy_failure_moves_on_to_the_next_machine(self):
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", FAKE_FAULTS=f"login:{FIRST}")
        self.assertEqual((status, self.logged("scp")), (1, ""), output)
        self.assertIn(f"Could not log in to labadmin@{FIRST}; SSH's message above says why.", output)
        # Only an address that SSH knows can have a key that changed.
        self.assertNotIn("identification has changed", output)
        self.assertNotIn("ssh-keygen -R", output)
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", FAKE_SCP_FAILS="1")
        self.assertEqual(status, 1, output)
        self.assertIn(f"Could not copy the script to labadmin@{FIRST}; scp's message above says why, such as a full disk.", output)
        self.assertIn(f"Not finished: labadmin@{FIRST}: could not copy the script to it; scp's message is above, "
                      f"under === labadmin@{FIRST}\n", output)
        self.assertEqual(self.logged("sudo"), "")

    def test_a_changed_host_key_comes_with_both_commands_when_the_inventory_lists_the_address(self):
        (self.log / "known").write_text(f"{FIRST}\n")
        failed = f"Could not log in to labadmin@{FIRST}; SSH's message above says why."

        def hint(lab, **extra):
            status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", "--lab-dir", str(lab),
                                              FAKE_FAULTS=f"login:{FIRST}", **extra)
            self.assertEqual(status, 1, output)
            lines = output.splitlines()
            return lines[lines.index(failed) + 1:lines.index(f"  ssh-keygen -R {FIRST}") + 1]

        # Another address, a comment and a longer address that only starts alike do not count.
        lab = self.lab_folder(f"other ansible_host={SECOND}", f"#old ansible_host={FIRST}", f"longer ansible_host={FIRST}0")
        self.assertEqual(hint(lab), [
            "When it says that the host's identification has changed, and a new machine has this address now, run this and "
            "start again:", f"  ssh-keygen -R {FIRST}"])
        self.lab_folder(f"other ansible_host={SECOND}", f"az-role ansible_host={FIRST}")
        listed = [f"When it says that the host's identification has changed: the inventory lists {FIRST} as az-role.",
                  "If az-role is gone or was rebuilt, run this and start again, with --name az-role where the name should stay:",
                  f"  sudo bash controller/remove-target.sh --name az-role --lab-dir {lab}", f"  ssh-keygen -R {FIRST}"]
        self.assertEqual(hint(lab), listed)
        self.assertEqual(self.logged("as-owner"), "")
        # Another administrator cannot read the lab folder, so for that one its owner looks the address up.
        (self.bin / "id").write_text('#!/bin/sh\ntest "$1" = -un && echo colleague || echo 1000\n')
        (self.bin / "id").chmod(0o755)
        self.assertEqual(hint(lab), listed)
        self.assertRegex(self.logged("as-owner").splitlines()[-1], rf"^-u {lab.owner()} -- awk .*/inventories/lab\.ini$")

    def test_with_prod_set_up_the_machines_that_joined_are_said_to_be_in_lab(self):
        notice = "These machines are in Lab now, so scheduled Lab jobs reach them from the next run on. Move one that is in use to Prod:"
        lab = self.lab_folder(f"other ansible_host={FIRST}0")
        options = ("--keep-password", "--lab-dir", str(lab))
        self.assertNotIn("Prod", self.run_wrapper(f"labadmin@{FIRST}", *options)[1])
        self.lab_folder(f"other ansible_host={FIRST}0", prod=True)
        status, output = self.run_wrapper(f"labadmin@{FIRST}", *options)
        self.assertEqual((status, output.splitlines()[-4:]), (0, [
            notice, f"  python3.12 -I controller/move-target.py --lab-dir {lab}",
            f"Next, only if Semaphore does not have the sudo password yet: sudo python3.12 controller/lab-sudo.py --lab-dir {lab}",
            "Then run the Ping and Baseline preview templates."]), output)
        # One that joined is in Lab whatever became of the others, and none is when none joined.
        status, output = self.run_wrapper(f"labadmin@{FIRST}", f"ops@{SECOND}", *options, FAKE_FAULTS=f"login:{SECOND}")
        self.assertEqual(status, 1, output)
        self.assertRegex(output, rf"(?m)^{re.escape(notice)}\n  python3\.12 .*\nNot finished: ops@{SECOND}: could not log in")
        self.assertNotIn(notice, self.run_wrapper(f"labadmin@{FIRST}", *options, FAKE_FAULTS=f"login:{FIRST}")[1])

    def test_arguments_are_checked_before_anything_runs(self):
        cases = {
            ("ops@lab.example.test", "admin@LAB.example.test"): "Repeated address",
            (): "Usage: bash controller/onboard-target.sh",
            (f"labadmin@{FIRST}", f"ops@{SECOND}", "--name", "one"): "--name names one machine",
            (f"labadmin@{FIRST}", "--name", "bad name"): "The name must be a plain hostname-like token.",
            (f"lab admin@{FIRST}",): "Give each machine as ADMIN@ADDRESS",
            (f"labadmin@{FIRST};id",): "Give each machine as ADMIN@ADDRESS",
            (f"{FIRST}",): "Give each machine as ADMIN@ADDRESS",
            (f"a@b@c@{FIRST}",): "Give each machine as ADMIN@ADDRESS",
            (f"labadmin@{FIRST}:2222",): "The guide reaches SSH on port 22 only; give the address without a port",
            ("labadmin@lab.example.test:22",): "The guide reaches SSH on port 22 only",
            (f"svc_ansible@{FIRST}",): "not as svc_ansible",
            (f"labadmin@{FIRST}", "--bogus"): "Unknown option: --bogus",
            (f"labadmin@{FIRST}", "--name"): "--name needs a value.",
        }
        for arguments, message in cases.items():
            with self.subTest(arguments=arguments):
                status, output = self.run_wrapper(*arguments, "--keep-password")
                self.assertEqual(status, 2, output)
                self.assertIn(message, output)
                self.assertEqual(self.logged("ssh"), "")

    def test_it_refuses_to_run_as_root_or_without_the_service_key(self):
        (self.bin / "id").write_text("#!/bin/sh\necho 0\n")
        (self.bin / "id").chmod(0o755)
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password")
        self.assertEqual(status, 1)
        self.assertIn("Run it as your administrator account, without sudo", output)
        (self.bin / "id").unlink()
        status, output = self.run_wrapper(f"labadmin@{FIRST}", "--keep-password", FAKE_NO_KEY="1")
        self.assertEqual(status, 1)
        self.assertIn("Could not read /etc/semaphore/svc_ansible.pub.", output)
        self.assertEqual(self.logged("ssh"), "")


class OnboardLinuxOptionTests(unittest.TestCase):
    """The options of onboard-linux.sh, up to the point where it needs root."""

    def run_script(self, *arguments):
        return subprocess.run([BASH, str(ONBOARD), *arguments], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=60)

    def section(self, typed=None, **variables):
        """Run the part that reads the options' inputs, with fail() reporting instead of exiting the test."""
        text = ONBOARD.read_text()
        start, end = text.index("# --- Inputs given as options"), text.index("# --- Inputs, checked before anything changes")
        patterns = "".join(line + "\n" for line in text.splitlines() if line.startswith("hash_pattern="))
        script = ('set -euo pipefail\naccount=svc_ansible\nPUBLIC_KEYS=unset\nPASSWORD_HASH=\n'
                  'fail() { printf "FAILED: %s\\n" "$*"; exit 1; }\n'
                  + "".join(f"{name}={value!r}\n" for name, value in variables.items())
                  + "".join(f"{name}=\n" for name in ("keys_file", "hash_file", "ask_password") if name not in variables)
                  + text[start:end] + patterns
                  + 'printf "KEYS: %s\\n" "$PUBLIC_KEYS"\n[[ $PASSWORD_HASH =~ $hash_pattern ]] && echo "HASH: valid" || printf "HASH: %s\\n" "$PASSWORD_HASH"\n')
        if typed is None:
            result = subprocess.run([BASH, "-c", script], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
            return result.returncode, result.stdout + result.stderr
        return run_in_terminal([BASH, "-c", script], dict(os.environ), typed)

    def test_help_and_unknown_options(self):
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Usage: sudo bash onboard-linux.sh [--keys FILE]", result.stdout)
        self.assertNotIn("RESULT:", result.stdout)
        for arguments, reason in ((("--bogus",), "unknown option --bogus"), (("--keys",), "--keys needs a value"),
                                  (("--password-hash-file", ""), "--password-hash-file needs a value")):
            with self.subTest(arguments=arguments):
                result = self.run_script(*arguments)
                self.assertEqual(result.returncode, 1)
                self.assertTrue(result.stdout.splitlines()[-1].startswith(f"RESULT: FAILED: {reason}"), result.stdout)

    @unittest.skipIf(os.geteuid() == 0, "needs an unprivileged account")
    def test_the_hash_file_is_removed_even_when_the_run_stops(self):
        with tempfile.TemporaryDirectory() as directory:
            stored = Path(directory) / "hash"
            stored.write_text("$6$salt$" + "a" * 86 + "\n")
            result = self.run_script("--password-hash-file", str(stored))
            self.assertEqual(result.stdout.splitlines()[-1], "RESULT: FAILED: run as root, for example with: sudo bash onboard-linux.sh")
            self.assertFalse(stored.exists())

    def test_keys_and_hash_come_from_their_files(self):
        with tempfile.TemporaryDirectory() as directory:
            keys, stored = Path(directory) / "keys.pub", Path(directory) / "hash"
            keys.write_text("ssh-rsa AAAAB3NzaC1yc2E= ansible-guide\n")
            stored.write_text("\n$6$salt$" + "a" * 86 + "\r\n")
            status, output = self.section(keys_file=str(keys), hash_file=str(stored))
            self.assertEqual((status, output), (0, "KEYS: ssh-rsa AAAAB3NzaC1yc2E= ansible-guide\nHASH: valid\n"))
            for variables, reason in (({"keys_file": str(keys) + ".missing"}, "cannot read the key file"),
                                      ({"hash_file": str(stored) + ".missing"}, "cannot read the hash file"),
                                      ({"hash_file": str(stored), "ask_password": "yes"}, "give the password one way")):
                with self.subTest(variables=variables):
                    status, output = self.section(**variables)
                    self.assertEqual(status, 1)
                    self.assertIn("FAILED: " + reason, output)
            stored.write_text("\n")
            self.assertIn("is empty", self.section(hash_file=str(stored))[1])

    def test_ask_password_needs_a_terminal(self):
        status, output = self.section(ask_password="yes")
        self.assertEqual(status, 1)
        self.assertIn("FAILED: --ask-password needs a terminal", output)

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_ask_password_hashes_what_is_typed_twice(self):
        status, output = self.section(typed=[PASSWORD, PASSWORD], ask_password="yes")
        self.assertEqual(status, 0, output)
        self.assertIn("HASH: valid", output)
        self.assertNotIn(PASSWORD, output)
        for typed, reason in (([PASSWORD, "another password"], "the two entries differ"),
                              (["short", "short"], "fewer than 12 characters")):
            with self.subTest(reason=reason):
                status, output = self.section(typed=typed, ask_password="yes")
                self.assertEqual(status, 1, output)
                self.assertRegex(output, "FAILED: [^\n]*" + reason)


class InstallerKeyCopyTests(unittest.TestCase):
    def test_the_editor_writes_its_own_copy_of_the_public_key(self):
        common = (ROOT / "controller" / "controller-common.sh").read_text()
        # root never writes into the editor's home itself, where a link could wait for it.
        self.assertRegex(common, r'runuser -u "\$editor" -- /bin/sh -c \'umask 022 && cat > "\$1"\' _ "\$editor_home/svc_ansible\.pub"')
        self.assertNotRegex(common, r'(install|cp)\b[^\n]*"\$editor_home')
        self.assertIn("bash controller/onboard-target.sh ADMIN@ADDRESS", common)
        self.assertTrue(re.search(r"a copy is in \$key_copy", common))


if __name__ == "__main__":
    unittest.main()
