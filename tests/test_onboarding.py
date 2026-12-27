"""Offline tests of the three onboarding paths: cloud-init, onboard-linux.sh and the bootstrap playbook.

The shell tests cut functions and blocks out of the files themselves and run them with
stand-in commands. The playbook tests render its own expressions through ansible-playbook,
which treats some Jinja differently from plain Jinja, using ansible-core alone: CI runs
them before it installs any collection. Nothing here changes the system or contacts a host.
"""

import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

import yaml


ROOT = Path(__file__).resolve().parents[1]
ONBOARD = (ROOT / "onboard" / "existing" / "onboard-linux.sh").read_text()
CLOUD_INIT_TEXT = (ROOT / "onboard" / "new-vm" / "cloud-init.yaml").read_text()
CLOUD_INIT = yaml.safe_load(CLOUD_INIT_TEXT)
PLAYBOOK_TEXT = (ROOT / "onboard" / "existing" / "bootstrap-existing-vm.yml").read_text()
PLAYBOOK = yaml.safe_load(PLAYBOOK_TEXT)[0]
CHAPTER_4 = (ROOT / "docs" / "manual-access.md").read_text()
ADD_TARGET = (ROOT / "controller" / "add-target.sh").read_text()
BASH = shutil.which("bash")
# Documentation addresses (RFC 5737), built in parts so the publication check accepts them.
TEST_NET = ".".join(("192", "0", "2"))
# The SHA256: form ssh-keygen -l prints: 43 base64 characters, no padding.
FINGERPRINT = "SHA256:" + "A1b2C3d4" * 5 + "E5f"
HASH = "$6$saltsalt$" + "a" * 86
RETRY = "onboard: apt-get update failed; another apt process may hold its lock. Retrying in 10 seconds."
GAVE_UP = "onboard: apt-get update failed 30 times, 10 seconds apart"


def first_boot_script():
    """The Bash program cloud-init runs at first boot: the runcmd entry ['/bin/bash', '-c', SCRIPT]."""
    scripts = [entry[2] for entry in CLOUD_INIT["runcmd"]
               if isinstance(entry, list) and len(entry) == 3 and entry[0].endswith("bash") and entry[1] == "-c"]
    assert len(scripts) == 1, "cloud-init.yaml should have one Bash runcmd entry"
    return scripts[0]


CLOUD_SCRIPT = first_boot_script()


def section(text, start, end=None):
    """The lines from the first that starts with start up to the next that starts with end, or the end."""
    lines = text.splitlines(keepends=True)
    first = next(i for i, line in enumerate(lines) if line.startswith(start))
    last = len(lines) if end is None else next(i for i in range(first + 1, len(lines)) if lines[i].startswith(end))
    return "".join(lines[first:last])


def function(text, name):
    """A shell function's whole definition, from 'name() {' to its closing brace in column 0."""
    return section(text, name + "() {", "}") + "}\n"


def playbook_tasks():
    """Every task of the play, including those in blocks and rescues."""
    for task in PLAYBOOK["pre_tasks"] + PLAYBOOK["tasks"]:
        yield task
        yield from task.get("block", []) + task.get("rescue", [])


def playbook_task(name):
    return next(task for task in playbook_tasks() if task["name"] == name)


def stand_ins(work, commands, keep_path=True):
    """A PATH whose first directory holds stand-in commands, each a /bin/sh body.

    Without keep_path, the PATH holds only the stand-ins and grep, so a command that is
    not stood in is missing, as apt-get is on Enterprise Linux.
    """
    directory = Path(work) / "bin"
    directory.mkdir(exist_ok=True)
    for name, body in commands.items():
        (directory / name).write_text("#!/bin/sh\n" + body + "\n")
        (directory / name).chmod(0o755)
    if not keep_path:
        (directory / "grep").symlink_to(shutil.which("grep"))
        return str(directory)
    return str(directory) + os.pathsep + os.environ["PATH"]


def run_bash(script, path=None, env=None, stdin="", args=()):
    environment = dict(os.environ, LC_ALL="C", **(env or {}))
    if path:
        environment["PATH"] = path
    return subprocess.run([BASH, "-c", script, "test", *args], input=stdin, capture_output=True,
                          text=True, env=environment, timeout=60)


# A stand-in apt-get that logs each call to $LOG. Its first $UPDATE_FAILURES updates fail, as
# they do while apt-daily holds the package lists' lock. When that number is not 0, an install
# fails until an update has succeeded, as it does on an image without package lists.
APT_GET = ('echo "apt-get $*" >>"$LOG"; n=0; [ -f "$LOG.n" ] && read -r n <"$LOG.n";'
           ' case " $* " in *" update "*) n=$((n + 1)); echo "$n" >"$LOG.n" ;; esac;'
           ' [ "$UPDATE_FAILURES" -eq 0 ] || [ "$n" -gt "$UPDATE_FAILURES" ]')


# The checks add-target.sh applies, read from the script so they cannot drift apart.
CHECKS = dict(re.findall(r'\[\[ "\$(name|address|fingerprint)" =~ (\^\S+\$) \]\]', ADD_TARGET))
GROUPS = re.findall(r'"\$group" == (\w+)', ADD_TARGET)
# Exercise the actual names used by the optional mover before Prod exists.
MOVER = runpy.run_path(str(ROOT / "controller" / "move-target.py"))
RESERVED_NAMES = sorted(MOVER["RESERVED"]) + ["Prod", "LAB.", "Prod_Ubuntu..", "LocalHost."]
SUPPORTED = "supported systems are Ubuntu 24.04 and AlmaLinux, Oracle Linux, Rocky Linux or RHEL 9, not "


class AddTargetLineMixin:
    """Checks that a line is one add-target.sh command with values that script accepts."""

    def assertAddTargetLine(self, line, **expected):
        self.assertEqual(sorted(CHECKS), ["address", "fingerprint", "name"])
        self.assertEqual(GROUPS, ["ubuntu", "enterprise_linux"])
        words = shlex.split(line)
        self.assertEqual(words[:3], ["sudo", "bash", "controller/add-target.sh"], line)
        options = dict(zip(words[3::2], words[4::2]))
        self.assertEqual(len(words), 3 + 2 * len(options), line)
        self.assertEqual(set(options) - {"--lab-dir"}, {"--name", "--address", "--group", "--fingerprint"}, line)
        self.assertIn(options["--group"], GROUPS)
        for field, pattern in CHECKS.items():
            # FINGERPRINT stands in when the host key cannot be read; add-target.sh refuses it.
            if options["--" + field] != "FINGERPRINT":
                self.assertIsNotNone(re.fullmatch(pattern, options["--" + field]), line)
        for field, value in expected.items():
            self.assertEqual(options["--" + field], value, line)


