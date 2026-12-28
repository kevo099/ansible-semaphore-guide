"""What a STIG run decides before the vendor's first fix, and what it tells the reader, rendered by ansible-core."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from test_playbook_contracts import ROOT, SKIPPED, Templar, command, kept, named, rendered, scan_task, tasks, trusted


APPLY, = tasks("playbooks/stig/apply.yml")
AUDIT, = tasks("playbooks/stig/audit.yml")
# What both jobs look for before the fixes.
BEFORE = tasks("playbooks/tasks/stig_before_fixes.yml")
LIST = named(BEFORE, "List what has to be done before the fixes")
TODAY = 20812  # 25 December 2026, in days since 1970, as /etc/shadow counts them
REPORT = {"failed_by_category": {"CAT I": 10, "CAT II": 230, "CAT III": 16, "unrated": 4}, "mostly_skipped_for": None, "password_max_age": {"set_by_fixes": True, "days": 60},
          "fixes_would": ["audit", "authselect", "crypto", "fapolicyd", "firewalld", "fstab", "sudo"]}
RUN = {"inventory_hostname": "lab-alma", "ansible_host": "alma.example.test", "groups": {"lab": ["lab-alma"], "all": ["lab-alma"]},
       "ansible_facts": {"user_id": "svc_ansible", "os_family": "RedHat", "distribution": "AlmaLinux",
                         "date_time": {"epoch": str(TODAY * 86400 + 4321)}},
       "stig_report": REPORT, "stig_is_controller": False,
       **{task["register"]: command(0) for task in BEFORE if "register" in task and task["register"] != "stig_boot_id"}}
RENEW = ("In Semaphore, run Set the sudo password with lab-alma in Limit, and type the same shared password twice. If that has "
         "fewer than 15 characters, give every machine a new one.")


def answer(task, value, play=APPLY, **changes):
    """A value of a task as Ansible renders it, with the task's own variables worked out lazily."""
    return rendered(play, {**RUN, **changes, **trusted(task.get("vars", {}))}, value)


def holds(task, play=APPLY, **changes):
    return all(answer(task, "{{ " + condition + " }}", play, **changes) for condition in task["ansible.builtin.assert"]["that"])


def says(task, play=APPLY, **changes):
    module = next(task[name] for name in ("ansible.builtin.assert", "ansible.builtin.debug", "ansible.builtin.fail") if name in task)
    text = answer(task, module.get("fail_msg", module.get("msg")), play, **changes)
    assert "\n" not in text and "  " not in text, text
    return text


def listed(which="stig_first", **changes):
    """The points of the list: those the apply refuses for, or with stig_also those that are good to know."""
    points = answer(LIST, LIST["ansible.builtin.set_fact"][which], **changes)
    for text in points:
        assert "\n" not in text and "  " not in text, text
    return points