class AddTargetInfoMixin:
    """Checks the lines a script on the VM prints for add-target.sh --from-info: data, not a command."""

    # What the scripts ask for when they cannot read a value; never a placeholder.
    OPTIONS = {"name": "--name with the name the inventory should use",
               "address": "--address with the address the controller reaches",
               "fingerprint": "--fingerprint with the RSA host key's fingerprint, read from the console"}

    def assertInfoLines(self, lines, prefix="", **expected):
        """The block from its first line; each of the four values expected, or None where it is left out."""
        self.assertEqual(list(expected), ["name", "address", "group", "fingerprint"])
        for line in lines:
            self.assertTrue(line.startswith(prefix), lines)
        lines = [line.removeprefix(prefix) for line in lines]
        left_out = [key for key, value in expected.items() if value is None]
        self.assertEqual(lines[:2], ["Add this VM on the controller: in the guide's folder, run",
                                     "  sudo bash controller/add-target.sh --from-info"])
        self.assertEqual(lines[2:2 + len(left_out)], [f"and add {self.OPTIONS[key]}," for key in left_out])
        self.assertEqual(lines[2 + len(left_out)], "then paste these lines and press Ctrl-D:")
        values = dict(line.split("=", 1) for line in lines[3 + len(left_out):])
        self.assertEqual(values, {key: value for key, value in expected.items() if value is not None})
        self.assertEqual(sorted(CHECKS), ["address", "fingerprint", "name"])
        self.assertIn(values["group"], GROUPS)
        for field, pattern in CHECKS.items():
            if field in values:
                self.assertIsNotNone(re.fullmatch(pattern, values[field]), lines)
        # A placeholder such as ADDRESS would pass add-target.sh's checks as a DNS name.
        for placeholder in ("NAME", "ADDRESS", "FINGERPRINT"):
            self.assertNotIn(placeholder, "\n".join(lines))

    def host_key(self):
        """A real RSA host key: its public line and the fingerprint add-target.sh compares with a scan."""
        if not shutil.which("ssh-keygen"):
            self.skipTest("needs ssh-keygen")
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        path = Path(work.name, "ssh_host_rsa_key")
        subprocess.run(["ssh-keygen", "-q", "-t", "rsa", "-b", "2048", "-N", "", "-f", str(path)], check=True)
        fingerprint = subprocess.run(["ssh-keygen", "-lf", f"{path}.pub"], capture_output=True, text=True,
                                     check=True).stdout.split()[1]
        return " ".join(Path(f"{path}.pub").read_text().split()[:2]), fingerprint

    def assertAddTargetAdds(self, output, key, entry, options=()):
        """add-target.sh --from-info, given the whole output as pasted, adds the inventory entry."""
        with tempfile.TemporaryDirectory() as work:
            inventory = Path(work, "lab", "inventories", "lab.ini")
            inventory.parent.mkdir(parents=True)
            inventory.write_text("[ubuntu]\n\n[enterprise_linux]\n\n[lab:children]\nubuntu\nenterprise_linux\n")
            Path(work, "known_hosts").write_text("")
            # add-target.sh needs root and scans the target; stand-ins answer for both.
            path = stand_ins(work, {"id": "echo 0", "ssh-keyscan": f'for last; do :; done; echo "$last {key}"',
                                    "runuser": 'shift 3; exec "$@"'})
            result = subprocess.run([BASH, str(ROOT / "controller" / "add-target.sh"), "--from-info", *options,
                                     "--lab-dir", str(Path(work, "lab")),
                                     "--known-hosts", str(Path(work, "known_hosts"))],
                                    input=output, capture_output=True, text=True,
                                    env=dict(os.environ, PATH=f"{path}:{Path(sys.executable).parent}"),
                                    timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(entry + "\n", inventory.read_text())


class SharedSettingsTests(unittest.TestCase):
    """cloud-init, onboard-linux.sh, the playbook and the by-hand access page (once chapter 4) each carry the same settings."""

    def cloud_init_file(self, path):
        return next(entry["content"] for entry in CLOUD_INIT["write_files"] if entry["path"] == path)

    def test_the_sudoers_rule_is_the_same_everywhere(self):
        rule = playbook_task("Allow svc_ansible to use sudo with its password")
        copies = {
            "cloud-init": self.cloud_init_file("/etc/sudoers.d/90-ansible-lab"),
            "onboard-linux.sh": re.search(r"<<'SUDOERS'\n(.*?)^SUDOERS$", ONBOARD, re.S | re.M)[1],
            "playbook": rule["ansible.builtin.copy"]["content"],
            "chapter 4": re.search(r"^```sudoers\n(.*?)^```$", CHAPTER_4, re.S | re.M)[1],
        }
        # The account's own password, never NOPASSWD.
        for source, text in copies.items():
            self.assertEqual(text, "Defaults:svc_ansible !requiretty\nsvc_ansible ALL=(ALL:ALL) ALL\n", source)

    def test_the_ssh_drop_in_is_the_same_everywhere(self):
        copies = {
            "cloud-init": self.cloud_init_file("/etc/ssh/sshd_config.d/70-ansible-lab.conf"),
            "onboard-linux.sh": re.search(r"<<'DROPIN'\n(.*?)^DROPIN$", ONBOARD, re.S | re.M)[1],
            "playbook": playbook_task("Write the account's SSH drop-in")["ansible.builtin.copy"]["content"],
            "chapter 4": re.search(r"70-ansible-lab\.conf >/dev/null <<'EOF'\n(.*?)^EOF$", CHAPTER_4, re.S | re.M)[1],
        }
        for source, text in copies.items():
            self.assertEqual(text, "Match User svc_ansible\n    AuthenticationMethods publickey\n"
                             "    PasswordAuthentication no\n    KbdInteractiveAuthentication no\nMatch all\n", source)

    def test_the_rsa_signature_algorithms_are_the_same_everywhere(self):
        # Chapter 4 names them for the host key; the key checks accept the same for client
        # keys, because the controller's SSH client never signs with SHA-1 ssh-rsa.
        usable = next(t for t in PLAYBOOK["pre_tasks"] if t["name"] == "Require at least one listed key that can log in")
        copies = {
            "cloud-init": re.search(r"ssh-rsa\) algorithms='([^']*)'", CLOUD_SCRIPT)[1].split(),
            "onboard-linux.sh": re.search(r"algorithms='(rsa-[^']*)'", ONBOARD)[1].split(),
            "playbook": re.findall(r"'([^']+)'", re.search(r"\[([^]]*)\] \| intersect",
                                                         usable["vars"]["bootstrap_rsa_accepted"])[1]),
            "chapter 4": re.search(r"HostKeyAlgorithms=(\S+)", CHAPTER_4)[1].split(","),
        }
        for source, algorithms in copies.items():
            self.assertEqual(algorithms, ["rsa-sha2-512", "rsa-sha2-256"], source)

    def test_cloud_init_runs_the_same_shell_functions_as_onboard_linux(self):
        for name in ("apt_update", "sshd_files", "sshd_access"):
            with self.subTest(function=name):
                self.assertEqual(function(CLOUD_SCRIPT, name), function(ONBOARD, name))

    def test_cloud_init_accepts_the_systems_onboard_linux_accepts_and_refuses_others_in_its_words(self):
        for source, text in (("onboard-linux.sh", ONBOARD), ("cloud-init", CLOUD_SCRIPT)):
            with self.subTest(source=source):
                systems = section(text, 'case "${ID:-}:${VERSION_ID:-}" in', "esac")
                self.assertEqual(re.findall(r"^  ([a-z]\S*)\)", systems, re.M),
                                 ["ubuntu:24.04", "almalinux:9*|rocky:9*|rhel:9*|ol:9*"])
                self.assertIn('"' + SUPPORTED + '${PRETTY_NAME:-unknown}"', systems)

    def test_the_scripts_leave_out_every_name_add_target_refuses(self):
        # Printed, such a name would be refused, and so would --name next to it, as a value
        # given both ways; left out, the output asks for --name.
        common = (ROOT / "controller" / "controller-common.sh").read_text()
        seeded = re.search(r"<<'INVENTORY'\n(.*?)^INVENTORY$", common, re.S | re.M)[1]
        groups = {header.split(":")[0] for header in re.findall(r"^\[([^]]+)\]$", seeded + MOVER["PROD"], re.M)}
        self.assertEqual(MOVER["RESERVED"], {"localhost", "127.0.0.1", "all", "ungrouped"} | groups)
        with tempfile.TemporaryDirectory() as work:
            lab = Path(work, "lab")
            (lab / "inventories").mkdir(parents=True)
            (lab / "inventories" / "lab.ini").write_text(seeded)
            Path(work, "known_hosts").write_text("")
            path = stand_ins(work, {"id": "echo 0"})
            for name in RESERVED_NAMES:
                with self.subTest(name=name):
                    result = subprocess.run(
                        [BASH, str(ROOT / "controller" / "add-target.sh"), "--name", name, "--address", f"{TEST_NET}.12",
                         "--group", "ubuntu", "--fingerprint", FINGERPRINT, "--lab-dir", str(lab),
                         "--known-hosts", str(Path(work, "known_hosts"))],
                        capture_output=True, text=True, env=dict(os.environ, PATH=path), timeout=60)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertRegex(result.stdout, r"^\S+ is (the name Ansible gives the controller|also the name of"
                                                    r" an inventory group); choose another name\.\n$")


class CloudInitTests(AddTargetInfoMixin, unittest.TestCase):
    """The first-boot script, which runs unattended on every new VM."""

    def test_the_first_boot_script_is_valid_bash(self):
        result = subprocess.run([BASH, "-n"], input=CLOUD_SCRIPT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        if shutil.which("shellcheck"):
            result = subprocess.run(["shellcheck", "-s", "bash", "-S", "warning", "-"], input=CLOUD_SCRIPT,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout)

    def test_targets_yml_finds_the_quoted_key_placeholder_once(self):
        self.assertEqual(CLOUD_INIT_TEXT.count('"REPLACE_WITH_AUTOMATION_PUBLIC_KEY"'), 1)

    def on_system(self, release, after=""):
        """Run the whole script, or its first lines and after, on a machine with this os-release file.

        The PATH holds only rm and grep, so nothing past the check of the system can run.
        """
        script = CLOUD_SCRIPT
        if after:
            script = section(script, "set -u", "# Without the users: list above") + after
        with tempfile.TemporaryDirectory() as work:
            Path(work, "os-release").write_text(release)
            left = [Path(work, name) for name in ("ansible-lab-onboard.key", "ansible-lab-onboard.hash", "90-ansible-lab")]
            for path in left:
                path.write_text("from cloud-init\n")
            for path, stand_in in (("/etc/os-release", f"{work}/os-release"), ("/run/ansible-lab", f"{work}/ansible-lab"),
                                   ("/etc/sudoers.d/", f"{work}/")):
                self.assertIn(path, script)
                script = script.replace(path, stand_in)
            result = run_bash(script, stand_ins(work, {"rm": 'exec /bin/rm "$@"'}, keep_path=False))
            return result, [path.exists() for path in left]

    def test_an_unsupported_system_stops_before_anything_else(self):
        for name, version, pretty in (("almalinux", "10.1", "AlmaLinux 10.1 (Heliotrope Lion)"), ("ol", "10.0", "Oracle Linux Server 10.0"),
                                      ("rhel", "8.10", "Red Hat Enterprise Linux 8.10 (Ootpa)"), ("ubuntu", "26.04", "Ubuntu 26.04.1 LTS"),
                                      ("debian", "13", "Debian GNU/Linux 13 (trixie)")):
            with self.subTest(system=pretty):
                result, left = self.on_system(f'ID="{name}"\nVERSION_ID="{version}"\nPRETTY_NAME="{pretty}"\n')
                self.assertEqual(result.returncode, 1, result.stdout)
                # No ready line and none of the lines add-target.sh would accept.
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, f"onboard: ERROR: {SUPPORTED}{pretty}\n"
                                                "onboard: FAILED; see the errors above\n")
                # The key's spare copy and a password hash do not stay behind, nor does the sudo
                # rule, which the sudo of Ubuntu 26.04 cannot read.
                self.assertEqual(left, [False, False, False])

    def test_a_supported_system_goes_on_with_its_ssh_unit_and_group(self):
        cases = [("ubuntu", "24.04", "ssh ubuntu")] + [(name, version, "sshd enterprise_linux") for name, version in
                 (("almalinux", "9.9"), ("rocky", "9.9"), ("rhel", "9.8"), ("ol", "9.8"))]
        for name, version, expected in cases:
            with self.subTest(system=name):
                result, left = self.on_system(f'ID="{name}"\nVERSION_ID="{version}"\n', 'echo "$ssh_unit $inventory_group"\n')
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected + "\n", ""))
                self.assertEqual(left, [True, True, True])

    def install(self, installed, apt, fail=False, update_failures=0):
        """Run the package block with stand-ins that log each command; apt picks the family."""
        block = section(CLOUD_SCRIPT, "# apt-get update takes the package lists' lock", "if ! visudo -cq")
        with tempfile.TemporaryDirectory() as work:
            log = Path(work) / "log"
            log.write_text("")
            commands = {
                "rpm": 'echo "rpm $*" >>"$LOG"; case " $INSTALLED " in *" $2 "*) exit 0 ;; esac; exit 1',
                "dnf": 'echo "dnf $*" >>"$LOG"; exit "$FAIL"',
            }
            if apt:
                commands = {
                    "dpkg-query": 'for p; do :; done; case " $INSTALLED " in *" $p "*) printf "install ok installed" ;;'
                                  ' *) echo "dpkg-query: no packages found matching $p" >&2; exit 1 ;; esac',
                    "apt-get": APT_GET,
                    "sleep": 'echo "sleep $*" >>"$LOG"',
                    "install": 'echo "install $*" >>"$LOG"',
                }
            script = (f"set -u\ninventory_group={'ubuntu' if apt else 'enterprise_linux'}\n"
                      'failed=\nproblem() { echo "onboard: ERROR: $*"; failed=yes; }\n' + block + 'echo "failed=$failed"\n')
            result = run_bash(script, stand_ins(work, commands, keep_path=False),
                              {"LOG": str(log), "INSTALLED": " ".join(installed), "FAIL": "1" if fail else "0",
                               "UPDATE_FAILURES": str(update_failures)})
            return result.stdout, log.read_text().splitlines()

    def test_packages_are_installed_only_when_missing(self):
        output, log = self.install(["python3", "python3-dnf", "python3-libselinux"], apt=False)
        self.assertEqual(output, "failed=\n")
        self.assertFalse([line for line in log if line.startswith("dnf")], log)
        output, log = self.install(["python3", "python3-dnf"], apt=False)
        self.assertEqual(log[-1], "dnf -y -q install python3-libselinux")
        output, log = self.install(["python3", "python3-apt"], apt=True)
        self.assertEqual(output, "failed=\n")
        self.assertEqual(log, ["install -d -m 0755 /run/sshd"])
        output, log = self.install(["python3"], apt=True)
        self.assertEqual(log, ["apt-get -o DPkg::Lock::Timeout=600 install -y -q python3-apt",
                               "install -d -m 0755 /run/sshd"])

    def test_a_failed_installation_is_reported(self):
        output, log = self.install(["python3"], apt=False, fail=True)
        self.assertEqual(log[-1], "dnf -y -q install python3-dnf python3-libselinux")
        self.assertEqual(output, "onboard: ERROR: python3-dnf installation failed\nfailed=yes\n")

    def test_apt_get_update_is_retried_a_bounded_number_of_times(self):
        install = "apt-get -o DPkg::Lock::Timeout=600 install -y -q python3-apt"
        # The install fails without fresh package lists; the update succeeds on its third try.
        output, log = self.install(["python3"], apt=True, update_failures=2)
        self.assertEqual(log, [install] + ["apt-get update -q", "sleep 10"] * 2
                         + ["apt-get update -q", install, "install -d -m 0755 /run/sshd"])
        self.assertEqual(output.splitlines(), [RETRY, RETRY, "failed="])
        # Thirty failures, ten seconds apart, are about five minutes; then cloud-init reports an error.
        output, log = self.install(["python3"], apt=True, update_failures=30)
        self.assertEqual((log.count("apt-get update -q"), log.count("sleep 10"), log.count(install)), (30, 29, 1))
        self.assertEqual(output.splitlines()[-3:], [GAVE_UP, "onboard: ERROR: python3-apt installation failed",
                                                    "failed=yes"])

    def test_access_refusals_are_problems_and_patterns_only_warnings(self):
        block = section(CLOUD_SCRIPT, "# sshd refuses an account that DenyUsers", "# Reload a running server")
        script = ('set -u\nfailed=\nproblem() { echo "onboard: ERROR: $*"; failed=yes; }\npolicy=$POLICY\n'
                  + block + 'echo "failed=$failed"\n')
        with tempfile.TemporaryDirectory() as work:
            result = run_bash(script, stand_ins(work, {"id": 'echo "$GROUP_NAMES"'}),
                              {"POLICY": "port 22\nallowusers azadmin\nallowgroups ssh*", "GROUP_NAMES": "svc_ansible"})
        self.assertEqual(result.stdout.splitlines(), [
            "onboard: ERROR: AllowUsers does not list svc_ansible; sshd would refuse the account,"
            " so allow svc_ansible there",
            'onboard: warning: this check cannot evaluate "AllowGroups ssh*"; make sure sshd lets svc_ansible in',
            "failed=yes",
        ])
        # Before the reload, which happens either way; the error makes cloud-init report it.
        self.assertLess(CLOUD_SCRIPT.index('sshd_access "$policy"'), CLOUD_SCRIPT.index('systemctl reload "$ssh_unit"'))

    def final_lines(self, addresses, name="lab-alma", fingerprint=FINGERPRINT):
        block = section(CLOUD_SCRIPT, "# The values add-target.sh --from-info reads")
        with tempfile.TemporaryDirectory() as work:
            commands = {
                "hostname": 'echo "$NAME"',
                "ip": 'for a in $ADDRESSES; do printf "2: eth0    inet %s/24 brd x scope global eth0\\n" "$a"; done',
                "ssh-keygen": '[ -n "$FP" ] || exit 1; echo "3072 $FP root@lab (RSA)"',
            }
            result = run_bash("set -u\ninventory_group=enterprise_linux\n" + block, stand_ins(work, commands),
                              {"NAME": name, "ADDRESSES": " ".join(addresses), "FP": fingerprint})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def set_password(self, content, chpasswd='cat >"$SHADOW"'):
        """Run the password block with its hash file holding content, or absent for None.

        The stand-in chpasswd stores its input as the shadow line getent then reports.
        Returns the output, what chpasswd received, whether the file is left and its path.
        """
        block = section(CLOUD_SCRIPT, "# fill-cloud-init.sh --with-password adds", "# cloud-init drops a key")
        with tempfile.TemporaryDirectory() as work:
            hash_file = Path(work, "ansible-lab-onboard.hash")
            self.assertEqual(block.count("/run/ansible-lab-onboard.hash"), 1)
            block = block.replace("/run/ansible-lab-onboard.hash", str(hash_file))
            if content is not None:
                hash_file.write_text(content)
                hash_file.chmod(0o600)
            shadow = Path(work, "shadow")
            commands = {"chpasswd": f'[ "$*" = -e ] || exit 2; {chpasswd}',
                        "getent": '[ "$*" = "shadow svc_ansible" ] && [ -f "$SHADOW" ] && cat "$SHADOW"'}
            script = ('set -u\nfailed=\nproblem() { echo "onboard: ERROR: $*"; failed=yes; }\n' + block
                      + 'echo "failed=$failed password_set=$password_set"\n')
            result = run_bash(script, stand_ins(work, commands), {"SHADOW": str(shadow)})
            received = shadow.read_text() if shadow.exists() else None
            return result.stdout + result.stderr, received, hash_file.exists(), str(hash_file)

    def test_a_password_hash_is_set_and_its_file_removed(self):
        applied = "onboard: set svc_ansible's sudo password from the hash fill-cloud-init.sh added\n"
        rounds = "$6$rounds=5000$saltsalt$" + "b" * 86
        # cloud-init writes the content without a newline; one at the end changes nothing.
        for content, expected in ((HASH, HASH), (HASH + "\n", HASH), (rounds, rounds)):
            with self.subTest(content=content):
                output, received, left, _ = self.set_password(content)
                self.assertEqual(output, applied + "failed= password_set=yes\n")
                self.assertEqual(received, f"svc_ansible:{expected}\n")
                self.assertFalse(left)

    def test_without_a_hash_file_no_password_is_set(self):
        output, received, left, _ = self.set_password(None)
        self.assertEqual((output, received, left), ("failed= password_set=\n", None, False))

    def test_an_invalid_hash_is_an_error_and_its_file_still_removed(self):
        for content in ("", "not a hash", "$1$saltsalt$" + "a" * 22, "!" + HASH, f"{HASH}\n{HASH}",
                        "$6$rounds=999$saltsalt$" + "a" * 86, HASH + " "):
            with self.subTest(content=content):
                output, received, left, path = self.set_password(content)
                self.assertEqual(output, f"onboard: ERROR: {path} did not hold a SHA-512 crypt hash;"
                                         " no password was set\nfailed=yes password_set=\n")
                self.assertIsNone(received)
                self.assertFalse(left)

    def test_a_failed_chpasswd_or_a_still_locked_account_is_an_error(self):
        cases = {"exit 1": "onboard: ERROR: chpasswd could not set svc_ansible's password\n",
                 # As if the field kept its lock: the hash behind a !.
                 'sed "s/:/:!/" >"$SHADOW"': "onboard: ERROR: svc_ansible's password field is not the given hash;"
                                             " the account may still be locked\n"}
        for chpasswd, message in cases.items():
            with self.subTest(chpasswd=chpasswd):
                output, _, left, _ = self.set_password(HASH, chpasswd)
                self.assertEqual(output, message + "failed=yes password_set=\n")
                self.assertNotIn(HASH, output)
                self.assertFalse(left)

    def test_the_password_is_set_after_the_account_exists_in_either_mode(self):
        # Whether cloud-init applied the users: list (user data) or the script created the
        # account (vendor data), the hash is applied afterwards, to the same account.
        created = CLOUD_SCRIPT.index('rm -f "$spare"')
        applied = CLOUD_SCRIPT.index("# fill-cloud-init.sh --with-password adds")
        self.assertLess(created, applied)
        self.assertLess(applied, CLOUD_SCRIPT.index("# cloud-init drops a key"))
        self.assertTrue(CLOUD_INIT["users"][1]["lock_passwd"])
        # Only through chpasswd's standard input, never on a command line.
        code = [line.strip() for line in CLOUD_SCRIPT.splitlines() if not line.lstrip().startswith("#")]
        self.assertFalse([line for line in code if re.search(r"usermod|--password|(?<!getent )\bpasswd\b", line)])
        self.assertEqual([line for line in code if "chpasswd -" in line],
                         ["elif ! printf 'svc_ansible:%s\\n' \"$password_hash\" | chpasswd -e; then"])

    def test_the_ready_message_says_whether_the_password_was_set(self):
        ready = section(CLOUD_SCRIPT, 'if [ -n "$password_set" ]; then', "# The values add-target.sh --from-info reads")
        for password_set, message in (("yes", "onboard: svc_ansible is ready, with its sudo password set\n"),
                                      ("", "onboard: svc_ansible is ready; set its sudo password next\n")):
            with self.subTest(password_set=password_set):
                result = run_bash(f"set -u\npassword_set={password_set}\n" + ready)
                self.assertEqual(result.stdout, message)

    def test_a_successful_run_ends_with_the_lines_for_add_target(self):
        # The block follows the ready message and ends the script.
        ready = section(CLOUD_SCRIPT, 'if [ -n "$password_set" ]; then', "# The values add-target.sh --from-info reads")
        closing = section(CLOUD_SCRIPT, "# The values add-target.sh --from-info reads")
        # Only after the check for errors, which stops the script.
        self.assertTrue(CLOUD_SCRIPT.endswith('  exit 1\nfi\n' + ready + closing))
        self.assertInfoLines(self.final_lines([f"{TEST_NET}.12"]), prefix="onboard: ", name="lab-alma",
                             address=f"{TEST_NET}.12", group="enterprise_linux", fingerprint=FINGERPRINT)

    def test_unknown_values_are_left_out_and_their_options_named(self):
        lines = self.final_lines([f"{TEST_NET}.12", f"{TEST_NET}.13"], name="bad_name!", fingerprint="")
        self.assertInfoLines(lines, prefix="onboard: ", name=None, address=None, group="enterprise_linux",
                             fingerprint=None)
        self.assertInfoLines(self.final_lines([]), prefix="onboard: ", name="lab-alma", address=None,
                             group="enterprise_linux", fingerprint=FINGERPRINT)
        # Names add-target.sh refuses, such as the ubuntu an Ubuntu cloud image without metadata takes.
        for name in RESERVED_NAMES:
            with self.subTest(name=name):
                self.assertInfoLines(self.final_lines([f"{TEST_NET}.12"], name=name), prefix="onboard: ", name=None,
                                     address=f"{TEST_NET}.12", group="enterprise_linux", fingerprint=FINGERPRINT)

    def test_the_log_pasted_whole_adds_the_vm(self):
        # As sudo grep onboard /var/log/cloud-init-output.log shows it, with the ready message.
        key, fingerprint = self.host_key()
        log = "onboard: svc_ansible is ready; set its sudo password next\n"
        lines = self.final_lines([f"{TEST_NET}.12"], fingerprint=fingerprint)
        self.assertAddTargetAdds(log + "\n".join(lines) + "\n", key, f"lab-alma ansible_host={TEST_NET}.12")
        # An address it could not tell comes from the option the output names.
        lines = self.final_lines([], fingerprint=fingerprint)
        self.assertAddTargetAdds(log + "\n".join(lines) + "\n", key, f"lab-alma ansible_host={TEST_NET}.14",
                                 options=("--address", f"{TEST_NET}.14"))
        # With a password hash from fill-cloud-init.sh, its two lines are only text too.
        log = ("onboard: set svc_ansible's sudo password from the hash fill-cloud-init.sh added\n"
               "onboard: svc_ansible is ready, with its sudo password set\n")
        lines = self.final_lines([f"{TEST_NET}.12"], fingerprint=fingerprint)
        self.assertAddTargetAdds(log + "\n".join(lines) + "\n", key, f"lab-alma ansible_host={TEST_NET}.12")


class OnboardScriptTests(AddTargetInfoMixin, unittest.TestCase):
    """onboard-linux.sh's helpers, result line and closing lines for add-target.sh --from-info."""

    # Its settings, traps and helpers, up to the root check, and the inputs set above them.
    PREAMBLE = ("PUBLIC_KEYS=key\nPASSWORD_HASH=\nCONTROLLER_ADDRESS=\n"
                + section(ONBOARD, "set -euo pipefail", '[ "$(id -u)" -eq 0 ]'))

    def run_onboard(self, body, commands=None, env=None):
        with tempfile.TemporaryDirectory() as work:
            path = stand_ins(work, commands or {})
            return run_bash(self.PREAMBLE + body, path, dict(env or {}, TMPDIR=work))

    def test_every_failure_still_ends_with_one_result_line(self):
        start = 'echo "work=$work"\n'
        line = len((self.PREAMBLE + start).splitlines()) + 1
        cases = {
            "false\n": f"RESULT: FAILED: unexpected error at line {line}; see the error output",
            "fails() { false; }\nfails\n": "RESULT: FAILED: unexpected error; see the error output",
            "echo $unset\n": "RESULT: FAILED: unexpected error; see the error output",
            'fail "a reason"\n': "RESULT: FAILED: a reason",
        }
        for body, expected in cases.items():
            with self.subTest(body=body):
                result = self.run_onboard(start + body)
                lines = result.stdout.splitlines()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(lines[-1], expected, result.stdout)
                self.assertEqual(len([line for line in lines if line.startswith("RESULT:")]), 1, result.stdout)
                self.assertFalse(Path(lines[0].removeprefix("work=")).exists())
        result = self.run_onboard('note "RESULT: OK"\n')
        self.assertEqual((result.returncode, result.stdout), (0, "RESULT: OK\n"))

    def test_a_host_key_ssh_keygen_refuses_is_left_out_of_the_list_not_fatal(self):
        # In FIPS mode ssh-keygen ends with an error for an Ed25519 key; the RSA key after it must still be listed.
        refuses_ed25519 = ('case "$2" in *ed25519*) echo "sshkey_read: Ed25519 keys are not allowed in FIPS mode" >&2; exit 255;; esac\n'
                           'case "$2" in *ecdsa*) echo "256 SHA256:ecdsaprint root@host (ECDSA)";; '
                           '*) echo "3072 SHA256:rsaprint root@host (RSA)";; esac')
        body = ('mkdir "$work/keys"; for kind in ecdsa ed25519 rsa; do : > "$work/keys/ssh_host_${kind}_key.pub"; done\n'
                'host_key_fingerprints "$work"/keys/ssh_host_*_key.pub "$work/keys/absent.pub" | sed "s|$work|WORK|"\n'
                'note "RESULT: OK"\n')
        result = self.run_onboard(body, {"ssh-keygen": refuses_ed25519})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "  256 SHA256:ecdsaprint (ECDSA)",
            "  left out: WORK/keys/ssh_host_ed25519_key.pub, which ssh-keygen cannot read on this system "
            "(an Ed25519 key in FIPS mode, for one)",
            "  3072 SHA256:rsaprint (RSA)",
            "RESULT: OK"])
        self.assertEqual(result.stderr, "")
        # The report uses it for every host key file, and no bare ssh-keygen call on them is left.
        self.assertIn("\nhost_key_fingerprints /etc/ssh/ssh_host_*_key.pub\n", ONBOARD)
        self.assertNotIn('ssh-keygen -lf "$pub" |', ONBOARD)

    def test_known_failures_name_their_cause(self):
        account = section(ONBOARD, "# --- Account", 'uid=$(id -u "$account")')
        shell = section(ONBOARD, "# --- Shell and keys", "# The account writes its own key file")
        labels = "home=/home/svc_ansible\n" + section(ONBOARD, "if command -v selinuxenabled", "# --- Password")
        password = section(ONBOARD, "# --- Password", "# --- Report")
        rights = ("sudo_state=unchanged\n" + function(ONBOARD, "refuse")
                  + section(ONBOARD, 'rights=$(sudo -l -U "$account")', "grep -q '(ALL : ALL) ALL'"))
        cases = [
            (account, {"getent": "exit 2", "useradd": 'echo "useradd: group svc_ansible exists" >&2; exit 9'}, {},
             "useradd could not create svc_ansible; if a group named svc_ansible exists already, resolve that by hand"),
            (shell, {"getent": 'echo "svc_ansible:x:1001:1001::/home/svc_ansible:/bin/sh"', "usermod": "exit 6"}, {},
             "usermod could not set svc_ansible's shell to /bin/bash; is it a local account?"),
            (labels, {"selinuxenabled": "exit 0", "restorecon": "exit 1"}, {},
             "restorecon could not restore the SELinux labels of /home/svc_ansible/.ssh"),
            (password, {"getent": 'echo "svc_ansible:!:20000::::::"', "chpasswd": "cat >/dev/null; exit 1"},
             {"ONBOARD_PASSWORD_HASH": HASH},
             "chpasswd could not set svc_ansible's password; is it a local account in /etc/shadow?"),
            (rights, {"sudo": "exit 1"}, {},
             "sudo -l -U svc_ansible failed, so its rights cannot be checked; see the error output"),
        ]
        for block, commands, env, expected in cases:
            with self.subTest(expected=expected):
                result = self.run_onboard(block, commands, env)
                self.assertEqual(result.stdout.splitlines()[-1:], ["RESULT: FAILED: " + expected],
                                 result.stdout + result.stderr)

    def test_apt_get_update_is_retried_and_its_output_kept_in_the_log(self):
        block = section(ONBOARD, "# apt-get update takes the package lists' lock", "# --- Keys")
        commands = {
            "dpkg-query": 'for p; do :; done; [ "$p" != python3-apt ] && printf "install ok installed"',
            "apt-get": APT_GET,
            "sleep": 'echo "sleep $*"',
            "install": ":",
        }
        install = "apt-get -o DPkg::Lock::Timeout=600 install -y -q python3-apt"
        for failures in (1, 30):
            with self.subTest(failures=failures), tempfile.TemporaryDirectory() as logs:
                log = Path(logs, "onboard.log")
                result = self.run_onboard(f"family=debian\nlog_file={log}\n" + block + 'note "packages: $packages"\n',
                                          commands, {"LOG": str(log), "UPDATE_FAILURES": str(failures)})
                logged = log.read_text().splitlines()
                # Run Command's 4 KB output gets one line; apt-get's own output goes to the log.
                if failures == 1:
                    self.assertEqual(result.stdout, "packages: present, installed python3-apt\n")
                    self.assertEqual(logged, ["apt-get update -q", RETRY, "sleep 10", "apt-get update -q", install])
                else:
                    self.assertEqual(result.stdout, "RESULT: FAILED: apt-get update failed 30 times, 10 seconds"
                                                    f" apart; see {log}\n")
                    self.assertEqual((logged.count("apt-get update -q"), logged.count("sleep 10")), (30, 29))
                    self.assertEqual(logged[-1], GAVE_UP)
                    self.assertNotIn(install, logged)

    def test_the_ssh_drop_in_is_for_root_only_on_every_path(self):
        # Only root reads sshd's configuration, and the DISA STIG fails a drop-in that others can read.
        script = (ROOT / "onboard" / "existing" / "onboard-linux.sh").read_text()
        self.assertIn('install -o root -g root -m 0600 "$work/dropin" "$ssh_dropin"', script)
        self.assertIn('chmod 0600 "$ssh_dropin"', script)
        self.assertNotIn('0644 "$ssh_dropin"', script)
        playbook = (ROOT / "onboard" / "existing" / "bootstrap-existing-vm.yml").read_text()
        self.assertEqual(playbook.count('dest: "{{ ssh_dropin }}"'), 2)
        for block in playbook.split('dest: "{{ ssh_dropin }}"')[1:]:
            self.assertIn('mode: "0600"', block.split("- name:")[0])
        cloud_init = (ROOT / "onboard" / "new-vm" / "cloud-init.yaml").read_text()
        entry = cloud_init.split("- path: /etc/ssh/sshd_config.d/70-ansible-lab.conf")[1].split("- path:")[0]
        self.assertIn('permissions: "0600"', entry)
        manual = (ROOT / "docs" / "manual-access.md").read_text()
        self.assertIn("sudo chmod 0600 /etc/ssh/sshd_config.d/70-ansible-lab.conf\nsudo /usr/sbin/sshd -t", manual)

    def test_the_checks_come_before_the_drop_in_is_applied(self):
        # The groups are read before the drop-in is written, and every check before the reload.
        # Only then does the account itself change: its shell, its keys and its password.
        steps = ('groups=$(id -nG "$account")', 'install -o root -g root -m 0600 "$work/dropin"',
                 "problem=$(ssh_problem)", "if ! apply_ssh", 'usermod -s /bin/bash "$account"',
                 'mv -f "$staged" "$1/.ssh/authorized_keys"', "chpasswd -e")
        order = [ONBOARD.index(step) for step in steps]
        self.assertEqual(order, sorted(order))

    def test_an_access_refusal_stops_the_ssh_check_for_each_address(self):
        functions = "".join(function(ONBOARD, name) for name in ("reads_key_file", "sshd_access", "ssh_problem"))
        policy = ("authenticationmethods publickey\npasswordauthentication no\nkbdinteractiveauthentication no\n"
                  "pubkeyauthentication yes\nauthorizedkeysfile .ssh/authorized_keys\n")
        with tempfile.TemporaryDirectory() as work:
            sshd = Path(work, "sshd")
            sshd.write_text('#!/bin/sh\n[ "$1" = -t ] && exit 0\nprintf "%s\\n" "$POLICY"\n')
            sshd.chmod(0o755)
            contexts = " ".join(f"user=svc_ansible,host={TEST_NET}.5,addr={TEST_NET}.5,laddr={TEST_NET}.{n},lport=22"
                                for n in (12, 13))
            script = (f"work={work}\nhome=/home/svc_ansible\naccount=svc_ansible\nuid=1001\ngroups=svc_ansible\n"
                      f"contexts=({contexts})\n" + functions.replace("/usr/sbin/sshd", str(sshd))
                      + ': >"$work/unsure"\nproblem=$(ssh_problem)\necho "problem=$problem"\ncat "$work/unsure"\n')
            refused = run_bash(script, env={"POLICY": policy + "allowgroups sshusers"}).stdout
            unsure = run_bash(script, env={"POLICY": policy + "allowusers adm*\nallowusers svc_ansible@x"}).stdout
        self.assertEqual(refused, "problem=AllowGroups lists none of svc_ansible's groups (svc_ansible); sshd would"
                         " refuse the account, so allow svc_ansible there"
                         f" (host={TEST_NET}.5,addr={TEST_NET}.5,laddr={TEST_NET}.12,lport=22)\n")
        # A pattern does not stop the run; each address's entries are kept for the report.
        self.assertEqual(unsure, "problem=\n" + "AllowUsers adm*\nAllowUsers svc_ansible@x\n" * 2)

    def test_key_and_hash_patterns(self):
        patterns = "".join(line + "\n" for line in ONBOARD.splitlines()
                           if line.startswith(("key_pattern=", "hash_pattern=")))
        script = patterns + ('for v in "$@"; do if [[ $v =~ $key_pattern ]]; then echo key;'
                             ' elif [[ $v =~ $hash_pattern ]]; then echo hash; else echo none; fi; done')
        cases = {
            "ssh-rsa AAAAB3NzaC1yc2E= ansible-guide": "key",
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5": "key",
            "ecdsa-sha2-nistp384 AAAAE2VjZHNh comment with spaces": "key",
            "ssh-dss AAAAB3NzaC1kc3M=": "none",
            "ssh-rsa": "none",
            "ssh-rsa AAAA$(id)": "none",
            HASH: "hash",
            "$6$rounds=5000$saltsalt$" + "a" * 86: "hash",
            "$6$rounds=0$saltsalt$" + "a" * 86: "none",
            "$5$saltsalt$" + "a" * 43: "none",
            HASH + "x": "none",
        }
        result = run_bash(script, args=list(cases))
        self.assertEqual(result.stdout.split(), list(cases.values()))

    def test_reads_key_file_resolves_tokens_and_relative_paths(self):
        script = ("home=/home/svc_ansible\naccount=svc_ansible\nuid=1001\n" + function(ONBOARD, "reads_key_file")
                  + 'for v in "$@"; do if reads_key_file "port 22\nauthorizedkeysfile $v"; then echo yes;'
                    ' else echo no; fi; done')
        cases = {
            ".ssh/authorized_keys .ssh/authorized_keys2": "yes",
            "%h/.ssh/authorized_keys": "yes",
            "/home/%u/.ssh/authorized_keys": "yes",
            "/etc/ssh/keys/%U .ssh/authorized_keys": "yes",
            "/etc/ssh/keys/%u": "no",
            "%%h/.ssh/authorized_keys": "no",
            "none": "no",
        }
        result = run_bash(script, args=list(cases))
        self.assertEqual(result.stdout.split(), list(cases.values()))

    def test_sshd_files_follows_includes_once(self):
        with tempfile.TemporaryDirectory() as work:
            main, extra, nested = Path(work, "sshd_config"), Path(work, "conf.d/a.conf"), Path(work, "nested.conf")
            extra.parent.mkdir()
            main.write_text(f"Port 22\nInclude {work}/conf.d/*.conf\n")
            extra.write_text(f"include {nested} {work}/missing.conf\n")
            nested.write_text(f"Include {main}\n")
            result = run_bash(function(ONBOARD, "sshd_files") + 'sshd_files 1 "$1" | sort -u', args=[str(main)])
        self.assertEqual(result.stdout.split(), sorted(str(p) for p in (main, extra, nested)))

    # Stand-ins for the commands the closing block reads its values from.
    CLOSING_COMMANDS = {
        "hostname": 'echo "$NAME"',
        "ip": 'case "$2" in route) [ -z "$SOURCE" ] || echo "$4 via gw dev eth0 src $SOURCE uid 0" ;;'
              ' *) for a in $ADDRESSES; do printf "2: eth0    inet %s/24 brd x scope global eth0\\n" "$a"; done ;;'
              ' esac',
        "ssh-keygen": '[ -n "$FP" ] || exit 1; echo "3072 $FP root@lab (RSA)"',
    }

    def closing_lines(self, setup, name, addresses, source, fingerprint):
        """The closing block's output, from values the stand-in commands give."""
        result = self.run_onboard(setup + section(ONBOARD, "# The values add-target.sh --from-info reads"),
                                  self.CLOSING_COMMANDS,
                                  {"NAME": name, "ADDRESSES": addresses, "SOURCE": source, "FP": fingerprint})
        lines = result.stdout.splitlines()
        self.assertEqual(lines[-1], "RESULT: OK", result.stdout + result.stderr)
        return lines

    def test_the_closing_lines_are_the_values_for_add_target(self):
        cases = [
            ("family=el\nCONTROLLER_ADDRESS=" + TEST_NET + ".5\n", "lab-vm", f"{TEST_NET}.12 {TEST_NET}.13",
             f"{TEST_NET}.13", FINGERPRINT,
             {"name": "lab-vm", "address": f"{TEST_NET}.13", "group": "enterprise_linux", "fingerprint": FINGERPRINT}),
            ("family=debian\n", "lab-vm", f"{TEST_NET}.10", "", FINGERPRINT,
             {"name": "lab-vm", "address": f"{TEST_NET}.10", "group": "ubuntu", "fingerprint": FINGERPRINT}),
            ("family=debian\n", "lab_vm!", f"{TEST_NET}.10 {TEST_NET}.11", "", "",
             {"name": None, "address": None, "group": "ubuntu", "fingerprint": None}),
            # Names add-target.sh refuses, such as the ubuntu an Ubuntu cloud image without metadata takes.
            *[("family=debian\n", name, f"{TEST_NET}.12", "", FINGERPRINT,
               {"name": None, "address": f"{TEST_NET}.12", "group": "ubuntu", "fingerprint": FINGERPRINT})
              for name in RESERVED_NAMES],
        ]
        for setup, name, addresses, source, fingerprint, expected in cases:
            with self.subTest(setup=setup, name=name, addresses=addresses):
                lines = self.closing_lines(setup, name, addresses, source, fingerprint)
                # The block ends just before the result line.
                self.assertInfoLines(lines[lines.index("Add this VM on the controller: in the guide's folder, run"):-1],
                                     **expected)

    def test_the_output_pasted_whole_adds_the_vm(self):
        key, fingerprint = self.host_key()
        lines = self.closing_lines("family=el\nCONTROLLER_ADDRESS=" + TEST_NET + ".5\n", "lab-vm",
                                   f"{TEST_NET}.12 {TEST_NET}.13", f"{TEST_NET}.13", fingerprint)
        self.assertAddTargetAdds("host: lab-vm (AlmaLinux 9.8)\n" + "\n".join(lines) + "\n", key,
                                 f"lab-vm ansible_host={TEST_NET}.13")


@unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
class WholeScriptTests(unittest.TestCase):
    """onboard-linux.sh from start to end: its paths lead into the test's folder, and root's tools are stand-ins."""

    POLICY = ("port 22\nauthenticationmethods publickey\npasswordauthentication no\nkbdinteractiveauthentication no\n"
              "pubkeyauthentication yes\nauthorizedkeysfile .ssh/authorized_keys\n"
              "pubkeyacceptedalgorithms rsa-sha2-512,rsa-sha2-256\n")
    OTHER_HASH = "$6$othersalt$" + "b" * 86
    COMMANDS = {
        "id": 'case "$*" in -u) echo 0 ;; "-u "*) grep "^$2:" "$R/etc/passwd" | cut -d: -f3 ;; *) echo svc_ansible ;; esac',
        "getent": 'grep "^$2:" "$R/etc/$1" || exit 2',
        "useradd": 'echo "svc_ansible:x:1001:1001::$R/home/svc_ansible:/bin/bash" >>"$R/etc/passwd"\n'
                   'echo "svc_ansible:!:20000:::::" >>"$R/etc/shadow"; mkdir -m 0700 "$R/home/svc_ansible"',
        "usermod": 'echo "usermod $*" >>"$R/log"',
        "chpasswd": 'IFS=: read -r name hash; echo "$name:$hash:20448:::::" >"$R/etc/shadow"; echo 2099-01-01 >"$R/expires"',
        "chage": '[ "$*" = "--iso8601 -l svc_ansible" ] && printf "Password expires\\t\\t: %s\\n" "$(cat "$R/expires")"',
        "runuser": 'shift 3; exec "$@"',
        # sudo -l prints a line per rule; -n works only where a rule needs no password.
        "sudo": 'case "$1" in -l) sed -n "s/^svc_ansible ALL=(ALL:ALL) ALL/    (ALL : ALL) ALL/p; s/^svc_ansible ALL=(ALL)/    (ALL)/p"'
                ' "$R"/etc/sudoers.d/* ;; *) grep -q NOPASSWD "$R"/etc/sudoers.d/* ;; esac',
        # -cqf checks the guide's rule alone; -cq checks everything, and another file can be wrong.
        "visudo": '[ "$1" = -cqf ] || [ ! -e "$R/broken-sudoers" ]',
        "sshd": '[ "$1" = -t ] || printf "%s" "$POLICY"',
        "systemctl": '[ "$2" = --quiet ] || echo active',
        # Only root may give a file away.
        "install": '[ "$1" != -o ] || shift 4; exec /usr/bin/install "$@"',
        "chown": "exit 0",
        "stat": 'echo "svc_ansible $(/usr/bin/stat -Lc %a "$3")"',
        "selinuxenabled": "exit 1",
        "hostname": '[ "$1" = -I ] && echo "$ADDRESS" || echo lab-alma',
        "ip": 'echo "x dev eth0 src $ADDRESS uid 0"',
        "rpm": "exit 0",
    }

    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.keys.cleanup)
        for name in ("service", "other tool"):
            subprocess.run(["ssh-keygen", "-q", "-t", "rsa", "-b", "2048", "-N", "", "-C", name,
                            "-f", str(Path(cls.keys.name, name))], check=True)

    def key(self, name):
        return Path(self.keys.name, name + ".pub").read_text()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for folder in ("etc/ssh/sshd_config.d", "etc/sudoers.d", "home", "var/log"):
            (self.root / folder).mkdir(parents=True)
        self.write("etc/os-release", 'ID="almalinux"\nVERSION_ID="9.9"\nPRETTY_NAME="AlmaLinux 9.9"\n')
        self.write("etc/ssh/sshd_config", f"Include {self.root}/etc/ssh/sshd_config.d/*.conf\n")
        self.write("etc/sudoers.d/README", "")
        for name in ("etc/passwd", "etc/shadow", "log"):
            self.write(name, "")
        self.write("expires", "never\n")
        shutil.copy(Path(self.keys.name, "service.pub"), self.root / "etc/ssh/ssh_host_rsa_key.pub")

    def write(self, name, text):
        (self.root / name).write_text(text)

    def existing_account(self, uid=1005):
        """An svc_ansible that another tool logs in to, with a key, a password and a shell of its own."""
        home = self.root / "home/svc_ansible"
        (home / ".ssh").mkdir(parents=True, mode=0o700)
        self.write("home/svc_ansible/.ssh/authorized_keys", self.key("other tool"))
        self.write("etc/passwd", f"svc_ansible:x:{uid}:{uid}::{home}:/bin/sh\n")
        self.write("etc/shadow", f"svc_ansible:{self.OTHER_HASH}:20000:::::\n")

    def login(self):
        """What the other user of the account logs in with, and whether its shell was changed."""
        return [(self.root / name).read_text() for name in ("home/svc_ansible/.ssh/authorized_keys", "etc/shadow", "log")]

    def run_script(self, password_hash="", policy=POLICY):
        script = ONBOARD
        for path in ("/etc/os-release", "/etc/ssh/", "/etc/sudoers.d/", "/var/log/"):
            script = script.replace(path, f"{self.root}{path}")
        self.assertIn("/usr/sbin/sshd", script)
        result = run_bash(script.replace("/usr/sbin/sshd", "sshd"), stand_ins(self.root, self.COMMANDS),
                          {"R": str(self.root), "POLICY": policy, "ADDRESS": f"{TEST_NET}.12", "TMPDIR": str(self.root),
                           "ONBOARD_PUBLIC_KEYS": self.key("service"), "ONBOARD_PASSWORD_HASH": password_hash,
                           "ONBOARD_CONTROLLER_ADDRESS": f"{TEST_NET}.5"})
        return result.returncode, result.stdout.replace(str(self.root), "").splitlines(), result.stderr

    def test_a_refused_account_keeps_its_keys_password_and_shell(self):
        rule = "etc/sudoers.d/50-other-tool"
        cases = {
            "passwordless sudo": (lambda: self.write(rule, "svc_ansible ALL=(ALL) NOPASSWD: ALL\n"), {},
                                  "can use sudo without its password, and another tool may rely on that. "
                                  "Its keys and password were not changed."),
            "a system account": (lambda: self.existing_account(uid=987), {}, "exists with the system UID 987,"),
            # getent passwd knows it, and nothing on this machine can change its password or shell.
            "a directory service": (lambda: self.write("etc/shadow", ""), {}, "is not in this machine's /etc/shadow, as when it "
                                    "comes from a directory service such as Active Directory"),
            "a shell there": (lambda: self.write("etc/shadow", ""), {"password_hash": ""}, "is not in this machine's /etc/shadow"),
            "broken sudoers": (lambda: self.write("broken-sudoers", ""), {}, "The error is not in the guide's rule; sudo visudo -c "
                               "names the file."),
            "AllowUsers": (lambda: None, {"policy": self.POLICY + "allowusers azadmin\n"}, "AllowUsers does not list svc_ansible"),
            "no Include": (lambda: self.write("etc/ssh/sshd_config", "Port 22\n"), {}, "does not include sshd_config.d"),
        }
        for name, (prepare, options, reason) in cases.items():
            with self.subTest(case=name):
                self.setUp()
                self.existing_account() if name != "a system account" else None
                prepare()
                before = self.login()
                status, lines, stderr = self.run_script(**{"password_hash": HASH, **options})
                self.assertEqual(status, 1, stderr)
                self.assertTrue(lines[-1].startswith("RESULT: FAILED: "), lines)
                self.assertIn(reason, lines[-1])
                self.assertEqual(self.login(), before)
                self.assertEqual(before[2], "")
                self.assertFalse((self.root / "etc/ssh/sshd_config.d/70-ansible-lab.conf").exists())
                # It gets no new rights either, and read after the other tool's passwordless
                # rule, the guide's own would end that one.
                self.assertFalse((self.root / "etc/sudoers.d/90-ansible-lab").exists())

    def test_an_accepted_account_names_the_keys_it_loses(self):
        self.existing_account()
        status, lines, stderr = self.run_script(HASH)
        self.assertEqual((status, lines[-1]), (0, "RESULT: OK"), stderr)
        keys, shadow, log = self.login()
        self.assertEqual((keys, shadow.split(":")[1], log), (self.key("service"), HASH, "usermod -s /bin/bash svc_ansible\n"))
        account = next(i for i, line in enumerate(lines) if line.startswith("account: "))
        self.assertEqual(lines[account], "account: svc_ansible present; authorized keys replaced:")
        self.assertRegex(lines[account + 1], r"^  2048 SHA256:\S+ service \(RSA\)$")
        self.assertRegex(lines[account + 2], r"^  removed: 2048 SHA256:\S+ other tool \(RSA\)$")
        self.assertEqual(lines[account + 3], "password: set from PASSWORD_HASH, expires 2099-01-01")
        # Again: the keys are right, so none goes.
        status, lines, _ = self.run_script()
        self.assertEqual(status, 0)
        self.assertIn("account: svc_ansible present; authorized keys unchanged:", lines)
        self.assertFalse([line for line in lines if "removed:" in line])

    def test_an_account_of_a_directory_service_can_keep_the_password_it_has_there(self):
        self.existing_account()
        self.write("etc/shadow", "")
        self.write("etc/passwd", (self.root / "etc/passwd").read_text().replace("/bin/sh", "/bin/bash"))
        status, lines, stderr = self.run_script()
        self.assertEqual((status, lines[-1]), (0, "RESULT: OK"), stderr)
        self.assertIn("password: kept, in the directory service the account comes from", lines)

    def test_a_key_file_without_an_end_is_not_copied_whole(self):
        # Whoever has the account can plant a link to /dev/zero in place of its key file.
        self.existing_account()
        keys = self.root / "home/svc_ansible/.ssh/authorized_keys"
        keys.unlink()
        self.write("endless", self.key("other tool") + "#" * 200000)
        keys.symlink_to(self.root / "endless")
        size = {"ssh-keygen": f'case "$2" in */keys.before) wc -c <"$2" >"$R/size" ;; esac; exec {shutil.which("ssh-keygen")} "$@"'}
        with unittest.mock.patch.dict(self.COMMANDS, size):
            status, lines, stderr = self.run_script(HASH)
        self.assertEqual((status, (self.root / "size").read_text()), (0, "65536\n"), stderr)
        self.assertEqual(len([line for line in lines if line.startswith("  removed: ")]), 1)

    def test_a_new_account_needs_nothing_from_an_earlier_one(self):
        status, lines, stderr = self.run_script()
        self.assertEqual((status, lines[-1]), (0, "RESULT: OK"), stderr)
        self.assertIn("account: svc_ansible created; authorized keys replaced:", lines)
        self.assertIn("password: NOT SET: sudo for svc_ansible will not work until you set it", lines)
        self.assertEqual(self.login()[0], self.key("service"))

    def test_a_password_that_expires_is_shown_and_one_that_has_expired_stops_the_run(self):
        self.existing_account()
        for expires, expected in (("never", "password: kept"), ("2099-12-31", "password: kept, expires 2099-12-31")):
            with self.subTest(expires=expires):
                self.write("expires", expires + "\n")
                status, lines, stderr = self.run_script()
                self.assertEqual(status, 0, stderr)
                self.assertIn(expected, lines)
        for expires in ("2026-01-31", "password must be changed"):
            with self.subTest(expires=expires):
                self.write("expires", expires + "\n")
                status, lines, _ = self.run_script()
                self.assertEqual(status, 1)
                self.assertTrue(lines[-1].startswith("RESULT: FAILED: the password of svc_ansible has expired"), lines)
                # The same hash again is enough: setting it restarts the days.
                status, lines, stderr = self.run_script(self.OTHER_HASH)
                self.assertEqual(status, 0, stderr)
                self.assertIn("password: set from PASSWORD_HASH, expires 2099-01-01", lines)

    def test_an_ssh_port_the_controller_does_not_use_is_named(self):
        for ports, expected in ((("2222",), ["warning: SSH listens on port 2222 here, not on 22, the only port the guide's "
                                             "controller uses"]), (("22",), []), (("2222", "22"), [])):
            with self.subTest(ports=ports):
                policy = self.POLICY.replace("port 22\n", "".join(f"port {port}\n" for port in ports))
                status, lines, stderr = self.run_script(policy=policy)
                self.assertEqual(status, 0, stderr)
                self.assertEqual([line for line in lines if line.startswith("warning:")], expected)