def looks(task, **changes):
    """Whether a task runs."""
    conditions = task["when"] if isinstance(task["when"], list) else [task["when"]]
    return all(answer(task, "{{ " + condition + " }}", **changes) for condition in conditions)


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class PasswordGuardTests(unittest.TestCase):
    """On AlmaLinux 9.9 the fixes ended svc_ansible's 75-day-old password, and the run could not log in again."""

    LOOK = named(BEFORE, "Look for accounts whose password the fixes would end")

    def ending(self, days, **ages):
        """The names and ages the task prints for a shadow file with accounts of these ages."""
        argv = answer(self.LOOK, self.LOOK["ansible.builtin.command"]["argv"],
                      stig_report=dict(REPORT, password_max_age={"set_by_fixes": True, "days": days}))
        with tempfile.TemporaryDirectory() as work:
            shadow = Path(work, "shadow")
            # The fixes pass over a locked password, and one without a date never ends.
            shadow.write_text("root:*:19000:0:99999:7:::\n" f"locked:!$6$salt$hash:{TODAY - 900}:0:99999:7:::\n"
                              "undated:$6$salt$hash::0:99999:7:::\n"
                              + "".join(f"{name}:$6$salt$hash:{TODAY - age}:0:99999:7:::\n" for name, age in ages.items()))
            self.assertEqual(argv[-1], "/etc/shadow")
            done = subprocess.run([*argv[:-1], str(shadow)], capture_output=True, text=True, check=True, timeout=30)
        self.assertNotIn("$6$", done.stdout)
        return done.stdout.splitlines()

    def test_only_names_and_ages_of_passwords_near_the_limit_leave_the_machine(self):
        self.assertEqual(self.ending(60, svc_ansible=75, opsadmin=52, second=53, fresh=0), ["svc_ansible:75", "second:53"])
        # The limit is the content's own: Rocky Linux's 0.1.83 allows 180 days.
        self.assertEqual(self.ending(180, svc_ansible=75, opsadmin=172, second=173), ["second:173"])
        # Without one in the scan, 60.
        self.assertEqual(self.ending(None, svc_ansible=53), ["svc_ansible:53"])

    def test_nothing_is_read_when_the_profile_leaves_existing_passwords_alone(self):
        # Ubuntu's profile does, and so does an exceptions file that leaves the rule out.
        for chosen in (True, False):
            report = dict(REPORT, password_max_age={"set_by_fixes": chosen, "days": 60})
            self.assertIs(looks(self.LOOK, stig_report=report), chosen)
        self.assertEqual((listed(stig_passwords=SKIPPED), listed("stig_also", stig_passwords=SKIPPED)), ([], []))

    def test_the_run_refuses_to_end_its_own_password_and_says_how_to_renew_it(self):
        ending = command(0, "svc_ansible:75", "opsadmin:120")
        point = ("The password of svc_ansible, the account this run logs in with, is 75 days old, and the fixes give every password "
                 "a maximum age of {} Ansible would lose this machine at once or within a week. Set the password again. {}")
        self.assertEqual(listed(stig_passwords=ending), [point.format("60 days.", RENEW)])
        unknown = dict(REPORT, password_max_age={"set_by_fixes": True, "days": None})
        self.assertIn("a maximum age of 60 days, assumed because the scan does not state it. Ansible would lose",
                      listed(stig_passwords=ending, stig_report=unknown)[0])
        # Prod has the same job under its own name.
        prod, = listed(stig_passwords=ending, groups={"prod": ["lab-alma"], "all": ["lab-alma"]})
        self.assertTrue(prod.endswith(RENEW.replace("run Set", "run Prod · Set")), prod)

    def test_other_accounts_are_named_and_do_not_stop_the_run(self):
        ending = command(0, "opsadmin:120", "second:58")
        self.assertEqual(listed(stig_passwords=ending), [])
        self.assertEqual(listed("stig_also", stig_passwords=ending), [
            "The fixes give every password a maximum age of 60 days, and these are older or will be within a week: opsadmin, second. "
            "At its next login each account must type its current password and set a new one. Make sure somebody knows it, or set it now."])

    def test_the_last_message_names_the_day_the_password_ends(self):
        report = named(APPLY["tasks"], "Explain what to verify next")
        done = dict(allow_reboot=True, stig_is_controller=False)
        # As chage --iso8601 prints it.
        dates = command(0, "Last password change\t\t\t\t\t: 2026-12-25", "Password expires\t\t\t\t\t: 2027-06-23",
                        "Password inactive\t\t\t\t\t: never")
        done["stig_renew_password"] = answer(LIST, LIST["ansible.builtin.set_fact"]["stig_renew_password"])
        after = dict(REPORT, failed_by_category={"CAT I": 3, "CAT II": 8, "CAT III": 3, "unrated": 0}, failed_before=257,
                     next_counts={"by_hand": 13, "failed": 1})

        def last(**changes):
            return answer(report, report["ansible.builtin.debug"]["msg"], **{**done, "stig_password_dates": dates, "stig_report": after, **changes})

        self.assertEqual(last(), [
            "lab-alma: vendor remediation applied and rebooted. 257 rules failed before it, 14 fail now, 3 of them CAT I.",
            "Another STIG apply would close nothing. The list above says what each open rule needs.",
            "Check now, in a new session: log in, use sudo with your password, and open each application from another machine.",
            f"The password of svc_ansible lasts until 2027-06-23. Set it again before that day, or Ansible loses this machine. {RENEW}",
            "What each fix did is in remediate.html and remediate-again.html, beside the before and after reports."])
        never = command(0, "Password expires\t\t\t\t\t: never")
        self.assertNotIn("lasts until", " ".join(last(stig_password_dates=never)))
        # What to do next follows from the open rules.
        self.assertEqual(last(stig_report=dict(after, next_counts={"again": 3, "by_hand": 12}))[1],
                         "Run STIG apply once more: 3 of the open rules have a fix that could not run yet.")
        self.assertIn("14 fixes refused, because another product changed the PAM files. Do what chapter 9 says",
                      last(stig_report=dict(after, next_counts={"again": 2, "authselect": 14}))[1])
        self.assertIn("The scan after it has no summary; read its HTML report.", last(stig_report={})[0])


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class ApplicationGuardTests(unittest.TestCase):
    """On AlmaLinux 9.9 the fixes closed the ports of three services that kept running, and the job was green."""

    PORTS = named(BEFORE, "Look for ports that other machines reach while no firewall runs")
    FILES = named(BEFORE, "Look for services that run a file no package installed")
    # As ss -Htlnp printed it on that machine, with a database that only the machine itself reaches.
    SOCKETS = command(0, *(line.replace("ANY", ".".join("0000")) for line in (
        'LISTEN 0 5           ANY:8080   ANY:* users:(("python3",pid=671,fd=3))',
        'LISTEN 0 128           ANY:22   ANY:* users:(("sshd",pid=1018,fd=7))',
        'LISTEN 0 4096         ANY:111   ANY:* users:(("rpcbind",pid=636,fd=4),("systemd",pid=1,fd=31))',
        'LISTEN 0 511           ANY:80   ANY:* users:(("nginx",pid=1030,fd=6),("nginx",pid=1029,fd=6))',
        'LISTEN 0 200   127.0.0.1:5432   ANY:* users:(("postgres",pid=900,fd=7))',
        'LISTEN 0 128          [::]:22  [::]:* users:(("sshd",pid=1018,fd=8))',
        'LISTEN 0 511          [::]:80  [::]:* users:(("nginx",pid=1030,fd=7))',
        'LISTEN 0 200       [::1]:5432  [::]:* users:(("postgres",pid=900,fd=6))',
        'LISTEN 0 4096          *:9090     *:* users:(("systemd",pid=1,fd=40))',
        "LISTEN 0 64          ANY:2049  ANY:*")))

    def test_a_machine_without_applications_goes_on(self):
        ssh = command(0, *(line for line in self.SOCKETS["stdout_lines"] if ":22 " in line or ":111 " in line))
        for listening, files in ((ssh, command(0)), (command(0), command(0)), (SKIPPED, SKIPPED)):
            self.assertEqual(listed(stig_listening=listening, stig_service_files=files), [])

    def test_reachable_ports_stop_the_run_and_the_message_opens_them_first(self):
        self.assertEqual(listed(stig_listening=self.SOCKETS), [
            "The fixes start a firewall that lets in SSH and closes every other port, and other machines reach these now: 8080/tcp "
            "(python3), 80/tcp (nginx), 2049/tcp. Start it yourself, with the ports that must stay open: sudo dnf install -y "
            "firewalld && sudo firewall-offline-cmd --add-port=8080/tcp --add-port=80/tcp --add-port=2049/tcp && sudo systemctl "
            "enable --now firewalld. Then check them from another machine."])

    def test_files_of_services_that_no_package_installed_stop_the_run(self):
        self.assertEqual(listed(stig_service_files=command(0, "/opt/shop/app.py", "/opt/tool/server")), [
            "The fixes start fapolicyd, which stops programs that no package installed, and services here run /opt/shop/app.py, "
            "/opt/tool/server. Trust each of their folders (move one below /home or /tmp to /opt: where those are file systems of "
            "their own, the fixes let nothing start there): sudo dnf install -y fapolicyd && sudo fapolicyd-cli --file add FOLDER/ "
            "--trust-file NAME."])

    def test_only_what_the_fixes_start_is_looked_for(self):
        for would, ports, files in ((["fapolicyd", "firewalld"], True, True), (["firewalld"], True, False), ([], False, False)):
            report = dict(REPORT, fixes_would=would)
            self.assertIs(looks(self.PORTS, stig_report=report), ports)
            for controller in (False, True):
                self.assertIs(looks(self.FILES, stig_report=report, stig_is_controller=controller), files and not controller)

    def test_the_files_come_from_running_services_and_leave_out_what_a_package_owns(self):
        with tempfile.TemporaryDirectory() as work:
            application = Path(work, "app.py")
            application.write_text("pass\n")
            tools = Path(work, "bin")
            tools.mkdir()
            listing = Path(work, "listing")
            listing.write_text(f"{{ path=/bin/sh ; argv[]=/bin/sh {application} --port 8080 ; status=0/0 }}\n\n"
                               f"{{ path=/bin/cat ; argv[]=/bin/cat {work} /not/there ; ignore_errors=no }}\n")
            for name, body in (
                    ("systemctl", 'case "$*" in *is-active*) exit $ACTIVE;; list-units*) echo a.service loaded active running A;; '
                                  f'"show --property=ExecStart --value a.service") cat {listing};; *) exit 9;; esac'),
                    ("rpm", 'case "$2" in /bin/*|/usr/bin/*|/usr/bin) echo owned;; *) echo not owned; exit 1;; esac')):
                (tools / name).write_text(f"#!/bin/sh\n{body}\n")
                (tools / name).chmod(0o755)

            def files(active):
                done = subprocess.run(["bash", "-c", self.FILES["ansible.builtin.shell"]], capture_output=True, text=True, timeout=30,
                                      env={"PATH": f"{tools}:/usr/bin:/bin", "ACTIVE": str(active)})
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                return done.stdout.splitlines()

            self.assertEqual(files(active=3), [str(application)])
            # A virtual environment's python is a link to the system's own, and fapolicyd goes by the file behind a link.
            Path(work, "python").symlink_to("/bin/sh")
            Path(work, "current").symlink_to(application)
            for name in ("settings.json", "shop.db", "shop.log", "shop.pid"):
                Path(work, name).touch()
            both = listing.read_text()
            listing.write_text(f"{{ path={work}/python ; argv[]={work}/python {work}/current --config {work}/settings.json --db {work}/shop.db "
                               f"--log {work}/shop.log --pid {work}/shop.pid ; status=0/0 }}\n")
            # The rest of the environment has to be trusted as well, also where the service starts it with python -m.
            self.assertEqual(files(active=3), [str(application), f"{work}/python"])
            listing.write_text(both)
            # Where fapolicyd runs already, the fixes change nothing for the services.
            self.assertEqual(files(active=0), [])


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class UnlistedDiskTests(unittest.TestCase):
    """On RHEL 9.9 in Azure the fixes wrote a mounted loop device into /etc/fstab, and the next start waited for it without end."""

    LOOK = named(BEFORE, "Look for mounted disks without a line in /etc/fstab")

    def test_an_unlisted_disk_stops_the_run_and_the_message_says_what_to_write(self):
        self.assertEqual(listed(stig_unlisted_mounts=SKIPPED), [])
        text, = listed(stig_unlisted_mounts=command(0, "/data", "/mnt/resource"))
        self.assertIn("These are mounted and have no line in /etc/fstab: /data, /mnt/resource. The fixes would write one", text)
        self.assertIn("with UUID= or another lasting name and the option nofail, or unmount it. For a folder that is mounted a second time, "
                      "such as Podman's storage, the line is FOLDER FOLDER none bind,nofail 0 0. Check with sudo findmnt --verify.", text)

    def test_it_is_looked_for_only_when_the_fix_would_run(self):
        for would in (["fstab"], []):
            self.assertIs(looks(self.LOOK, stig_report=dict(REPORT, fixes_would=would)), bool(would))

    def test_it_chooses_the_mounts_as_the_vendors_fix_does(self):
        with tempfile.TemporaryDirectory() as work:
            # As findmnt --raw prints Azure's RHEL image, with a disk mounted by hand, and a folder of Podman's that is
            # mounted onto itself. Its --fstab reads this folder's file.
            findmnt = Path(work, "findmnt")
            findmnt.write_text("#!/bin/sh\ncase \"$*\" in '--raw --noheadings --output TARGET,SOURCE') ;;\n"
                               f"'--fstab --noheadings --mountpoint '*) exec /usr/bin/grep -q \" $4/* \" {work}/fstab;; *) exit 9;; esac\ncat << END\n"
                               "/ /dev/mapper/rootvg-rootlv\n/proc proc\n/dev/shm tmpfs\n/home /dev/mapper/rootvg-homelv\n"
                               "/boot/efi /dev/nvme0n1p1\n/mnt/resource /dev/loop0\n/data /dev/sdc1\n/run/user/1000 tmpfs\n"
                               "/var/lib/containers/storage/overlay /dev/mapper/rootvg-varlv[/lib/containers/storage/overlay]\nEND\n")
            findmnt.chmod(0o755)
            Path(work, "fstab").write_text("/dev/mapper/rootvg-homelv /home xfs defaults 0 0\nUUID=1 /data/ xfs nofail 0 0\n")
            content = Path(work, "content.xml")

            def named_mounts(text):
                content.write_text(text)
                script = answer(self.LOOK, self.LOOK["ansible.builtin.shell"], stig_datastream=str(content))
                done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, env={"PATH": f"{work}:/usr/bin:/bin"})
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                return done.stdout.splitlines()

            # Version 0.1.83 of the content passes over a mount of a folder, 0.1.82 writes a line for it.
            self.assertEqual(named_mounts("# findmnt shows bind mounts and other mounts of a file system subtree,"), ["/mnt/resource"])
            self.assertEqual(named_mounts("no such remark"), ["/mnt/resource", "/var/lib/containers/storage/overlay"])


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class SudoTests(unittest.TestCase):
    """The fixes switch off a cloud image's sudo rule, and an administrator without a password has none left."""

    LOOK = named(BEFORE, "Look who keeps sudo when the rules without a password are gone")
    RULES = ("/etc/sudoers.d/90-cloud-init-users", "/etc/sudoers.d/aad_admins")

    def test_no_administrator_with_a_password_stops_the_run(self):
        found = command(0, "svc_ansible", "-azureuser", self.RULES[0])
        text, = listed(stig_sudo=found)
        self.assertEqual(text, "The fixes switch off every sudo rule without a password, here in /etc/sudoers.d/90-cloud-init-users, and "
                               "then no administrator can use sudo. While it still asks for nothing, give a local administrator a password "
                               "that you know: sudo passwd azureuser, and put the account in the group whose rule stays: "
                               "sudo usermod -aG wheel azureuser.")
        ubuntu, = listed(stig_sudo=found, ansible_facts=dict(RUN["ansible_facts"], os_family="Debian"))
        self.assertTrue(ubuntu.endswith("give a local administrator a password that you know: sudo passwd azureuser."), ubuntu)
        # Where only people of a directory can use sudo, no local account is known.
        self.assertIn("sudo usermod -aG wheel LOCAL_ADMIN.", listed(stig_sudo=command(0, "svc_ansible", self.RULES[1]))[0])
        # Whoever switched those rules off already has nothing to lose.
        self.assertEqual(listed(stig_sudo=command(0, "svc_ansible")), [])
        self.assertEqual(listed(stig_sudo=SKIPPED), [])

    def test_whoever_keeps_sudo_is_named(self):
        found = command(0, "opsadmin", "svc_ansible", *self.RULES)
        self.assertEqual(listed(stig_sudo=found), [])
        note, = listed("stig_also", stig_sudo=found)
        self.assertEqual(note, "The fixes switch off the sudo rules without a password in /etc/sudoers.d/90-cloud-init-users, "
                               "/etc/sudoers.d/aad_admins. opsadmin can use sudo with a password; make sure that somebody knows it. "
                               "Administrators with Entra ID then type su - opsadmin first, because their own sudo asks for a sign-in in the "
                               "browser.")
        self.assertNotIn("Entra", listed("stig_also", stig_sudo=command(0, "opsadmin", "svc_ansible", self.RULES[0]))[0])

    def test_the_account_of_the_run_must_keep_sudo_too(self):
        text, = listed(stig_sudo=command(0, "opsadmin", "-svc_ansible", "/etc/sudoers.d/svc_ansible"))
        self.assertTrue(text.startswith("svc_ansible, the account this run logs in with, has no sudo rule that asks for its password"), text)

    def test_a_run_that_logs_in_as_root_is_told_to_prepare_an_account(self):
        root = dict(ansible_facts=dict(RUN["ansible_facts"], user_id="root"), stig_sudo=command(0, "opsadmin", "-root", self.RULES[0]))
        self.assertEqual(listed(**root, stig_report=dict(REPORT, fixes_would=["root", "sudo"])), [
            "This run logs in as root, and the fixes switch off every SSH login of root. Prepare svc_ansible on this machine with "
            "controller/onboard-target.sh, and let the inventory name that account."])
        # Where root cannot log in over SSH already, the fixes take nothing, as on a machine reached another way.
        self.assertEqual(listed(**root, stig_report=dict(REPORT, fixes_would=["sudo"])), [])

    def test_the_script_reads_passwords_and_rules_and_prints_neither(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder / "sudoers.d").mkdir()
            people = {"root": (0, "$6$salt$hash"), "daemon": (2, "*"), "svc_ansible": (990, "$6$salt$hash"), "keyonly": (1000, "!"),
                      "admin": (1001, "$6$salt$hash"), "noword": (1002, "$y$j9T$x$y"), "plain": (1003, "$6$salt$hash"), "empty": (1004, "")}
            (folder / "passwd").write_text("".join(f"{name}:x:{uid}:{uid}::/home/{name}:/bin/bash\n" for name, (uid, _) in people.items()))
            (folder / "shadow").write_text("".join(f"{name}:{hashed}:19000:0:99999:7:::\n" for name, (_, hashed) in people.items()))
            (folder / "sudoers").write_text("Defaults !visiblepw\n# %wheel ALL=(ALL) NOPASSWD: ALL\n%wheel ALL=(ALL) ALL\n")
            (folder / "sudoers.d/90-cloud-init-users").write_text("# User rules for admin\nadmin ALL=(ALL) NOPASSWD:ALL\n")
            (folder / "sudoers.d/ours").write_text("%ops ALL=(ALL:ALL) ALL\n")
            sudo = folder / "sudo"
            # As sudo -l -U prints it on Enterprise Linux and on Ubuntu.
            sudo.write_text("#!/bin/sh\n[ \"$1 $2\" = '-l -U' ] || exit 9\ncase $3 in\n"
                            "svc_ansible|domainuser) echo '    (ALL : ALL) ALL';;\nkeyonly) echo '    (ALL) NOPASSWD: ALL';;\n"
                            "admin) printf 'User admin may run the following commands on m:\\n    (ALL) ALL\\n    (ALL) NOPASSWD: ALL\\n';;\n"
                            "noword) printf 'User noword may run the following commands on m:\\n    (ALL : ALL) NOPASSWD: ALL\\n';;\n"
                            "plain|empty) echo \"User $3 is not allowed to run sudo on m.\"; exit 1;;\n*) echo wrong >&2; exit 9;; esac\n")
            sudo.chmod(0o755)
            script = answer(self.LOOK, self.LOOK["ansible.builtin.shell"])
            for name in ("passwd", "shadow", "sudoers"):
                script = script.replace(f"/etc/{name}", f"{work}/{name}")
            done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, env={"PATH": f"{work}:/usr/bin:/bin"})
            # An account of a directory is in neither file, and only the directory knows its password.
            directory = subprocess.run(["bash", "-c", script.replace("svc_ansible", "domainuser")], capture_output=True, text=True, timeout=30,
                                       env={"PATH": f"{work}:/usr/bin:/bin"})
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        # Who keeps sudo, who loses it, and where the rules are that go.
        self.assertEqual(done.stdout.splitlines(), ["svc_ansible", "-keyonly", "admin", "-noword", f"{work}/sudoers.d/90-cloud-init-users"])
        self.assertEqual((directory.returncode, directory.stderr), (0, ""))
        self.assertIn("domainuser", directory.stdout.splitlines())


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class GoodToKnowTests(unittest.TestCase):
    def test_accounts_with_an_ed25519_key_only_are_found(self):
        look = named(BEFORE, "Look for accounts that log in with an Ed25519 key only")
        with tempfile.TemporaryDirectory() as work:
            people = {"modern": "ssh-ed25519 AAAA a\n", "both": "ssh-ed25519 AAAA a\nssh-rsa AAAA b\n", "old": "ssh-rsa AAAA b\n",
                      "curve": "ssh-ed25519 AAAA a\necdsa-sha2-nistp384 AAAA c\n", "nokeys": None}
            for name, keys in people.items():
                Path(work, name, ".ssh").mkdir(parents=True)
                if keys:
                    Path(work, name, ".ssh/authorized_keys").write_text(keys)
            getent = Path(work, "getent")
            getent.write_text("#!/bin/sh\n" + "".join(f"echo {name}:x:1000:1000::{work}/{name}:/bin/bash\n" for name in people))
            getent.chmod(0o755)
            done = subprocess.run(["bash", "-c", look["ansible.builtin.shell"]], capture_output=True, text=True, timeout=30,
                                  env={"PATH": f"{work}:/usr/bin:/bin"})
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "modern\n", ""))
        self.assertEqual(listed("stig_also", stig_ed25519=command(0, "modern", "second")), [
            "modern, second: only an Ed25519 key can log in, and SSH refuses it after the fixes. Add an RSA key first."])

    def test_the_account_of_the_run_with_an_ed25519_key_only_stops_the_run(self):
        found = command(0, "svc_ansible", "opsadmin")
        self.assertEqual(listed(stig_ed25519=found), [
            "svc_ansible, the account this run logs in with, has only an Ed25519 key, and SSH refuses it after the fixes. "
            "Give it an RSA key, and check that a job still runs with that one."])
        self.assertEqual(listed("stig_also", stig_ed25519=found), [
            "opsadmin: only an Ed25519 key can log in, and SSH refuses it after the fixes. Add an RSA key first."])
        self.assertEqual(listed("stig_also", stig_ed25519=command(0, "svc_ansible")), [])

    def test_packages_that_go_are_named_and_a_share_that_needs_one_stops_the_run(self):
        look = named(BEFORE, "Look for network shares that need a package the fixes remove")
        report = dict(REPORT, fixes_remove=["gssproxy", "nfs-utils", "tuned"])
        self.assertEqual([looks(look, stig_report=changed) for changed in (report, dict(report, fixes_remove=["tuned"]), REPORT)],
                         [True, False, False])
        self.assertEqual(listed(stig_report=report), [])
        self.assertEqual(listed("stig_also", stig_report=report), [
            "The fixes remove these packages: gssproxy, nfs-utils, tuned. If this machine needs one, leave its rule, "
            "package_NAME_removed, out with an exceptions file."])
        # nfs-utils needs gssproxy, so leaving out the rule about one of them does not save the share.
        self.assertEqual(listed(stig_report=report, stig_shares=command(0, "/data", "/mnt/files")), [
            "The fixes remove the NFS client, and then these network shares are not mounted at the next start: /data, /mnt/files. To keep "
            "them, leave package_gssproxy_removed and package_nfs-utils_removed out with an exceptions file, as chapter 9 shows."])

    def test_a_nearly_full_file_system_with_the_audit_log_stops_the_run(self):
        for used, stops in (("84% /var", False), (" 85% /var", True), ("100% /", True)):
            points = listed(stig_audit_space=command(0, "Use% Mounted on", used))
            self.assertEqual(bool(points), stops, used)
        self.assertTrue(points[0].startswith("The file system / is 100% full and holds the audit log. After the fixes the audit service "
                                             "takes the whole machine off the network when 5% are left"), points)
        self.assertEqual(listed(stig_audit_space=command(1)), [])

    def test_pam_files_and_fips_mode_are_named_with_their_place(self):
        self.assertIn("make the profile in chapter 9, Machines whose PAM files another product changed.",
                      listed("stig_also", stig_pam=command(0, "changed"))[0])
        self.assertRegex((ROOT / "docs/09-security-benchmarks.md").read_text(), r"(?m)^##+ Machines whose PAM files another product changed$")
        fips, = listed("stig_also", stig_report=dict(REPORT, fixes_would=["fips"]))
        self.assertIn("On an Azure VM first make the setting that Run Command needs then", fips)

    def test_the_fixes_leave_changed_pam_files_alone(self):
        look = named(BEFORE, "Look whether another product changed the PAM files")
        with tempfile.TemporaryDirectory() as work:
            for name, body in (("authselect", 'case $1 in check) exit $CHECK;; current) exit $CURRENT;; esac; exit 9'),
                               ("rpm", '[ "$*" = "--quiet --verify pam" ] && exit $VERIFY; exit 9')):
                Path(work, name).write_text(f"#!/bin/sh\n{body}\n")
                Path(work, name).chmod(0o755)
            # A valid configuration; one that another product changed; none, as in a cloud image, and none with a changed file.
            for check, current, verify, printed in ((0, 0, 1, ""), (3, 0, 0, "changed\n"), (2, 2, 0, ""), (2, 2, 1, "changed\n")):
                done = subprocess.run(["sh", "-c", look["ansible.builtin.shell"]], capture_output=True, text=True, timeout=30,
                                      env={"PATH": f"{work}:/usr/bin:/bin", "CHECK": str(check), "CURRENT": str(current),
                                           "VERIFY": str(verify)})
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, printed, ""), (check, current, verify))

    def test_everything_is_looked_for_only_when_a_fix_would_do_it(self):
        gated = [task for task in BEFORE if "fixes_would" in str(task.get("when", ""))]
        self.assertEqual(len(gated), 7)
        for task in gated:
            self.assertIs(looks(task), True, task["name"])
            self.assertIs(looks(task, stig_report=dict(REPORT, fixes_would=[])), False, task["name"])


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class ListTests(unittest.TestCase):
    """STIG audit shows on every machine what STIG apply would refuse for, all at once."""

    SAY = named(BEFORE, "Say what to do before STIG apply")
    REFUSE = named(APPLY["tasks"], "Refuse the fixes while something has to be done before them")

    def shown(self, first, also):
        return answer(self.SAY, self.SAY["ansible.builtin.debug"]["msg"], stig_first=first, stig_also=also)

    def test_the_points_are_numbered_and_a_machine_without_any_says_so(self):
        self.assertEqual(self.shown(["One.", "Two."], ["Three."]), [
            "lab-alma: 260 rules fail, 10 of them CAT I. BEFORE STIG APPLY do this on it; the apply refuses until then",
            "1. One.", "2. Two.", "Good to know: Three."])
        self.assertEqual(self.shown([], []), ["lab-alma: 260 rules fail, 10 of them CAT I. Nothing has to be done before STIG apply"])

    def test_the_apply_refuses_until_the_list_is_empty(self):
        self.assertTrue(holds(self.REFUSE, stig_first=[]))
        self.assertFalse(holds(self.REFUSE, stig_first=["One."]))
        self.assertIn("No fix was applied to lab-alma. Do what the numbered list above says, 1 point. Then take the recovery point again, "
                      "so that it holds these changes, and run this again.", says(self.REFUSE, stig_first=["One."]))
        self.assertIn("2 points. Then", says(self.REFUSE, stig_first=["One.", "Two."]))

    def test_everything_is_said_at_once(self):
        points = listed(stig_passwords=command(0, "svc_ansible:75"), stig_sudo=command(0, "svc_ansible", "/etc/sudoers.d/a"),
                        stig_listening=ApplicationGuardTests.SOCKETS, stig_service_files=command(0, "/opt/shop/app.py"),
                        stig_unlisted_mounts=command(0, "/data"), stig_audit_space=command(0, "Use% Mounted on", " 91% /var"))
        self.assertEqual(len(points), 6)

    def test_an_audit_ends_with_one_line_for_each_machine(self):
        last = AUDIT["tasks"][-1]
        self.assertIs(last["run_once"], True)
        systems = tasks("playbooks/vars/stig_systems.yml")["stig_systems"]
        done = dict(REPORT, outcome_instances={"fail": 260}, since={"scan": "20261226T100000Z", "opened": ["RHEL-09-1"], "closed": ["b", "c"]})
        hosts = {"app01": {"stig_os_key": "RedHat-9", "stig_report": done, "stig_first": ["One.", "Two."]},
                 "app02": {"stig_os_key": "RedHat-9", "stig_first": [],
                           "stig_report": dict(REPORT, failed_by_category={"CAT I": 3}, outcome_instances={"fail": 14})},
                 "app03": {"stig_os_key": "RedHat-9", "stig_report": dict(done, mostly_skipped_for="system_with_kernel")},
                 "web01": {"stig_os_key": "Ubuntu-24.04"}, "app07": {"stig_os_key": "RedHat-9"}, "app08": {}}
        facts = dict(ansible_play_hosts_all=list(hosts), hostvars=hosts, stig_systems=systems)
        seen = ["app01: RHEL 9, 260 rules fail, 10 of them CAT I; since 20261226T100000Z 1 opened, 2 closed; 2 to do before STIG apply",
                "app02: RHEL 9, 14 rules fail, 3 of them CAT I",
                "app03: NOT A RESULT, because the scan skipped most of its rules; its message above says why"]
        failed = ["app07: no result; its message above says why", "app08: no result; its message above says why"]
        # The job of one system leaves the machines of the others out; the one for all systems names a machine that failed.
        self.assertEqual(answer(last, last["ansible.builtin.debug"]["msg"], AUDIT, stig_os_scope="RedHat-9", **facts), seen + failed)
        self.assertEqual(answer(last, last["ansible.builtin.debug"]["msg"], AUDIT, stig_os_scope="", **facts),
                         seen + ["web01: no result; its message above says why"] + failed)

    def test_both_jobs_look_after_their_scan(self):
        for play, scan in ((APPLY, "Record the posture before remediation"), (AUDIT, "Scan with the vendor tooling")):
            names = [task["name"] for task in play["tasks"]]
            look = next(task for task in play["tasks"] if task.get("ansible.builtin.import_tasks") == "../tasks/stig_before_fixes.yml")
            self.assertLess(names.index(named(play["tasks"], scan)["name"]), names.index(look["name"]))
        # DISA's file has no fixes, a scan that skipped most rules is no basis, and an earlier summarizer does not say.
        good = dict(stig_local_content=False, stig_report=REPORT)
        for changes, expected in (({}, True), ({"stig_local_content": True}, False), ({"stig_report": {}}, False),
                                  ({"stig_report": dict(REPORT, mostly_skipped_for="system_with_kernel")}, False)):
            conditions = iter(look["when"])
            self.assertIs(all(answer(look, "{{ " + condition + " }}", AUDIT, **{**good, **changes}) for condition in conditions), expected)


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class BeforeTheFirstFixTests(unittest.TestCase):
    BASIS = named(APPLY["tasks"], "Refuse the fixes when the scan before them is no basis for them")

    def test_a_scan_that_skipped_most_rules_or_an_unmatched_exception_stops_the_run(self):
        self.assertTrue(holds(self.BASIS))
        self.assertTrue(holds(self.BASIS, stig_report=dict(REPORT, tailoring={"left_out_unknown": []})))
        for report, reason in ((dict(REPORT, mostly_skipped_for="system_with_kernel"),
                                "skipped most of its rules, and the fixes would skip them as well. Check what the message in "
                                "capital letters above names, then run this again."),
                               (dict(REPORT, tailoring={"left_out_unknown": ["rule_x"]}),
                                "IDs that match no rule, as the message above says, so the fixes could change what you meant to "
                                "leave out. Correct those IDs, or remove them when this version of the content no longer has the"),
                               # The lab folder's own, earlier summarizer, or one that could not read the results.
                               ({"has_scanner_errors_or_unknowns": False}, "scripts/summarize_xccdf.py is older than this"),
                               (kept({"rc": 1, "stdout": "", "stderr": "Cannot summarize"}), "has no summary that this playbook")):
            with self.subTest(reason=reason):
                self.assertFalse(holds(self.BASIS, stig_report=report))
                text = says(self.BASIS, stig_report=report)
                self.assertTrue(text.startswith("No fix was applied to lab-alma. The "), text)
                self.assertIn(reason, text)

    def test_every_refusal_comes_first_and_the_stop_line_stands_right_above_the_fixes(self):
        names = [task["name"] for task in APPLY["tasks"]]
        stop = names.index("Say what is true if this run stops below this line")
        # FIPS mode, when it was asked for, is switched on after the fixes and before the one restart.
        self.assertEqual(names[stop + 1:stop + 11],
                         ["Apply the vendor remediation on Enterprise Linux", "Apply the vendor remediation on Ubuntu",
                          "Look whether FIPS mode is on", "Look whether FIPS mode waits for a restart on Enterprise Linux",
                          "Switch FIPS mode on with the vendor's tool on Enterprise Linux",
                          "Look whether FIPS mode waits for a restart on Ubuntu", "Switch FIPS mode on with Ubuntu Pro",
                          "Fetch the record of what each fix did to the controller", "Reboot only when explicitly approved",
                          "Record the posture after remediation"])
        self.assertFalse([task["name"] for task in APPLY["tasks"][stop:] if "ansible.builtin.assert" in task])
        self.assertLess(names.index("Record the posture before remediation"), names.index(self.BASIS["name"]))
        text = says(APPLY["tasks"][stop], stig_fetch_dir="/srv/r/S", stig_remote_dir="/var/log/stig-scans/S")
        self.assertIn("some or all of them are applied and there is no second scan. Open the machine's console", text)
        # The record is fetched before the restart, so it is at hand when the machine does not come back.
        self.assertIn("The scan before the fixes is in /srv/r/S/lab-alma. What the fixes did is on the machine in "
                      "/var/log/stig-scans/S, and beside that scan as soon as the last fix has run.", text)

    def test_the_record_of_the_fixes_goes_beside_the_two_scans(self):
        fetch = named(APPLY["tasks"], "Fetch the record of what each fix did")
        # Enterprise Linux has two passes: the second fixes what packages of the first brought with them.
        passes = named(APPLY["tasks"], "Apply the vendor remediation on Enterprise Linux")["loop"]
        records = [f"{name}.{kind}" for name in passes for kind in ("xml", "html")]
        self.assertEqual(passes, ["remediate", "remediate-again"])
        for family, files in (("RedHat", records), ("Debian", ["remediate.log"])):
            self.assertEqual(answer(fetch, fetch["loop"], ansible_facts={"os_family": family}), files)
        scan = scan_task("Fetch the results and report to the controller")["ansible.builtin.fetch"]
        self.assertEqual(Path(fetch["ansible.builtin.fetch"]["dest"]).parent, Path(scan["dest"]).parent)

    def test_a_content_file_is_refused_however_it_is_given(self):
        refusal = named(APPLY["pre_tasks"], "Refuse a local content file")
        self.assertTrue(holds(refusal, stig_content_file=""))
        self.assertFalse(holds(refusal, stig_content_file="content/rhel/9"))
        # A group for hosts of every system names the folder of each host, which is not known at this point.
        self.assertFalse(holds(refusal, stig_content_file=trusted("content/{{ stig_systems[stig_os_key].folder }}")))


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class OwnersPartTests(unittest.TestCase):
    """Except on Oracle Linux the content has no fix for FIPS mode, and on Ubuntu its fixes need fresh package lists."""

    REPORT = named(APPLY["tasks"], "Explain what to verify next")
    AFTER = dict(REPORT, failed_by_category={"CAT I": 3, "CAT II": 6, "CAT III": 2, "unrated": 0}, failed_before=259,
                 next_counts={"by_hand": 11}, failed_cat_i_ids=["RHEL-09-212010", "RHEL-09-212020", "RHEL-09-671010"])
    NEVER = command(0, "Password expires\t\t\t\t\t: never")

    def last(self, cat_i=None, **changes):
        report = self.AFTER if cat_i is None else dict(self.AFTER, failed_cat_i_ids=cat_i)
        run = {"allow_reboot": True, "stig_is_controller": False, "stig_password_dates": self.NEVER, "stig_fips_mode": False,
               "stig_fips_el": SKIPPED, "stig_fips_ubuntu": SKIPPED, "stig_report": report, **changes}
        lines = answer(self.REPORT, self.REPORT["ansible.builtin.debug"]["msg"], **run)
        for line in lines:
            self.assertNotRegex(line, r"\n|  ")
        return lines[3:-1]

    def test_fips_mode_stays_off_until_the_owner_asks_for_it(self):
        self.assertEqual(self.last(["RHEL-09-671010"]), [
            "FIPS mode is off, which is CAT I, and the content leaves it to you. To have this job switch it on with the vendor's tool, "
            'add "stig_fips_mode": true to its variable group. Chapter 9 says what to know first.'])
        self.assertEqual(self.last(["UBTU-24-600030"])[0][:21], "FIPS mode is off, whi")
        self.assertIs(yaml.safe_load((ROOT / "playbooks/stig/apply.yml").read_text())[0]["vars"]["stig_fips_mode"], False)
        self.assertIn("| `stig_fips_mode` | `false` | STIG apply |", (ROOT / "docs/settings.md").read_text())

    def test_what_the_vendors_tool_did_is_in_the_last_message(self):
        asked = dict(stig_fips_mode=True, stig_fips_el=command(0, "FIPS mode will be enabled."))
        # After the restart the rule passes, so there is nothing to say.
        self.assertEqual(self.last([], **asked), [])
        self.assertEqual(self.last(["RHEL-09-671010"], **asked), [
            "FIPS mode is switched on, and the scan after the restart still fails its rule. Look at /proc/sys/crypto/fips_enabled "
            "on the machine."])
        # So it is where the tool had run in an earlier job.
        self.assertEqual(self.last(["RHEL-09-671010"], stig_fips_mode=True)[0][:29], "FIPS mode is switched on, and")
        for waiting in (dict(allow_reboot=False), dict(stig_is_controller=True)):
            with self.subTest(waiting=waiting):
                self.assertEqual(self.last(["RHEL-09-671010"], **asked, **waiting),
                                 ["FIPS mode is switched on and takes effect with the next restart."])
        refused = dict(command(1), stderr_lines=["One moment, checking your subscription first", "This machine is not attached to an Ubuntu Pro subscription."])
        self.assertEqual(self.last(["UBTU-24-600030"], stig_fips_mode=True, stig_fips_ubuntu=refused), [
            "FIPS mode could not be switched on. The vendor's tool said: This machine is not attached to an Ubuntu Pro subscription."])

    def test_the_vendors_tool_runs_only_where_fips_mode_is_off(self):
        names = ("Look whether FIPS mode is on", "Look whether FIPS mode waits for a restart on Enterprise Linux",
                 "Switch FIPS mode on with the vendor's tool on Enterprise Linux", "Look whether FIPS mode waits for a restart on Ubuntu",
                 "Switch FIPS mode on with Ubuntu Pro")
        now, marker, el, status, ubuntu = (named(APPLY["tasks"], name) for name in names)
        self.assertEqual([task["ansible.builtin.command"]["argv"] for task in (now, el, status, ubuntu)],
                         [["cat", "/proc/sys/crypto/fips_enabled"], ["fips-mode-setup", "--enable"], ["pro", "status", "--format", "json"],
                          ["pro", "enable", "fips-updates", "--assume-yes"]])
        self.assertEqual(marker["ansible.builtin.stat"], {"path": "/etc/system-fips"})
        for task in (now, el, status, ubuntu):
            # The fixes are applied by now: a tool that fails must not end the run before the restart and the second scan.
            self.assertIs(task["failed_when"], False)
        for task in (now, marker, el, status, ubuntu):
            self.assertFalse(looks(task, stig_fips_mode=False))

        def enterprise(kernel, switched):
            return looks(el, stig_fips_mode=True, stig_fips_now=command(0, kernel), stig_fips_waits={"changed": False, "stat": {"exists": switched}})

        # Off; switched on and waiting for the restart, as after Oracle's own fix; on.
        self.assertEqual([enterprise("0", False), enterprise("0", True), enterprise("1", True)], [True, False, False])
        debian = dict(RUN["ansible_facts"], os_family="Debian", distribution="Ubuntu")

        def pro(*services, kernel=""):
            status = command(0, json.dumps({"attached": True, "services": [{"name": name, "status": state} for name, state in services]}))
            return looks(ubuntu, stig_fips_mode=True, ansible_facts=debian, stig_fips_pro=status,
                         stig_fips_now=command(0, kernel) if kernel else command(1))

        # An Ubuntu kernel without FIPS has no such file, and cat fails.
        self.assertTrue(pro(("esm-infra", "enabled"), ("fips-updates", "disabled"), ("usg", "enabled")))
        self.assertFalse(pro(("fips-updates", "enabled")))
        self.assertFalse(pro(("fips", "enabled"), ("fips-updates", "disabled")))
        self.assertFalse(pro(("fips-updates", "disabled"), kernel="1"))
        # Where pro cannot say, pro enable says why.
        self.assertTrue(looks(ubuntu, stig_fips_mode=True, ansible_facts=debian, stig_fips_pro=command(1), stig_fips_now=command(1)))
        self.assertEqual(answer(ubuntu, ubuntu["environment"], stig_is_controller=True), {"NEEDRESTART_SUSPEND": "1"})

    def test_ubuntus_package_lists_are_refreshed_before_the_fixes_or_nothing_is_applied(self):
        names = [task["name"] for task in APPLY["tasks"]]
        refresh, refuse = (named(APPLY["tasks"], name) for name in ("Refresh Ubuntu's package lists", "Refuse the fixes while Ubuntu's package lists"))
        self.assertEqual((refresh["ansible.builtin.apt"], refresh["when"]), ({"update_cache": True, "lock_timeout": 600}, "ansible_facts['os_family'] == 'Debian'"))
        # Between the last refusal about the machine and the line above the first fix.
        self.assertEqual(names[names.index(refuse["name"]) - 2:names.index(refuse["name"]) + 2],
                         ["Refuse the fixes while something has to be done before them", refresh["name"], refuse["name"],
                          "Say what is true if this run stops below this line"])
        self.assertTrue(holds(refuse, stig_lists=SKIPPED))
        self.assertTrue(holds(refuse, stig_lists={"changed": True, "cache_updated": True, "cache_update_time": 1798455000}))
        # As the module said it with a package source that did not answer.
        offline = {"changed": False, "failed": False, "msg": "Failed to update apt cache after 5 retries: "}
        self.assertFalse(holds(refuse, stig_lists=offline))
        self.assertEqual(says(refuse, stig_lists=offline),
                         "No fix was applied to lab-alma. Its package lists could not be refreshed, and the fixes would install nothing with old "
                         "ones. apt said: Failed to update apt cache after 5 retries. Repair the package sources, as Patch preview needs them "
                         "too, and run this again.")

    def test_the_list_before_the_fixes_names_what_fips_mode_means_on_azure(self):
        self.assertEqual(listed("stig_also", stig_fips_mode=True), [
            "With stig_fips_mode this run switches on FIPS mode. On an Azure VM first make the setting that Run Command needs then; "
            "docs/platform-azure.md has it."])
        self.assertEqual(listed("stig_also", stig_fips_mode=True, stig_report=dict(REPORT, fixes_would=["fips"]))[0][:16], "The fixes switch")
        # The audit has no such variable.
        self.assertEqual(listed("stig_also", play=AUDIT), [])


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class ScanTests(unittest.TestCase):
    def packages(self, distribution, kernel="5.14.0-687.el9_9.x86_64", local_content=False, installed=None):
        task = scan_task("Install the vendor SCAP scanner and content on Enterprise Linux")
        names = SKIPPED if installed is None else command(1, *installed)
        return answer(task, task["ansible.builtin.dnf"]["name"], stig_local_content=local_content, stig_oracle_kernel=names,
                      ansible_facts={"distribution": distribution, "kernel": kernel})

    def test_oracle_linux_gets_the_kernel_package_its_content_asks_for(self):
        vendor = ["openscap-scanner", "scap-security-guide", "openscap-engine-sce"]
        self.assertEqual(self.packages("AlmaLinux"), vendor)
        uek, neither = "6.12.0-204.92.4.el9uek.x86_64", ["package kernel is not installed", "package kernel-uek is not installed"]
        self.assertEqual(self.packages("OracleLinux", uek, installed=neither), vendor + [f"kernel-uek-{uek}"])
        self.assertEqual(self.packages("OracleLinux", installed=neither), vendor + ["kernel-5.14.0-687.el9_9.x86_64"])
        # One of the two is enough.
        self.assertEqual(self.packages("OracleLinux", uek, installed=[neither[0], "kernel-uek"]), vendor)
        # DISA's file has no script checks and asks for no such package.
        self.assertEqual(self.packages("RedHat", local_content=True), ["openscap-scanner"])

    def test_ubuntu_is_scanned_with_the_release_usg_calls_latest_unless_one_is_named(self):
        task = scan_task("Choose the usg profile this run scans with")
        # What usg 24.04.9 prints; disa_stig still means V1R1 there.
        listed = command(0, "cis_level1_server-v1.0.0:cis_level1_server:CIS:ubuntu2404:v1.0.0:ubuntu2404_CIS_1-v1.0.0:Latest stable:"
                            "ubuntu2404_CIS_1:1::::::",
                         "stig-v1r1:stig:STIG:ubuntu2404:V1R1:ubuntu2404_STIG_1-V1R1:Maintenance:ubuntu2404_STIG_1:1::::::",
                         "stig-v1r6:stig:STIG:ubuntu2404:V1R6:ubuntu2404_STIG_2-V1R6:Latest stable:ubuntu2404_STIG_2:2::::::")
        for asked, answered, expected in (("", listed, "stig-v1r6"), ("stig-v1r1", listed, "stig-v1r1"),
                                          ("", command(2, "usage: usg [-h]"), "disa_stig"), ("", command(0), "disa_stig")):
            with self.subTest(asked=asked, answered=answered["rc"]):
                self.assertEqual(answer(task, task["ansible.builtin.set_fact"]["stig_usg_chosen"], stig_usg_profile=asked,
                                        stig_usg_list=answered), expected)
        for play in (APPLY, AUDIT):
            self.assertEqual(play["vars"]["stig_usg_profile"], "")

    def test_one_setting_can_name_the_folder_of_each_hosts_own_system(self):
        # What a variable group for hosts of every system holds; Ansible works it out for each host.
        folder = trusted("content/{{ stig_systems[stig_os_key].folder }}")
        exceptions = trusted("content/{{ stig_systems[stig_os_key].folder }}/tailoring-prod.xml")
        note = scan_task("Note whether this scan uses a local SCAP content file or an exceptions file")
        facts = {"ansible_search_path": ["/opt/ansible-lab/playbooks/tasks"], "stig_content_file": "", "stig_tailoring_file": "",
                 "stig_systems": tasks("playbooks/vars/stig_systems.yml")["stig_systems"]}

        def source(name, key, **changes):
            return answer(note, note["ansible.builtin.set_fact"][name], AUDIT, **{**facts, "stig_os_key": key, **changes})

        for key, expected in (("OracleLinux-9", "/opt/ansible-lab/content/oracle/9"), ("Ubuntu-24.04", "/opt/ansible-lab/content/ubuntu/24.04")):
            with self.subTest(key=key):
                self.assertIs(source("stig_local_content", key, stig_content_file=folder), True)
                self.assertEqual(source("stig_content_source", key, stig_content_file=folder), expected)
                self.assertEqual(source("stig_tailoring_source", key, stig_tailoring_file=exceptions), f"{expected}/tailoring-prod.xml")
                # Without any setting, the shared playbook uses the file of the host's system, as the per-system one does.
                self.assertEqual(source("stig_tailoring_source", key), f"{expected}/tailoring.xml")

    def test_a_scan_that_is_no_result_ends_in_capital_letters(self):
        last = tasks("playbooks/tasks/stig_scan.yml")[-1]
        report = dict(REPORT, mostly_skipped_for="system_with_kernel", outcome_instances={"notapplicable": 385},
                      selected_result_instances=484)
        for found, shown in ((report, True), (REPORT, False), ({}, False)):
            self.assertIs(answer(last, "{{ " + last["when"] + " }}", stig_report=found), shown)
        self.assertTrue(says(last, stig_report=report).startswith(
            "lab-alma: THIS SCAN SKIPPED 385 OF 484 RULES. IT IS NOT A RESULT: DO NOT REPORT OR COMPARE ITS COUNTS. The content did "
            "not apply those rules here, mostly because its condition system_with_kernel does not hold on this machine."))

    def test_a_scan_that_the_system_ended_says_so_and_what_helps(self):
        # In December the kernel ended DISA's Ubuntu scan on a machine with 1 GiB of memory, and the job showed rc -9 only.
        explain = scan_task("Explain a scan that did not end as it should")
        for prefix, name in (("Scan against the profile in the local", "stig_scan_local"), ("Scan Enterprise Linux", "stig_scan_el")):
            scan, other = scan_task(prefix), {"stig_scan_local": SKIPPED, "stig_scan_el": SKIPPED}
            # The scan itself never fails, because Ansible's headline for that names no reason.
            self.assertIs(scan["failed_when"], False)
            for code, explained in ((0, False), (2, False), (1, True), (-9, True)):
                with self.subTest(scan=name, code=code):
                    results = {**other, name: {"rc": code}, "stig_local_content": name == "stig_scan_local"}
                    self.assertIs(looks(explain, **results), explained)
        self.assertIs(looks(explain, stig_scan_local=SKIPPED, stig_scan_el=SKIPPED, stig_local_content=False,
                            ansible_facts=dict(RUN["ansible_facts"], os_family="Debian")), False)
        ended = dict(stig_scan_local={"rc": -9}, stig_scan_el={"rc": -9})
        vendor = says(explain, stig_local_content=False, **ended)
        self.assertTrue(vendor.startswith("The system ended the scanner on lab-alma before it was through, with signal 9. Most often "
                                          "memory ran out; "), vendor)
        self.assertNotIn("Disable_Slow_Rules", vendor)
        self.assertIn("Disable_Slow_Rules, as stig_content_profile, leaves out the rules", says(explain, stig_local_content=True, **ended))
        # Any other end shows the last lines of the scanner's own error and nothing of the thousands of lines above it.
        broken = {"rc": 1, "stdout": "Title\n" * 5000, "stderr_lines": ["W: one", "OpenSCAP Error: Can't write to file audit.xml: No space left"]}
        text = says(explain, stig_local_content=False, stig_scan_el=broken, stig_scan_local=SKIPPED)
        self.assertEqual(text, "The scanner ended with an error on lab-alma, exit status 1. This scan changed nothing. It said: W: one "
                               "OpenSCAP Error: Can't write to file audit.xml: No space left")

    def test_an_exception_that_matches_no_rule_is_named_with_the_place_to_look(self):
        warn = scan_task("Warn about an exception that matches no rule")
        report = dict(REPORT, tailoring={"left_out_unknown": ["xccdf_org.ssgproject.content_rule_usb_storage"]})
        for found, shown in ((report, True), (dict(REPORT, tailoring={}), False), (REPORT, False), ({}, False)):
            self.assertIs(answer(warn, "{{ " + warn["when"] + " }}", stig_report=found), shown)
        text = says(warn, stig_report=report, stig_tailoring_source="/opt/ansible-lab/content/rhel/9/tailoring.xml")
        self.assertIn("1 ID(s) in the exceptions file tailoring.xml match no rule or group of this content: "
                      "xccdf_org.ssgproject.content_rule_usb_storage. Nothing was left out for them, and STIG apply starts no "
                      "fix with such a file. The rule_id column of the findings file has the IDs of the open rules", text)

    def test_next_steps_are_shown_where_a_reader_acts_on_them(self):
        task = scan_task("Say what the open rules need next")
        report = dict(REPORT, next_steps=["3 x run it again: a, b, c"])
        for phase, found, shown in (("audit", report, True), ("after", report, True), ("before", report, False), ("audit", {}, False)):
            with self.subTest(phase=phase, found=bool(found)):
                self.assertIs(answer(task, "{{ " + task["when"] + " }}", stig_phase=phase, stig_report=found), shown)
        self.assertEqual(answer(task, task["ansible.builtin.debug"]["msg"], stig_report=report),
                         ["lab-alma: what the open rules need next", "3 x run it again: a, b, c"])

    def test_an_audit_without_its_system_names_the_hosts_that_dropped_out(self):
        stop = named(AUDIT["pre_tasks"], "Stop when no host in the run has the system this playbook audits")
        facts = {"ansible_play_hosts_all": ["lab-oracle", "lab-alma"], "ansible_play_hosts": ["lab-alma"],
                 "stig_os_scope": "OracleLinux-9", "hostvars": {"lab-alma": {"stig_os_key": "AlmaLinux-9"}},
                 "stig_systems": tasks("playbooks/vars/stig_systems.yml")["stig_systems"]}
        alone = says(stop, AUDIT, **dict(facts, ansible_play_hosts_all=["lab-alma"]))
        self.assertEqual(alone, "No host left in this run has Oracle Linux 9, so there is nothing to audit. The ones that are "
                                "left run AlmaLinux 9; run the STIG audit of that system instead, or add a host with Oracle "
                                "Linux 9 to the inventory.")
        # In December the machine was on and refused the login, so its own message says what is wrong, not this one.
        self.assertEqual(says(stop, AUDIT, **facts), alone + " Not counted: lab-oracle, for which the run ended above. If you mean "
                                                             "one of these, put right what its message there says and run this again.")


if __name__ == "__main__":
    unittest.main()