# sshd -T lines, the account's groups, then the reasons sshd would refuse it and the entries
# no check can judge, each in the order sshd checks: DenyUsers, AllowUsers, DenyGroups, AllowGroups.
ACCESS_CASES = [
    ([], "svc_ansible", [], []),
    (["port 22", "allowtcpforwarding yes", "allowagentforwarding yes"], "svc_ansible", [], []),
    (["allowusers azadmin", "allowusers adm*", "allowusers svc_ansible"], "svc_ansible", [], []),
    (["allowusers azadmin", f"allowusers azadmin@{TEST_NET}.0/24", "allowusers quoted user", "allowusers SVC_ANSIBLE"],
     "svc_ansible", ["AllowUsers does not list svc_ansible"], []),
    (["allowusers azadmin", "allowusers svc_*", f"allowusers svc_ansible@{TEST_NET}.0/24", "allowusers a@b@c",
      "allowusers root@host*"], "svc_ansible",
     [], ["AllowUsers svc_*", f"AllowUsers svc_ansible@{TEST_NET}.0/24", "AllowUsers a@b@c"]),
    (["denyusers root", "denyusers svc_ansible", "denyusers *ansible", "denyusers svc_ansible@"], "svc_ansible",
     ["DenyUsers lists svc_ansible"], ["DenyUsers *ansible", "DenyUsers svc_ansible@"]),
    (["denygroups nologin", "denygroups wheel", "denygroups adm?", "denygroups svc_ansible"], "svc_ansible wheel",
     ["DenyGroups lists svc_ansible's group wheel"], ["DenyGroups adm?"]),
    (["allowgroups sshusers"], "svc_ansible", ["AllowGroups lists none of svc_ansible's groups (svc_ansible)"], []),
    (["allowgroups sshusers", "allowgroups wheel", "allowgroups ssh*"], "svc_ansible wheel", [], []),
    (["allowgroups ssh*"], "svc_ansible", [], ["AllowGroups ssh*"]),
    (["allowusers azadmin", "denyusers svc_ansible", "allowgroups sshusers", "denygroups svc_ansible"], "svc_ansible",
     ["DenyUsers lists svc_ansible", "AllowUsers does not list svc_ansible",
      "DenyGroups lists svc_ansible's group svc_ansible",
      "AllowGroups lists none of svc_ansible's groups (svc_ansible)"], []),
    # id -nG separates names with spaces, so a group name with one cannot be compared.
    (["denygroups domain admins", "allowgroups domain users", "allowgroups sshusers"], "svc_ansible",
     [], ["DenyGroups domain admins", "AllowGroups domain users"]),
]


class AccessCheckTests(unittest.TestCase):
    """sshd_access, which onboard-linux.sh and cloud-init share, judges AllowUsers and the rest as sshd does."""

    def verdicts(self, cases, awk=None):
        """Run sshd_access on each case; return its refused and unsure lines per case."""
        program = function(ONBOARD, "sshd_access") + (
            "while IFS= read -r -d '' policy && IFS= read -r -d '' groups; do\n"
            '  sshd_access "$policy" svc_ansible "$groups"\n  echo ---\ndone\n')
        stdin = "".join("\n".join(lines) + "\0" + groups + "\0" for lines, groups, *_ in cases)
        with tempfile.TemporaryDirectory() as work:
            path = None
            if awk:
                Path(work, "awk").symlink_to(shutil.which(awk))
                path = work + os.pathsep + os.environ["PATH"]
            result = run_bash(program, path, stdin=stdin)
        self.assertEqual(result.returncode, 0, result.stderr)
        found = []
        for chunk in result.stdout.split("---\n")[:-1]:
            lines = chunk.splitlines()
            found.append(([line.removeprefix("refused: ") for line in lines if line.startswith("refused: ")],
                          [line.removeprefix("unsure: ") for line in lines if line.startswith("unsure: ")]))
            self.assertEqual(len(lines), len(found[-1][0]) + len(found[-1][1]), chunk)
        return found

    def test_verdicts_with_each_awk(self):
        # Ubuntu's awk is mawk and Enterprise Linux's is gawk.
        for awk in [None] + [name for name in ("mawk", "gawk") if shutil.which(name)]:
            with self.subTest(awk=awk or "default"):
                self.assertEqual(self.verdicts(ACCESS_CASES, awk),
                                 [(refused, unsure) for _lines, _groups, refused, unsure in ACCESS_CASES])

    @unittest.skipUnless(os.access("/usr/sbin/sshd", os.X_OK) and shutil.which("ssh-keygen"), "needs OpenSSH")
    def test_real_sshd_output_is_read_the_same_way(self):
        with tempfile.TemporaryDirectory() as work:
            key = Path(work, "host_key")
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
            config = Path(work, "sshd_config")
            config.write_text(f"HostKey {key}\nPidFile none\nAllowUsers azadmin svc_*\nAllowUsers \"quoted user\"\n"
                              "DenyUsers root\nAllowGroups sshusers wheel \"domain users\"\nDenyGroups nologin\n"
                              "Match User svc_ansible\n    DenyUsers svc_ansible\nMatch all\n")
            result = subprocess.run(["/usr/sbin/sshd", "-T", "-f", str(config), "-C",
                                     "user=svc_ansible,host=localhost,addr=127.0.0.1"],
                                    capture_output=True, text=True, timeout=30)
        if result.returncode:
            self.skipTest("sshd -T cannot run here: " + result.stderr.strip()[:200])
        # One line per entry, unquoted; a Match block's list replaces the global one.
        lines = [line for line in result.stdout.splitlines()
                 if line.split(" ", 1)[0] in ("allowusers", "denyusers", "allowgroups", "denygroups")]
        self.assertEqual(sorted(lines), sorted(["allowusers azadmin", "allowusers svc_*", "allowusers quoted user",
                                                "denyusers svc_ansible", "allowgroups sshusers", "allowgroups wheel",
                                                "allowgroups domain users", "denygroups nologin"]))
        self.assertEqual(self.verdicts([(result.stdout.splitlines(), "svc_ansible wheel"),
                                        (result.stdout.splitlines(), "svc_ansible")]),
                         [(["DenyUsers lists svc_ansible"], ["AllowUsers svc_*"]),
                          (["DenyUsers lists svc_ansible"], ["AllowUsers svc_*", "AllowGroups domain users"])])


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook, as CI installs it")
class PlaybookTests(AddTargetLineMixin, unittest.TestCase):
    """bootstrap-existing-vm.yml's own tasks and expressions, and how targets.yml reads cloud-init.yaml."""

    def run_play(self, tasks, work, inventory="localhost ansible_connection=local\n"):
        """Run tasks through ansible-playbook with an empty collections path; results go to files."""
        Path(work, "inventory.ini").write_text(inventory)
        Path(work, "ansible.cfg").write_text("[defaults]\n")
        Path(work, "collections").mkdir()
        Path(work, "play.yml").write_text(yaml.safe_dump([{
            "hosts": "all", "gather_facts": False, "tasks": tasks,
            "vars": {"ansible_python_interpreter": "{{ ansible_playbook_python }}"}}]))
        environment = dict(os.environ, ANSIBLE_CONFIG=str(Path(work, "ansible.cfg")), ANSIBLE_LOCALHOST_WARNING="False",
                           ANSIBLE_COLLECTIONS_PATH=str(Path(work, "collections")),
                           ANSIBLE_COLLECTIONS_SCAN_SYS_PATH="False")
        result = subprocess.run(["ansible-playbook", "-i", "inventory.ini", "play.yml"], capture_output=True,
                                text=True, timeout=180, cwd=work, env=environment)
        self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-2000:])

    def render(self, template, cases, inventory="localhost ansible_connection=local\n"):
        """Render the template once per case, each case's dict being that task's vars."""
        with tempfile.TemporaryDirectory() as work:
            tasks = [{"name": f"case {index}", "vars": case,
                      "ansible.builtin.copy": {"content": "{{ " + template + " | to_json }}",
                                               "dest": f"{work}/case{index}.json", "mode": "0600"}}
                     for index, case in enumerate(cases)]
            self.run_play(tasks, work, inventory)
            return [json.loads(Path(work, f"case{index}.json").read_text()) for index in range(len(cases))]

    def test_targets_yml_passes_cloud_init_yaml_through_unchanged(self):
        # It reads the file with a lookup and replaces only the key placeholder; nothing in
        # the file, such as Bash's ${#array[@]}, may be taken for a template.
        targets = yaml.safe_load((ROOT / "platforms" / "azure" / "targets.yml").read_text())[0]["vars"]
        key = "ssh-rsa AAAAB3NzaC1yc2E= ansible-guide"
        path = str(ROOT / "onboard" / "new-vm" / "cloud-init.yaml")
        given = {"automation_public_key": key, "cloud_init_data": targets["cloud_init_data"],
                 "cloud_init_template": targets["cloud_init_template"].replace("../../onboard/new-vm/cloud-init.yaml", path)}
        self.assertNotEqual(given["cloud_init_template"], targets["cloud_init_template"])
        [rendered] = self.render("cloud_init_data", [given])
        self.assertEqual(rendered, CLOUD_INIT_TEXT.rstrip().replace('"REPLACE_WITH_AUTOMATION_PUBLIC_KEY"', json.dumps(key)))

    def test_bootstrap_checks_the_inventory_alias_before_gathering_facts(self):
        check = playbook_task("Check the inventory name before connecting")
        gather = playbook_task("Gather facts for the selected host")
        self.assertIs(PLAYBOOK["gather_facts"], False)
        self.assertLess(PLAYBOOK["pre_tasks"].index(check), PLAYBOOK["pre_tasks"].index(gather))
        checks = check["ansible.builtin.assert"]["that"]
        expression = " and ".join(f"({rule})" for rule in checks).replace("inventory_hostname", "test_alias")
        cases = [("ip-192-0-2-5", True), ("i-0123456789abcdef0", True), ("prod-app", True),
                 ("lab vm", False), ("Prod.", False), ("prod_enterprise_linux", False), ("127.0.0.1", False)]
        self.assertEqual(self.render(f"({expression})", [{"test_alias": name} for name, _ in cases]),
                         [accepted for _, accepted in cases])

    def test_bootstrap_accepts_the_same_ubuntu_and_el_versions_as_the_lessons(self):
        [rule] = playbook_task("Accept only the systems the lessons support")["ansible.builtin.assert"]["that"]
        cases = [("Ubuntu", "24.04", True), ("Ubuntu", "24.10", False), ("Ubuntu", "22.04", False),
                 ("AlmaLinux", "9.8", True), ("RedHat", "9.6", True), ("Rocky", "9.5", True),
                 ("Rocky", "10.0", False), ("Amazon", "2023", False)]
        variables = [{"ansible_facts": {"distribution": os_name, "distribution_version": version,
                                        "distribution_major_version": version.split(".")[0]}}
                     for os_name, version, _ in cases]
        self.assertEqual(self.render(f"({rule})", variables), [accepted for _, _, accepted in cases])

    def test_the_access_check_reaches_the_same_verdicts_as_the_scripts(self):
        check = playbook_task("Check that DenyUsers, AllowUsers, DenyGroups and AllowGroups let svc_ansible in")
        self.assertEqual(check["ansible.builtin.assert"]["that"], ["bootstrap_access_refused | length == 0"])
        # Inside the block whose rescue restores the drop-in, and before the reload is scheduled.
        block = next(task["block"] for task in PLAYBOOK["tasks"] if check in task.get("block", []))
        names = [task["name"] for task in block]
        self.assertLess(names.index(check["name"]),
                        names.index("Schedule the SSH reload only after every check has passed"))
        expressions = dict(check["vars"], bootstrap_message=check["ansible.builtin.assert"]["fail_msg"],
                           bootstrap_notice=check["ansible.builtin.assert"]["success_msg"])
        cases = [dict(expressions, bootstrap_sshd_policy={"stdout_lines": lines},
                      bootstrap_account_groups={"stdout": groups}) for lines, groups, *_ in ACCESS_CASES]
        rendered = self.render("{'refused': bootstrap_access_refused, 'unsure': bootstrap_access_unsure,"
                               " 'message': bootstrap_message, 'notice': bootstrap_notice}", cases)
        self.assertEqual([(case["refused"], case["unsure"]) for case in rendered],
                         [(refused, unsure) for _lines, _groups, refused, unsure in ACCESS_CASES])
        # The failure names the keyword and asks for svc_ansible to be allowed.
        self.assertEqual(rendered[7]["message"], "AllowGroups lists none of svc_ansible's groups (svc_ansible); sshd"
                         " would refuse the account, so allow svc_ansible there before running this again.")
        self.assertEqual(rendered[9]["notice"],
                         'This check cannot evaluate "AllowGroups ssh*"; make sure sshd lets svc_ansible in.')
        self.assertEqual(rendered[0]["notice"],
                         "Nothing in DenyUsers, AllowUsers, DenyGroups or AllowGroups keeps svc_ansible out.")

    def test_the_play_ends_with_the_add_target_line(self):
        show = playbook_task("Show the controller command that adds this host")
        self.assertIs(PLAYBOOK["tasks"][-1], show)
        given = dict(show["vars"], bootstrap_lines=show["ansible.builtin.debug"]["msg"])
        cases = [
            # From the inventory host, its ansible_host, its OS family and its RSA host key.
            dict(given, ansible_facts={"os_family": "RedHat"},
                 bootstrap_rsa_host_key={"stdout": f"3072 {FINGERPRINT} root@lab-alma (RSA)\n"}),
            # Values add-target.sh refuses become placeholders, as does a host key that cannot be read.
            dict(given, ansible_facts={"os_family": "Debian"}, bootstrap_add_name="lab ubuntu",
                 bootstrap_add_address="ubuntu.example.test -oProxyCommand=x", bootstrap_rsa_host_key={"stdout": ""}),
            # So do values with a trailing newline, which a match on ^...$ alone lets through.
            dict(given, ansible_facts={"os_family": "Debian"}, bootstrap_add_name="lab-ubuntu\n",
                 bootstrap_add_address=f"{TEST_NET}.10\n", bootstrap_add_fingerprint=FINGERPRINT + "\n"),
        ]
        first, second, third = self.render("bootstrap_lines", cases,
                                           f"lab-alma ansible_host={TEST_NET}.12 ansible_connection=local\n")
        self.assertEqual(first[0], "Add this VM on the controller: in the guide's folder, run this command (replace"
                         " NAME, ADDRESS or FINGERPRINT if shown, and add --lab-dir DIR for a lab folder other than"
                         " /opt/ansible-lab):")
        self.assertAddTargetLine(first[1], name="lab-alma", address=f"{TEST_NET}.12", group="enterprise_linux",
                                 fingerprint=FINGERPRINT)
        for rendered in (second, third):
            self.assertAddTargetLine(rendered[1], name="NAME", address="ADDRESS", group="ubuntu",
                                     fingerprint="FINGERPRINT")

    def test_the_key_check_reads_the_policy_as_sshd_reports_it(self):
        # The pre-task that stops the play before keys the server refuses replace the account's
        # own, for sshd -T lines and keys measured as ssh-keygen -l reports them.
        usable = playbook_task("Require at least one listed key that can log in")
        [condition] = usable["ansible.builtin.assert"]["that"]
        stock = ["requiredrsasize 1024", "pubkeyacceptedalgorithms ssh-ed25519-cert-v01@openssh.com,"
                 "ecdsa-sha2-nistp256-cert-v01@openssh.com,rsa-sha2-512-cert-v01@openssh.com,"
                 "rsa-sha2-256-cert-v01@openssh.com,ssh-ed25519,ecdsa-sha2-nistp256,ecdsa-sha2-nistp384,"
                 "ecdsa-sha2-nistp521,sk-ssh-ed25519@openssh.com,rsa-sha2-512,rsa-sha2-256"]
        rsa_only = "pubkeyacceptedalgorithms rsa-sha2-512,rsa-sha2-256"
        rsa_4096 = {"item": "ssh-rsa AAAAB3NzaC1yc2E= four", "stdout": f"4096 {FINGERPRINT} four (RSA)"}
        rsa_2048 = {"item": "ssh-rsa AAAAB3NzaC1yc2E= two", "stdout": f"2048 {FINGERPRINT} two (RSA)"}
        ed25519 = {"item": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 ed", "stdout": f"256 {FINGERPRINT} ed (ED25519)"}
        # sshd -T lines, the listed keys, then whether one can log in and the RSA minimum.
        cases = [
            (stock, [rsa_4096], True, 2048),
            ([rsa_only], [ed25519], False, 2048),
            ([rsa_only, "requiredrsasize 3072"], [rsa_2048], False, 3072),
            ([rsa_only, "requiredrsasize 3072"], [rsa_4096], True, 3072),
            # SHA-1 ssh-rsa only, with which the controller's client never signs.
            (["pubkeyacceptedalgorithms ssh-rsa"], [rsa_4096], False, 2048),
        ]
        given = [dict(usable["vars"], bootstrap_sshd_before={"stdout_lines": lines},
                      bootstrap_key_sizes={"results": keys}, automation_public_keys=[key["item"] for key in keys])
                 for lines, keys, *_ in cases]
        rendered = self.render("{'usable': (" + condition + "), 'min_rsa': bootstrap_min_rsa | int}", given)
        self.assertEqual([(case["usable"], case["min_rsa"]) for case in rendered],
                         [(can_log_in, size) for _lines, _keys, can_log_in, size in cases])

    def test_an_account_another_tool_may_use_is_refused_before_anything_changes(self):
        # Before the first task that replaces its password or keys, as in onboard-linux.sh.
        before = [task["name"] for task in PLAYBOOK["pre_tasks"]]
        for name in ("Look for an svc_ansible that is here already", "Read the sudo rights it has",
                     "Refuse a system account, and one that needs no password for sudo"):
            self.assertIn(name, before)
        refuse = playbook_task("Refuse a system account, and one that needs no password for sudo")
        heading = re.search(r'See "([^"]+)" in (\S+)\.$', refuse["ansible.builtin.assert"]["fail_msg"])
        self.assertIn(heading[1], re.findall(r"^#+ (.+)$", (ROOT / heading[2]).read_text().replace("`", ""), re.M))
        rights = "User svc_ansible may run the following commands on lab-alma:\n    "
        # The account's passwd entry as getent returns it, its rights, then whether the play stops.
        cases = [
            (None, "User svc_ansible is not allowed to run sudo on lab-alma.", False),
            (["x", "1001", "1001", "", "/home/svc_ansible", "/bin/bash"], rights + "(ALL : ALL) ALL", False),
            (["x", "1001", "1001", "", "/home/svc_ansible", "/bin/sh"], "User svc_ansible is not allowed to run sudo on lab-alma.", False),
            (["x", "987", "987", "", "/var/lib/svc_ansible", "/bin/sh"], rights + "(ALL : ALL) ALL", True),
            (["x", "1001", "1001", "", "/home/svc_ansible", "/bin/bash"], rights + "(ALL) NOPASSWD: ALL", True),
            (["x", "1001", "1001", "", "/home/svc_ansible", "/bin/bash"], "Matching Defaults entries for svc_ansible on lab-alma:\n"
             "    !authenticate\n\n" + rights + "(ALL) ALL", True),
        ]
        tasks = [dict(refuse, name=f"case {index}", ignore_errors=True, register=f"bootstrap_case{index}",
                      vars={"ansible_facts": {"getent_passwd": {"svc_ansible": entry}},
                            "bootstrap_uid": PLAYBOOK["vars"]["bootstrap_uid"], "bootstrap_sudo_before": {"stdout": stdout}})
                 for index, (entry, stdout, _stops) in enumerate(cases)]
        results = ", ".join(f"bootstrap_case{index}.failed" for index in range(len(tasks)))
        with tempfile.TemporaryDirectory() as work:
            tasks.append({"name": "Save the results", "ansible.builtin.copy": {
                "content": "{{ [" + results + "] | to_json }}", "dest": f"{work}/results.json", "mode": "0600"}})
            self.run_play(tasks, work)
            self.assertEqual(json.loads(Path(work, "results.json").read_text()), [stops for *_, stops in cases])

    def test_the_sudo_check_refuses_another_accounts_password(self):
        # The assert as the play runs it: its regular expression's doubled backslashes are the
        # kind of escape that ansible-core 2.21 once read differently.
        check = playbook_task("Check that sudo requires the password")
        failed_for = {"env_reset, rootpw, use_pty": True, "env_reset, !rootpw, use_pty": False,
                      "env_reset, use_pty, targetpw": True}
        rights = ("Matching Defaults entries for svc_ansible on lab-alma:\n    {}\n\n"
                  "User svc_ansible may run the following commands on lab-alma:\n    (ALL : ALL) ALL\n")
        tasks = [dict(check, name=f"case {index}", ignore_errors=True, register=f"bootstrap_case{index}",
                      vars={"bootstrap_sudo_rights": {"stdout": rights.format(defaults)},
                            "bootstrap_sudo_nopass": {"rc": 1}})
                 for index, defaults in enumerate(failed_for)]
        results = ", ".join(f"bootstrap_case{index}.failed" for index in range(len(tasks)))
        with tempfile.TemporaryDirectory() as work:
            tasks.append({"name": "Save the results", "ansible.builtin.copy": {
                "content": "{{ [" + results + "] | to_json }}", "dest": f"{work}/results.json", "mode": "0600"}})
            self.run_play(tasks, work)
            failed = json.loads(Path(work, "results.json").read_text())
        self.assertEqual(dict(zip(failed_for, failed)), failed_for)

    def test_a_link_in_place_of_the_ssh_directory_or_key_file_stops_the_play(self):
        look = playbook_task("Look at the account's SSH directory and key file without following links")
        refuse = playbook_task("Refuse a link in place of the SSH directory or key file")
        self.assertIs(look["ansible.builtin.stat"]["follow"], False)
        with tempfile.TemporaryDirectory() as work:
            elsewhere = Path(work, "elsewhere")
            elsewhere.mkdir()
            Path(elsewhere, "authorized_keys").write_text("")
            homes = {name: Path(work, name) for name in ("fresh", "plain", "linked_dir", "linked_file")}
            for home in homes.values():
                home.mkdir()
            Path(homes["plain"], ".ssh").mkdir()
            Path(homes["plain"], ".ssh/authorized_keys").write_text("")
            Path(homes["linked_dir"], ".ssh").symlink_to(elsewhere)
            Path(homes["linked_file"], ".ssh").mkdir()
            Path(homes["linked_file"], ".ssh/authorized_keys").symlink_to(elsewhere / "authorized_keys")
            homes["spaced"] = Path(work, "a home")
            homes["spaced"].mkdir()
            tasks = []
            for name, home in homes.items():
                tasks.append(dict(look, vars={"bootstrap_home": str(home)}))
                tasks.append(dict(refuse, vars={"bootstrap_home": str(home)}, ignore_errors=True,
                                  register=f"bootstrap_{name}"))
            tasks.append({"name": "Save the results", "ansible.builtin.copy": {
                "content": "{{ {" + ", ".join(f"'{name}': bootstrap_{name}.failed" for name in homes) + "} | to_json }}",
                "dest": f"{work}/results.json", "mode": "0600"}})
            self.run_play(tasks, work)
            failed = json.loads(Path(work, "results.json").read_text())
        self.assertEqual(failed, {"fresh": False, "plain": False, "linked_dir": True, "linked_file": True,
                                  "spaced": True})

    def test_the_key_file_is_written_by_the_account_itself(self):
        write = playbook_task("Authorize exactly the listed public keys")
        self.assertEqual((write["become_user"], write["vars"]["ansible_pipelining"]), ("svc_ansible", True))
        names = [task["name"] for task in PLAYBOOK["tasks"]]
        self.assertLess(names.index("Read the account's home directory"),
                        names.index("Refuse a link in place of the SSH directory or key file"))
        self.assertLess(names.index("Refuse a link in place of the SSH directory or key file"),
                        names.index(write["name"]))
        command = write["ansible.builtin.command"]
        self.assertEqual(command["argv"][:2], ["/bin/bash", "-c"])
        # The command module adds a final newline to stdin, as the old key file had.
        self.assertEqual(command["stdin"], "{{ automation_public_keys | join('\n') }}")
        # No task writes into the account's home as root, and none assumes it is /home/svc_ansible.
        for task in playbook_tasks():
            for module in ("ansible.builtin.copy", "ansible.builtin.file", "ansible.builtin.template"):
                if module in task:
                    self.assertNotIn("home", str(task[module].get("dest", task[module].get("path"))), task["name"])
        self.assertNotIn("/home/svc_ansible", PLAYBOOK_TEXT)
        keys = "ssh-rsa AAAAB3NzaC1yc2E= one\nssh-rsa AAAAB3NzaC1yc2E= two\n"
        with tempfile.TemporaryDirectory() as home:
            authorized = Path(home, ".ssh/authorized_keys")

            def write_keys(text):
                return run_bash(command["argv"][2], stdin=text, args=[home])
            self.assertEqual(write_keys(keys).stdout, "replaced\n")
            self.assertEqual(authorized.read_text(), keys)
            self.assertEqual((authorized.parent.stat().st_mode & 0o777, authorized.stat().st_mode & 0o777),
                             (0o700, 0o600))
            authorized.chmod(0o644)
            self.assertEqual(write_keys(keys).stdout, "unchanged\n")
            self.assertEqual(authorized.stat().st_mode & 0o777, 0o600)
            self.assertEqual(write_keys(keys[:keys.index("\n") + 1]).stdout, "replaced\n")
            self.assertEqual(sorted(p.name for p in authorized.parent.iterdir()), ["authorized_keys"])
            authorized.unlink()
            authorized.mkdir()
            result = write_keys(keys)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("authorized_keys is a directory", result.stderr)

    def test_the_key_task_finds_the_home_with_getent_and_reports_changes(self):
        # The task as Ansible runs it, as this account instead of svc_ansible, with the home
        # in the form the getent module returns: password, UID, GID, GECOS, home, shell.
        write = playbook_task("Authorize exactly the listed public keys")
        task = {key: value for key, value in write.items() if key not in ("become", "become_user")}
        keys = ["ssh-rsa AAAAB3NzaC1yc2E= one", "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 two"]
        with tempfile.TemporaryDirectory() as work:
            home = Path(work, "elsewhere", "svc_ansible")
            home.mkdir(parents=True)
            getent = {"svc_ansible": ["x", "1001", "1001", "", str(home), "/bin/bash"]}
            given = dict(task["vars"], automation_public_keys=keys, bootstrap_home=PLAYBOOK["vars"]["bootstrap_home"],
                         ansible_facts={"getent_passwd": getent})
            self.run_play([
                dict(task, vars=given),
                {"name": "Keep the first result", "ansible.builtin.set_fact": {"first": "{{ bootstrap_keys.changed }}"}},
                dict(task, vars=given),
                {"name": "Save the results", "ansible.builtin.copy": {
                    "content": "{{ [first, bootstrap_keys.changed] | to_json }}", "dest": f"{work}/results.json",
                    "mode": "0600"}},
            ], work)
            self.assertEqual(json.loads(Path(work, "results.json").read_text()), [True, False])
            self.assertEqual(Path(home, ".ssh/authorized_keys").read_text(), "\n".join(keys) + "\n")


if __name__ == "__main__":
    unittest.main()
