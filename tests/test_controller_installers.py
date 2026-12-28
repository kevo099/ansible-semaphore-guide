"""Offline installer safety checks; no test installs packages or starts services."""

import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALLERS = ("install-controller.sh", "install-controller-el9.sh")
COMMON = ROOT / "controller" / "controller-common.sh"


class InstallerPlanTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.work = Path(self.directory.name)
        self.commands = self.work / "commands"
        self.commands.mkdir()
        self.log = self.work / "unexpected-commands"
        # A plan must stop before invoking any command that could change the VM,
        # contact the network or load a helper which might do either.
        for command in ("apt-get", "dnf", "curl", "install", "mkdir", "cp", "chmod",
                        "chown", "rm", "tar", "useradd", "systemctl", "git", "ssh-keygen",
                        "runuser", "restorecon", "setfacl", "python3", "python3.12"):
            executable = self.commands / command
            executable.write_text('#!/bin/bash\nprintf "%s\\n" "$0" >> "$COMMAND_LOG"\nexit 97\n')
            executable.chmod(0o755)
        self.environment = {
            **os.environ,
            "PATH": str(self.commands) + os.pathsep + os.environ["PATH"],
            "COMMAND_LOG": str(self.log),
            "SUDO_USER": "",
        }

    def run_installer(self, installer, *arguments):
        result = subprocess.run(["/bin/bash", str(ROOT / "controller" / installer), *arguments],
                                cwd=self.work, env=self.environment,
                                capture_output=True, text=True, timeout=10)
        self.assertFalse(self.log.exists(), self.log.read_text() if self.log.exists() else "")
        return result

    def test_default_and_explicit_plan_are_read_only_and_describe_local_seeding(self):
        for installer in INSTALLERS:
            for arguments in ((), ("--plan",),
                              ("--plan", "--editor", "labeditor", "--lab-dir",
                               str(self.work / "unused-lab"), "--expose", "https"),
                              ("--editor", "labeditor", "--expose", "http"),
                              ("--expose", "https", "--address", "controller.example.test")):
                with self.subTest(installer=installer, arguments=arguments):
                    result = self.run_installer(installer, *arguments)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertRegex(result.stdout, r"(?m)^Plan:")
                    self.assertIn("task templates", result.stdout)
                    self.assertIn("local folder", result.stdout)
                    self.assertFalse((self.work / "unused-lab").exists())

    def test_invalid_options_fail_before_any_installation(self):
        for installer in INSTALLERS:
            for arguments in (("--unknown",), ("--editor",), ("--lab-dir",),
                              ("--editor", ""), ("--lab-dir", ""),
                              ("--editor", "--apply"), ("--lab-dir", "--apply"),
                              ("--plan", "--apply"), ("--apply", "--plan"),
                              ("--expose",), ("--expose", "ftp"),
                              ("--address",), ("--expose", "https", "--address", ""),
                              ("--expose", "https", "--address", "--apply"),
                              ("--address", "controller.example.test"),
                              ("--apply", "--editor", "labeditor", "--address", "controller.example.test")):
                with self.subTest(installer=installer, arguments=arguments):
                    result = self.run_installer(installer, *arguments)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("Usage:", result.stdout)

    def test_address_without_expose_says_why_it_is_refused(self):
        for installer in INSTALLERS:
            with self.subTest(installer=installer):
                result = self.run_installer(installer, "--address", "controller.example.test")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("Pass --address together with --expose.", result.stdout)

    def test_what_the_installer_runs_gets_a_locale_every_machine_has(self):
        # id is the first command of --apply; the workstation's locale came with the login.
        (self.commands / "id").write_text('#!/bin/bash\nprintf "%s" "$LC_ALL" > "$COMMAND_LOG.locale"\nprintf "1000\\n"\n')
        (self.commands / "id").chmod(0o755)
        self.environment.update(LANG="xx_XX.UTF-8", LC_ALL="xx_XX.UTF-8")
        for installer in INSTALLERS:
            with self.subTest(installer=installer):
                self.run_installer(installer, "--apply", "--editor", "labeditor")
                self.assertEqual(Path(f"{self.log}.locale").read_text(), "C.UTF-8")

    def test_apply_refuses_non_root_before_os_checks_or_mutations(self):
        executable = self.commands / "id"
        executable.write_text("#!/bin/bash\nprintf '1000\\n'\n")
        executable.chmod(0o755)
        for installer in INSTALLERS:
            with self.subTest(installer=installer):
                result = self.run_installer(installer, "--apply", "--editor", "labeditor")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("sudo", result.stdout)

    def test_apply_refuses_unsupported_os_before_any_mutations(self):
        executable = self.commands / "id"
        executable.write_text("#!/bin/bash\nprintf '0\\n'\n")
        executable.chmod(0o755)
        startup = self.work / "fake-os.sh"
        startup.write_text('''source() {
  if [[ "$1" == /etc/os-release ]]; then
    ID=$TEST_OS_ID; VERSION_ID=$TEST_OS_VERSION
  else
    builtin source "$@"
  fi
}
''')
        self.environment["BASH_ENV"] = str(startup)
        for installer, distribution, version in (("install-controller.sh", "debian", "12"),
                                                   ("install-controller.sh", "ubuntu", "22.04"),
                                                   ("install-controller-el9.sh", "ubuntu", "24.04"),
                                                   ("install-controller-el9.sh", "rocky", "9.3")):
            with self.subTest(installer=installer, distribution=distribution, version=version):
                self.environment.update(TEST_OS_ID=distribution, TEST_OS_VERSION=version)
                result = self.run_installer(installer, "--apply", "--editor", "labeditor")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("Requires", result.stdout)


class InlinePythonTests(unittest.TestCase):
    """The shell scripts run as root, from whatever folder the operator is in."""

    def test_inline_python_runs_isolated(self):
        # -I leaves the working directory and the PYTHON* variables out, so a module file
        # there cannot stand in for one the snippet imports.
        scripts = set()
        for script in sorted((ROOT / "controller").glob("*.sh")):
            for match in re.finditer(r"\bpython3(?:\.\d+)?((?: -\w+)*) (?:-c|-)(?=\s)", script.read_text()):
                scripts.add(script.name)
                with self.subTest(script=script.name, command=match.group(0)):
                    self.assertIn("-I", match.group(1).split())
        self.assertEqual(scripts, {"add-target.sh", "expose-semaphore.sh", "first-boot.sh", "update-runtime.sh", *INSTALLERS})


class SharedPreflightTests(unittest.TestCase):
    def run_helper(self, body, *arguments):
        return subprocess.run(["/bin/bash", "-c", 'set -euo pipefail; source "$1"; shift; ' + body,
                               "controller-test", str(COMMON), *arguments],
                              capture_output=True, text=True, timeout=10)

    def test_parser_preserves_defaults_and_requested_lab_settings(self):
        body = '''
usage() { :; }
SUDO_USER=sudoeditor
controller_parse_args "$@"
printf '%s\\n' "$mode" "$editor" "$lab_dir" "$expose" "$expose_address"
[[ $fapolicyd_ready == no ]] || printf 'fapolicyd-ready\\n'
'''
        for arguments, expected in (((), ["--plan", "sudoeditor", "/opt/ansible-lab", "", ""]),
                                    (("--apply", "--fapolicyd-ready"),
                                     ["--apply", "sudoeditor", "/opt/ansible-lab", "", "", "fapolicyd-ready"]),
                                    (("--apply", "--editor", "labeditor", "--lab-dir", "/srv/lab",
                                      "--expose", "https"), ["--apply", "labeditor", "/srv/lab", "https", ""]),
                                    (("--address", "controller.example.test", "--apply", "--expose", "http"),
                                     ["--apply", "sudoeditor", "/opt/ansible-lab", "http",
                                      "controller.example.test"])):
            with self.subTest(arguments=arguments):
                result = self.run_helper(body, *arguments)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout.splitlines(), expected)

    def validate_lab(self, path, editor="labeditor", parent_access=True):
        # Account/permission lookups are simulated, while realpath performs real
        # normalization. The tests need neither root nor those accounts to exist.
        body = '''
lab_dir=$1; editor=$2
runuser() { [[ "$PARENT_ACCESS" == yes ]]; }
getent() { [[ "$1" == passwd && "$2" == labeditor ]]; }
PARENT_ACCESS=$3
controller_validate_lab
printf 'LAB=%s\\n' "$lab_dir"
'''
        return self.run_helper(body, path, editor, "yes" if parent_access else "no")

    def test_rejects_service_inaccessible_paths_after_normalization(self):
        blocked = ("/home", "/root", "/run/user", "/tmp", "/var/tmp", "/var/lib/semaphore")
        for prefix in blocked:
            for path in (prefix, prefix + "/lab", "/srv/.." + prefix + "/lab"):
                with self.subTest(path=path):
                    result = self.validate_lab(path)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("cannot read", result.stdout)

    def test_rejects_relative_and_filesystem_root_paths(self):
        for path in ("lab", "./lab", "/", "/srv/.."):
            with self.subTest(path=path):
                result = self.validate_lab(path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("lab folder", result.stdout)

    def test_normalizes_allowed_paths(self):
        for path in ("/opt/ansible-lab/", "/opt/example/../ansible-lab"):
            with self.subTest(path=path):
                result = self.validate_lab(path)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("LAB=/opt/ansible-lab", result.stdout)

    def test_rejects_missing_editor_and_inaccessible_parent(self):
        for editor in ("", "root", "semaphore", "missing-editor"):
            with self.subTest(editor=editor):
                result = self.validate_lab("/opt/ansible-lab", editor=editor)
                self.assertNotEqual(result.returncode, 0)
        result = self.validate_lab("/opt/ansible-lab", parent_access=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("permissions", result.stdout)

    def test_existing_lab_and_dangling_symlink_refuse_fresh_install(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lab"
            for dangling in (False, True):
                with self.subTest(dangling_symlink=dangling):
                    if dangling:
                        path.symlink_to(Path(directory) / "missing")
                    else:
                        path.mkdir()
                    result = self.run_helper('lab_dir=$1; controller_require_fresh_state', str(path))
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("Existing state:", result.stdout)
                    if dangling:
                        self.assertTrue(path.is_symlink())
                        path.unlink()
                    else:
                        self.assertTrue(path.is_dir())
                        path.rmdir()


class FapolicydPreflightTests(unittest.TestCase):
    """Where fapolicyd is active, as after the DISA STIG, the installer stops before it changes anything."""

    # What fapolicyd-cli --list printed on RHEL 9.8 with fapolicyd 2.0.1 after the vendor's STIG fixes, without
    # the four lines of this guide, which stood between rules 5 and 10.
    STOCK = [
        "-> %languages="
        "application/x-bytecode.ocaml,application/x-bytecode.python,application/java-archive,"
        "text/x-java,application/x-java-applet,application/javascript,text/javascript,text/x-awk,"
        "text/x-gawk,text/x-lisp,application/x-elc,text/x-lua,text/x-m4,text/x-nftables,"
        "text/x-perl,text/x-php,text/x-script.python,text/x-python,text/x-R,text/x-ruby,"
        "text/x-script.guile,text/x-tcl,text/x-luatex,text/x-systemtap",
        "1. allow perm=any uid=0 : dir=/var/tmp/",
        "2. allow perm=any uid=0 trust=1 : all",
        "3. allow perm=open exe=/usr/bin/rpm : all",
        "4. allow perm=open exe=/usr/bin/python3.9 comm=dnf : all",
        "5. deny_audit perm=any pattern=ld_so : all",
        "10. deny_audit perm=any all : ftype=application/x-bad-elf",
        "11. allow perm=open all : ftype=application/x-sharedlib trust=1",
        "12. deny_audit perm=open all : ftype=application/x-sharedlib",
        "13. allow perm=execute all : trust=1",
        "14. allow perm=open all : ftype=%languages trust=1",
        "15. deny_audit perm=any all : ftype=%languages",
        "16. allow perm=any all : ftype=text/x-shellscript",
        "17. deny_audit perm=execute all : all",
        "18. allow perm=open all : all",
        "19. deny perm=any all : all"]
    OURS = ["allow perm=any all : path=/usr/local/bin/semaphore",
            "allow perm=any all : dir=/opt/ansible-venv/",
            "allow perm=open all : dir=/srv/lab/ ftype=%languages",
            "allow perm=open all : dir=/srv/guides/ansible-semaphore-guide/ ftype=%languages"]
    READY = "the file is read"
    REFUSED = "head: cannot open '/srv/guides/ansible-semaphore-guide/scripts/summarize_xccdf.py' for reading: " \
              "Operation not permitted"

    def check(self, loaded, *arguments, active=True, cli=True, permissive=False, lab="/srv/lab",
              guide="/srv/guides/ansible-semaphore-guide", read=READY):
        # runuser stands in for the editor's read of one guide script: its standard error is what head printed.
        body = '''
usage() { :; }
rules=$1; cli=$2; active=$3; fapolicyd_conf=$4; lab=$5; repo_dir=$6; read_error=$7; shift 7
SUDO_USER=admin
systemctl() { [[ "$*" == "is-active --quiet fapolicyd" && $active == yes ]]; }
runuser() {
  [[ "$*" == "-u admin -- head -c 1 -- $repo_dir/scripts/summarize_xccdf.py" ]] || { echo "unexpected: runuser $*"; exit 9; }
  [[ -z "$read_error" ]] || { echo "$read_error" >&2; return 1; }
  printf '#'
}
if [[ $cli == yes ]]; then fapolicyd-cli() { [[ "$1" == --list ]] && cat "$rules"; }; fi
if [[ $cli == failing ]]; then fapolicyd-cli() { cat "$rules"; return 1; }; fi
controller_parse_args --apply --lab-dir "$lab" "$@"
controller_check_fapolicyd
echo CONTINUES
'''
        with tempfile.TemporaryDirectory() as directory:
            rules = Path(directory) / "rules"
            rules.write_text("\n".join(loaded) + "\n")
            conf = Path(directory) / "fapolicyd.conf"
            conf.write_text(f"permissive = {1 if permissive else 0}\nallow_filesystem_mark = 0\n")
            # A PATH without fapolicyd-cli, so that only the stand-in function can supply it.
            return subprocess.run(["/bin/bash", "-c", 'set -euo pipefail; source "$1"; shift; ' + body, "controller-test",
                                   str(COMMON), str(rules), {True: "yes", False: "no"}.get(cli, cli),
                                   "yes" if active else "no", str(conf), lab, guide,
                                   "" if read == self.READY else read, *arguments],
                                  capture_output=True, text=True, timeout=10, env={"PATH": "/usr/bin:/bin"})

    def numbered(self, rules, first):
        return [f"{first + offset}. {rule}" for offset, rule in enumerate(rules)]

    def with_ours(self, ours=None, after=6):
        """The stock list with our lines after its first `after` lines: after rule 5, where a file numbered 35 puts them."""
        return self.STOCK[:after] + self.numbered(self.OURS if ours is None else ours, after) + self.STOCK[after:]

    def assert_goes_on(self, result):
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr), (0, "CONTINUES", ""))

    def assert_refused(self, result, sentence="The number matters"):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("CONTINUES", result.stdout)
        self.assertIn(sentence, result.stdout)
        self.assertEqual(result.stderr, "")

    def test_a_machine_without_the_rules_is_refused_with_the_rules_for_its_own_paths(self):
        result = self.check(self.STOCK)
        self.assert_refused(result, "nothing was changed.")
        self.assertIn("/etc/fapolicyd/rules.d/35-ansible-semaphore-guide.rules", result.stdout)
        # The four lines stand alone, ready to copy, with the lab folder and the clone of this run.
        lines = result.stdout.splitlines()
        start = lines.index(self.OURS[0])
        self.assertEqual(lines[start:start + 4], self.OURS)
        self.assertIn("  sudo fagenrules --load", lines)
        self.assertIn("--fapolicyd-ready", result.stdout)

    def test_the_rules_before_fapolicyds_own_denials_let_the_installer_go_on(self):
        self.assert_goes_on(self.check(self.with_ours()))
        # Written with other spacing, they are the same rules.
        spaced = [rule.replace(" : ", "  :   ") + " " for rule in self.OURS]
        self.assert_goes_on(self.check(self.with_ours(spaced)))

    def test_each_of_the_four_rules_is_required(self):
        for missing in range(4):
            with self.subTest(missing=self.OURS[missing]):
                self.assert_refused(self.check(self.with_ours(self.OURS[:missing] + self.OURS[missing + 1:])))
        other_lab = [rule.replace("/srv/lab/", "/opt/ansible-lab/") for rule in self.OURS]
        self.assert_refused(self.check(self.with_ours(other_lab)))

    def test_a_rule_that_only_looks_like_ours_does_not_count(self):
        for index, look_alike in ((0, "allow perm=any all : path=/usr/local/bin/semaphore-old"),
                                  (1, "allow perm=any all : dir=/opt/ansible-venv/ trust=1"),
                                  (2, "allow perm=open uid=0 : dir=/srv/lab/ ftype=%languages"),
                                  (3, "allow perm=open all : dir=/srv/guides/ansible-semaphore-guide/ ftype=%languages trust=1")):
            with self.subTest(look_alike):
                ours = list(self.OURS)
                ours[index] = look_alike
                self.assert_refused(self.check(self.with_ours(ours)))

    def test_every_one_of_the_four_has_to_come_before_the_rule_that_denies_it(self):
        # All four after the shared-library rule, and each single one after the rule that would deny it.
        self.assert_refused(self.check(self.with_ours(after=self.STOCK.index(
            "12. deny_audit perm=open all : ftype=application/x-sharedlib") + 1)))
        for index, stock_line in ((0, "17. deny_audit perm=execute all : all"),
                                  (1, "12. deny_audit perm=open all : ftype=application/x-sharedlib"),
                                  (2, "15. deny_audit perm=any all : ftype=%languages"),
                                  (3, "19. deny perm=any all : all")):
            with self.subTest(late=self.OURS[index], after=stock_line):
                early = [rule for position, rule in enumerate(self.OURS) if position != index]
                loaded = self.with_ours(early)
                loaded.insert(loaded.index(stock_line) + 1, "30. " + self.OURS[index])
                self.assert_refused(self.check(loaded))
        # A rule set without the shared-library rules: the denial of scripts, or of everything, still counts.
        for name, dropped in (("scripts", ("x-sharedlib",)), ("everything", ("x-sharedlib", "%languages"))):
            with self.subTest(denied=name):
                stock = [line for line in self.STOCK if not any(word in line for word in dropped)]
                self.assert_goes_on(self.check(stock[:6] + self.numbered(self.OURS, 6) + stock[6:]))
                self.assert_refused(self.check(stock[:-2] + self.numbered(self.OURS, 30) + stock[-2:]))

    def test_a_rule_list_that_cannot_be_read_is_refused(self):
        self.assert_refused(self.check(self.with_ours(), cli="failing"))

    def test_rules_that_fapolicyd_has_not_loaded_yet_are_refused(self):
        # fagenrules without --load: the compiled file has the lines and fapolicyd still refuses the editor.
        result = self.check(self.with_ours(), read=self.REFUSED)
        self.assert_refused(result, "does not apply\nthem yet: it still refuses admin a script in the guide's folder.")
        self.assertIn("  sudo fagenrules --load", result.stdout.splitlines())
        self.assertIn("Nothing was changed.", result.stdout)
        self.assertNotIn("The number matters", result.stdout)
        # A file mode that keeps another editor out of the guide's folder is not fapolicyd's refusal.
        self.assert_goes_on(self.check(self.with_ours(), read="head: cannot open 'summarize_xccdf.py' for reading: "
                                                             "Permission denied"))

    def test_a_folder_with_a_space_is_refused_before_a_rule_is_printed_for_it(self):
        for name, options in (("lab folder", {"lab": "/srv/my lab"}), ("guide's folder", {"guide": "/srv/my guides/guide"})):
            with self.subTest(name):
                result = self.check(self.with_ours(), **options)
                self.assert_refused(result, "cannot name a path with a\nspace in it:")
                self.assertIn("Nothing was changed.", result.stdout)
                self.assertNotIn("allow perm=", result.stdout)
        self.assert_goes_on(self.check(self.STOCK, "--fapolicyd-ready", lab="/srv/my lab"))

    def test_the_guides_folder_is_named_by_the_path_its_links_lead_to(self):
        # fapolicyd compares resolved paths, so a rule with the link's name would allow nothing.
        with tempfile.TemporaryDirectory() as directory:
            real = Path(directory).resolve() / "export" / "home" / "admin" / "guide"
            real.mkdir(parents=True)
            (Path(directory).resolve() / "home").symlink_to("export/home")
            through_link = str(Path(directory).resolve() / "home" / "admin" / "guide")
            result = self.check(self.STOCK, guide=through_link)
            self.assert_refused(result)
            self.assertIn(f"allow perm=open all : dir={real}/ ftype=%languages", result.stdout.splitlines())
            self.assertNotIn(f"dir={through_link}/", result.stdout)
            ours = self.OURS[:3] + [f"allow perm=open all : dir={real}/ ftype=%languages"]
            self.assert_goes_on(self.check(self.with_ours(ours), guide=through_link))
            linked = self.OURS[:3] + [f"allow perm=open all : dir={through_link}/ ftype=%languages"]
            self.assert_refused(self.check(self.with_ours(linked), guide=through_link))

    def test_no_fapolicyd_an_idle_or_a_permissive_one_and_the_option_all_go_on(self):
        for name, arguments in (("not installed", {"cli": False}), ("not active", {"active": False}),
                                ("permissive", {"permissive": True})):
            with self.subTest(name):
                # Not even the read as the editor is tried.
                self.assert_goes_on(self.check(self.STOCK, read=self.REFUSED, **arguments))
        self.assert_goes_on(self.check(self.STOCK, "--fapolicyd-ready", read=self.REFUSED))

    def test_both_installers_check_before_the_first_package(self):
        for script, first_change in (("install-controller-el9.sh", "dnf -y install"), ("install-controller.sh", "apt-get")):
            with self.subTest(script=script):
                text = (COMMON.parent / script).read_text()
                self.assertEqual(text.count("\ncontroller_check_fapolicyd\n"), 1)
                self.assertLess(text.index("\ncontroller_require_fresh_state"), text.index("\ncontroller_check_fapolicyd\n"))
                self.assertLess(text.index("\ncontroller_check_fapolicyd\n"), text.index(first_change, text.index("\nPLAN\n")))
                self.assertIn("--fapolicyd-ready", text)

    def test_the_lab_folder_is_made_a_repository_without_gits_hook_samples(self):
        # One of Git's sample hooks is a Perl script that fapolicyd denies to every account but root.
        self.assertIn('git -C "$lab_dir" init -q -b main --template=\n', COMMON.read_text())


class SshClientPreflightTests(unittest.TestCase):
    """Where ssh does not start for an ordinary account, as after usg on Ubuntu, the installer stops before it changes anything."""

    DENIED = "Can't open user config file /etc/ssh/ssh_config.d/00-cipher-list.conf: Permission denied"

    def check(self, error=None, status=0, ssh=True):
        # runuser stands in for the start of ssh as the account nobody; its standard error is what ssh printed.
        body = '''
usage() { :; }
ssh_error=$1; ssh_status=$2
runuser() {
  [[ "$*" == "-u nobody -- ssh -G 127.0.0.1" && "$LC_ALL" == C ]] || { echo "unexpected: LC_ALL=$LC_ALL runuser $*" >&2; return 9; }
  echo "host 127.0.0.1"
  [[ -z "$ssh_error" ]] || echo "$ssh_error" >&2
  return "$ssh_status"
}
controller_check_ssh_client
echo CONTINUES
'''
        with tempfile.TemporaryDirectory() as directory:
            # Only cat and, for a machine that has it, a stand-in ssh are on the PATH.
            Path(directory, "cat").symlink_to(shutil.which("cat"))
            if ssh:
                Path(directory, "ssh").write_text("#!/bin/sh\nexit 0\n")
                Path(directory, "ssh").chmod(0o755)
            return subprocess.run(["/bin/bash", "-c", 'set -euo pipefail; source "$1"; shift; ' + body, "controller-test",
                                   str(COMMON), error or "", str(status)],
                                  capture_output=True, text=True, timeout=10, env={"PATH": directory})

    def test_a_machine_where_ssh_starts_goes_on(self):
        result = self.check()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "CONTINUES\n", ""))

    def test_a_client_configuration_for_root_only_is_refused_with_the_remedy(self):
        result = self.check(self.DENIED + "\n/etc/ssh/ssh_config: terminating, 1 bad configuration options", status=255)
        self.assertEqual((result.returncode, result.stderr), (1, ""), result.stdout)
        self.assertNotIn("CONTINUES", result.stdout)
        lines = result.stdout.splitlines()
        self.assertIn("  " + self.DENIED, lines)
        self.assertIn("  sudo chmod 0644 /etc/ssh/ssh_config.d/*.conf", lines)
        self.assertIn("Nothing was changed.", result.stdout)
        # What ssh printed on its standard output is not part of the message.
        self.assertNotIn("host 127.0.0.1", result.stdout)

    def test_a_failure_without_a_message_is_still_refused(self):
        result = self.check(status=1)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("  ssh -G 127.0.0.1 ended with an error and no message", result.stdout.splitlines())

    def test_an_image_without_ssh_is_not_checked(self):
        result = self.check(self.DENIED, status=255, ssh=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "CONTINUES\n", ""))

    def test_both_installers_check_before_the_first_package(self):
        for script, first_change in (("install-controller-el9.sh", "dnf -y install"), ("install-controller.sh", "apt-get")):
            with self.subTest(script=script):
                text = (COMMON.parent / script).read_text()
                self.assertEqual(text.count("\ncontroller_check_ssh_client\n"), 1)
                self.assertIn("\ncontroller_check_fapolicyd\ncontroller_check_ssh_client\n", text)
                self.assertLess(text.index("\ncontroller_check_ssh_client\n"), text.index(first_change, text.index("\nPLAN\n")))

    def test_the_readiness_check_asks_the_same_of_the_service_account(self):
        # Mid-installation, and at every later check: the account that starts ssh for a job.
        check = (COMMON.parent / "check-controller.py").read_text()
        self.assertIn('checks["service_can_start_ssh"] = command_ok(["runuser", "-u", "semaphore", "--", "ssh", "-G", "127.0.0.1"])',
                      check)


class PinnedVersionTests(unittest.TestCase):
    """The versions that the installers and update-runtime.sh use, and the places that repeat them."""

    RELEASE, DIGEST = (re.search(rf"(?m)^semaphore_{name}=(.*)$", COMMON.read_text())[1] for name in ("version", "digest"))
    PINS, TEST_PINS = (dict(line.split("==") for line in (ROOT / name).read_text().splitlines() if "==" in line)
                       for name in ("requirements-controller.txt", "requirements-dev.txt"))

    def test_the_installers_and_the_pages_name_the_pinned_versions(self):
        for installer in INSTALLERS:
            self.assertIn(f"\nCreates a native Semaphore {self.RELEASE} / PostgreSQL 16 / Ansible {self.PINS['ansible-core']} controller\n",
                          (COMMON.parent / installer).read_text(), installer)
        stage_1 = (ROOT / "docs" / "stage-1-controller.md").read_text()
        self.assertIn(f"| Semaphore Community {self.RELEASE}, checksum-verified,", stage_1)
        self.assertIn(f"`/opt/ansible-venv` with ansible-core {self.PINS['ansible-core']} and", stage_1)
        # The two pages whose reader downloads the program by hand.
        for page in ("manual-controller-ubuntu.md", "18-runners.md"):
            text = (ROOT / "docs" / page).read_text()
            with self.subTest(page=page):
                self.assertEqual(set(re.findall(r"releases/(?:download|tag)/v([\d.]+\d)|semaphore_community_([\d.]+)_linux", text)),
                                 {(self.RELEASE, ""), ("", self.RELEASE)})
                self.assertEqual(set(re.findall(r"\b[0-9a-f]{64}\b", text)), {self.DIGEST})
                self.assertIn(f"reports core {self.PINS['ansible-core']}", text)

    @unittest.skipUnless(shutil.which("ansible"), "ansible-core is not installed")
    def test_the_pinned_ansible_starts_without_a_warning(self):
        # Every command and every Semaphore job would show it.
        self.assertEqual({name: self.PINS[name] for name in self.TEST_PINS if name in self.PINS},
                         {name: version for name, version in self.TEST_PINS.items() if name in self.PINS})
        self.assertIn("cryptography", self.TEST_PINS)
        result = subprocess.run(["ansible", "--version"], env={**os.environ, "LC_ALL": "C.UTF-8"}, cwd="/",
                                capture_output=True, text=True, timeout=60)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn(f"[core {self.PINS['ansible-core']}]", result.stdout)


def relocated(text, root):
    """A page's or a script's text with its absolute paths moved below root."""
    return re.sub(r"(?<![\w./])/(?=(?:etc|opt|srv|usr|var)/)", f"{root}/", text)


class CaptureTests(unittest.TestCase):
    """Chapter 10's capture, run on a tree in a temporary folder with stand-ins for its programs."""

    def test_the_capture_does_not_depend_on_the_locale_of_the_administrators_workstation(self):
        page = (ROOT / "docs" / "10-recovery.md").read_text().split("\n## A private application capture\n")[1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stand_ins = {"bin/sudo": 'exec "$@"', "bin/systemctl": "exit 0", "bin/runuser": "echo data", "bin/tar": 'echo > "$4"',
                         "usr/local/bin/semaphore": "echo version", "opt/ansible-venv/bin/python": "echo packages",
                         "opt/ansible-venv/bin/ansible": '[[ $LC_ALL == C.UTF-8 ]] || { echo "unsupported locale setting" >&2; exit 1; }'}
            for name, body in stand_ins.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(f"#!/bin/bash\n{body}\n")
                (root / name).chmod(0o755)
            result = subprocess.run(["bash", "-c", relocated(re.search(r"^```bash\n(.*?)^```", page, re.MULTILINE | re.DOTALL)[1], root)],
                                    env={"PATH": f"{root / 'bin'}:{os.environ['PATH']}", "LANG": "xx_XX.UTF-8", "LC_ALL": "xx_XX.UTF-8"},
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertRegex(result.stdout.splitlines()[-1], rf"^Private capture complete: {root}/var/backups/semaphore-guide/\w+$")


@unittest.skipIf(os.geteuid() == 0, "the page's block removes folders; run as an ordinary account")
class StartOverTests(unittest.TestCase):
    """Stage 1's block for an installation that stopped, run on a tree in a temporary folder."""

    PAGE = ROOT / "docs" / "stage-1-controller.md"
    MADE = ("etc/semaphore/config.json", "etc/systemd/system/semaphore.service", "opt/ansible-venv/bin/pip",
            "usr/local/bin/semaphore", "var/lib/semaphore/tmp/x", "srv/my lab/playbooks/x.yml",
            "var/cache/ansible-semaphore-guide/semaphore")
    DATA = {"install-controller.sh": "var/lib/postgresql/16/main/PG_VERSION", "install-controller-el9.sh": "var/lib/pgsql/data/PG_VERSION"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.log = self.root / "commands"

    def machine(self, installer):
        """What a run of the installer leaves when it stops while it seeds Semaphore, and the commands of that system."""
        for name in (*self.MADE, self.DATA[installer], "etc/postgresql/16/main/pg_hba.conf"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text("")
        (self.root / "etc/semaphore/known_hosts").write_text("")
        subprocess.run(["git", "config", "--file", self.root / "etc/semaphore/gitconfig", "--add", "safe.directory",
                        self.root / "srv/my lab"], check=True)
        (self.root / "passwd").write_text("semaphore:x:990:990::/var/lib/semaphore:/usr/sbin/nologin\n")
        # The command lines of the machine's processes; reading the installer is not running it.
        self.processes = self.root / "commands.processes"
        self.processes.write_text("less controller/install-controller.sh\nbash\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for tool in ("bash", "cat", "find", "git", "grep", "rm", "sed"):
            (self.bin / tool).symlink_to(shutil.which(tool))
        stand_ins = {"sudo": 'exec "$@"', "systemctl": 'echo "systemctl $*" >> "$COMMAND_LOG"',
                     "getent": '[[ $1 == passwd ]] && grep "^$2:" "$ACCOUNTS"', "userdel": 'sed -i "/^$1:/d" "$ACCOUNTS"',
                     "pgrep": '[[ $1 == -f ]] && grep -E -- "$2" "$COMMAND_LOG.processes"'}
        if installer == "install-controller.sh":
            # A package's script may read its input, which here must not be the rest of the block. The dpkg of
            # the run that stopped holds its lock a little longer, and apt refuses until dpkg has finished.
            stand_ins.update({
                "apt-get": '[[ -e "$COMMAND_LOG.configured" ]] || { echo "E: dpkg was interrupted" >&2; exit 100; }\n'
                           'echo "apt-get $* [$(cat)]" >> "$COMMAND_LOG"',
                "dpkg": 'echo "dpkg $* [$(cat)]" >> "$COMMAND_LOG"\n'
                        '[[ $(grep -c ^dpkg "$COMMAND_LOG") -ge 3 ]] || exit 2; echo > "$COMMAND_LOG.configured"',
                "sleep": 'echo "sleep $*" >> "$COMMAND_LOG"'})
        for name, body in stand_ins.items():
            (self.bin / name).write_text(f"#!/bin/bash\n{body}\n")
            (self.bin / name).chmod(0o755)

    def run_shell(self, text):
        return subprocess.run(["/bin/bash", "-c", text], capture_output=True, text=True, timeout=20,
                              env={"PATH": str(self.bin), "COMMAND_LOG": str(self.log), "ACCOUNTS": str(self.root / "passwd")})

    def start_over(self):
        section = self.PAGE.read_text().split("\n### Start over after a stop\n")[1]
        block = relocated(re.search(r"^```bash\n(.*?)^```", section, re.MULTILINE | re.DOTALL)[1], self.root)
        # It removes folders, so nothing in it may name a place outside the temporary one.
        self.assertEqual([path for path in re.findall(r"(?<![\w./])/[\w./-]*", block)
                          if path not in ("/", "/dev/null") and not path.startswith(f"{self.root}/")], [])
        return self.run_shell(block)

    def preflight(self, installer):
        """The installer's own question whether the VM is fresh, with the paths that installer adds."""
        call = re.search(r"^controller_require_fresh_state.*$", (COMMON.parent / installer).read_text(), re.MULTILINE)[0]
        return self.run_shell(relocated(COMMON.read_text().split("\n# ssh reads the system's client configuration")[0]
                                        + f"\nlab_dir='/srv/my lab'\n{call}\n", self.root))

    def test_after_it_the_installer_takes_the_vm_for_a_fresh_one(self):
        for installer in INSTALLERS:
            with self.subTest(installer=installer):
                self.setUp()
                self.machine(installer)
                refused = self.preflight(installer)
                self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
                self.assertIn("Existing state:", refused.stdout)
                result = self.start_over()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout.splitlines()[-1], "Removed what the unfinished installation made. Run the installer again.")
                accepted = self.preflight(installer)
                self.assertEqual((accepted.returncode, accepted.stdout), (0, ""), accepted.stderr)
                self.assertEqual((self.root / "passwd").read_text(), "")
                commands = self.log.read_text().splitlines()
                self.assertEqual(commands[0], "systemctl disable --now semaphore")
                self.assertEqual([line for line in commands if not line.startswith("systemctl")],
                                 [*["dpkg --configure -a []", "sleep 10"] * 2, "dpkg --configure -a []",
                                  "apt-get -o DPkg::Lock::Timeout=600 purge -y postgresql-16 postgresql-common []"]
                                 if installer == "install-controller.sh" else [])

    def test_when_one_of_its_commands_fails_it_can_be_run_again(self):
        for installer in INSTALLERS:
            with self.subTest(installer=installer):
                self.setUp()
                self.machine(installer)
                (self.bin / "userdel").rename(self.bin / "works")
                (self.bin / "userdel").write_text("#!/bin/bash\necho 'userdel: user semaphore is currently used by process 1' >&2; exit 8\n")
                (self.bin / "userdel").chmod(0o755)
                stopped = self.start_over()
                self.assertEqual((stopped.returncode, stopped.stdout), (8, ""), stopped.stderr)
                (self.bin / "works").replace(self.bin / "userdel")
                again = self.start_over()
                self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
                accepted = self.preflight(installer)
                self.assertEqual((accepted.returncode, accepted.stdout), (0, ""), accepted.stderr)

    def test_an_installation_that_still_runs_keeps_everything(self):
        # The installer's refusal names this block, also to a reader who starts it beside a first boot.
        first_boot = (COMMON.parent / "first-boot.sh").read_text()
        self.assertIn('bash "$script_dir/$installer" --apply --editor "$admin"', first_boot)
        for command in ("bash controller/install-controller.sh --apply", "bash controller/install-controller-el9.sh --apply --expose https",
                        "bash /home/svc_ansible/ansible-semaphore-guide/controller/install-controller.sh --apply --editor ada"):
            with self.subTest(command=command):
                self.setUp()
                self.machine("install-controller.sh")
                self.processes.write_text(f"bash\n{command}\n")
                before = sorted(self.root.rglob("*"))
                result = self.start_over()
                self.assertEqual((result.returncode, result.stdout),
                                 (1, "An installation is still running here; nothing was removed. Wait until it has ended.\n"), result.stderr)
                self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_a_controller_that_is_installed_or_in_use_keeps_everything(self):
        for sign, content in ((".guide-project-seeded", ""), (".practice-project-seeded", ""), ("known_hosts", "a trusted key\n")):
            with self.subTest(sign=sign):
                self.setUp()
                self.machine("install-controller.sh")
                (self.root / "etc/semaphore" / sign).write_text(content)
                before = sorted(self.root.rglob("*"))
                result = self.start_over()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stdout, "This controller is installed or in use; nothing was removed.\n")
                self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_a_database_that_the_installer_did_not_make_is_kept(self):
        # Its refusal names this block too, on a VM that had PostgreSQL before and on a controller built by
        # hand, whose reader downloaded Semaphore into the home folder.
        by_hand = (ROOT / "docs" / "manual-controller-ubuntu.md").read_text()
        self.assertIn("~/.cache/ansible-semaphore-guide", by_hand)
        self.assertNotIn("/var/cache/ansible-semaphore-guide", by_hand)
        only_postgresql = ("etc/semaphore", "opt/ansible-venv", "var/lib/semaphore", "srv/my lab", "var/cache")
        for installer, missing in (*((installer, only_postgresql) for installer in INSTALLERS), ("install-controller.sh", ("var/cache",))):
            with self.subTest(installer=installer, missing=missing):
                self.setUp()
                self.machine(installer)
                for folder in missing:
                    shutil.rmtree(self.root / folder)
                before = sorted(self.root.rglob("*"))
                self.assertIn("Existing state:", self.preflight(installer).stdout)
                result = self.start_over()
                self.assertEqual((result.returncode, result.stdout),
                                 (1, "There is no unfinished installation of the guide here; nothing was removed.\n"), result.stderr)
                self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_the_installers_make_the_sign_of_an_installation_before_what_they_refuse_later(self):
        self.assertIn("\n  cache=/var/cache/ansible-semaphore-guide\n", COMMON.read_text().split("\ncontroller_fetch_semaphore() {")[1])
        for installer in INSTALLERS:
            steps = (COMMON.parent / installer).read_text().split("\ncontroller_download\n")[1]
            with self.subTest(installer=installer):
                self.assertTrue(steps.startswith("controller_install_runtime\n"), steps[:80])

    def test_the_pages_have_the_headings_that_the_messages_name(self):
        for script, page, heading in (("controller-common.sh", "stage-1-controller.md", "Start over after a stop"),
                                      ("first-boot.sh", "stage-1-controller.md", "Start over after a stop"),
                                      ("create-admin.py", "11-troubleshooting.md", "The admin password is lost")):
            with self.subTest(script=script):
                text = (COMMON.parent / script).read_text().replace('\\"', '"')
                self.assertIn(f'"{heading}"', text)
                self.assertIn(page, text)
                self.assertIn(heading, re.findall(r"(?m)^#+ (.*)$", (ROOT / "docs" / page).read_text()))


@unittest.skipUnless(shutil.which("systemctl"), "systemctl is not installed")
class ServiceUnitTests(unittest.TestCase):
    """Which units start Semaphore, asked of systemctl itself in a folder that stands in for /."""

    def starters(self, template):
        with tempfile.TemporaryDirectory() as root:
            units = Path(root, "etc", "systemd", "system")
            units.mkdir(parents=True)
            shutil.copy(COMMON.parent / "templates" / template, units / "semaphore.service")
            subprocess.run(["systemctl", f"--root={root}", "enable", "semaphore.service"], check=True, capture_output=True)
            return sorted(folder.name.removesuffix(".wants") for folder in units.glob("*.wants")
                          if (folder / "semaphore.service").is_symlink())

    def test_ubuntus_postgresql_unit_starts_semaphore_again(self):
        # Ubuntu's package stops that unit for an update, which stops Semaphore, and starts only the unit again.
        self.assertIn("\nRequires=postgresql@16-main.service\n", (COMMON.parent / "templates" / "semaphore.service").read_text())
        self.assertEqual(self.starters("semaphore.service"), ["multi-user.target", "postgresql@16-main.service"])

    def test_enterprise_linux_needs_no_second_starter(self):
        # Its package restarts postgresql.service, and a restart of a required unit restarts Semaphore too.
        self.assertIn("\nRequires=postgresql.service\n", (COMMON.parent / "templates" / "semaphore-el9.service").read_text())
        self.assertEqual(self.starters("semaphore-el9.service"), ["multi-user.target"])


class WordingTests(unittest.TestCase):
    """What the guide installs, seeds and runs is named after what it does, not as practice material."""

    # The names of releases before v1.12.0, which the update still has to recognize.
    EARLIER = ("Ansible Practice", "Practice target SSH", "Practice defaults", ".practice-project-seeded",
               "lab_practice_users", "playbooks/templates/practice.html.j2")

    def test_only_the_recorded_earlier_names_say_practice(self):
        root = COMMON.parent.parent
        checked = 0
        for folder, patterns in (("controller", ("*.py", "*.sh", "templates/*")), ("playbooks", ("**/*.yml", "**/*.j2")),
                                 ("onboard", ("**/*.sh", "**/*.yml", "**/*.yaml", "**/*.py"))):
            for pattern in patterns:
                for path in sorted((root / folder).glob(pattern)):
                    text = path.read_text()
                    for name in self.EARLIER:
                        text = text.replace(name, "")
                    checked += 1
                    with self.subTest(file=str(path.relative_to(root))):
                        self.assertNotRegex(text, r"(?i)practice")
        self.assertGreater(checked, 40)

    def test_the_installer_names_the_administrator_the_key_and_the_certificate_plainly(self):
        folder = COMMON.parent
        self.assertIn('"--login", "admin", "--name", "Ansible Admin",', (folder / "create-admin.py").read_text())
        self.assertIn("-C ansible-automation -f /etc/semaphore/svc_ansible", COMMON.read_text())
        self.assertIn("-subj '/CN=Semaphore controller'", (folder / "expose-semaphore.sh").read_text())
        for unit in ("semaphore.service", "semaphore-el9.service"):
            self.assertIn("Description=Semaphore UI for Ansible", (folder / "templates" / unit).read_text())


class SharedDownloadTests(unittest.TestCase):
    def test_checksum_mismatch_deletes_download_before_extracting(self):
        # All commands that could touch /var/cache are replaced. The real
        # pipeline and failure branch execute, including their command ordering.
        body = '''
set -euo pipefail
source "$1"
install() { printf 'CACHE_CREATED\\n'; }
curl() { printf 'DOWNLOAD_REQUESTED\\n'; }
sha256sum() { cat >/dev/null; return 1; }
rm() { printf 'REMOVED %s\\n' "$*"; }
tar() { printf 'UNSAFE_EXTRACTION\\n'; return 99; }
controller_download
printf 'UNSAFE_CONTINUATION\\n'
'''
        result = subprocess.run(["/bin/bash", "-c", body, "controller-test", str(COMMON)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("DOWNLOAD_REQUESTED", result.stdout)
        self.assertIn("REMOVED -f -- /var/cache/ansible-semaphore-guide/", result.stdout)
        self.assertIn("SHA-256 mismatch", result.stdout)
        self.assertNotIn("UNSAFE", result.stdout)


class SharedPackageTests(unittest.TestCase):
    """Ubuntu package steps with apt-get and sleep simulated; nothing is installed."""

    def run_common(self, body, *arguments, common=COMMON):
        return subprocess.run(["/bin/bash", "-c", 'set -euo pipefail; source "$1"; shift; ' + body,
                               "controller-test", str(common), *arguments],
                              capture_output=True, text=True, timeout=20)

    def apt_update(self, failures):
        body = '''
failures=$1 calls=0
apt-get() { printf 'APT %s\\n' "$*"; (( ++calls > failures )); }
sleep() { printf 'SLEEP %s\\n' "$*"; }
controller_apt_update
printf 'CONTINUED\\n'
'''
        return self.run_common(body, str(failures))

    def test_apt_update_is_retried_while_another_apt_process_holds_its_lock(self):
        result = self.apt_update(failures=2)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines.count("APT update"), 3)
        self.assertEqual(lines.count("SLEEP 10"), 2)
        self.assertIn("another apt process may hold its lock", result.stdout)
        self.assertEqual(lines[-1], "CONTINUED")

    def test_apt_update_gives_up_after_thirty_attempts(self):
        result = self.apt_update(failures=1000)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines.count("APT update"), 30)
        self.assertEqual(lines.count("SLEEP 10"), 29)
        self.assertIn("failed 30 times", result.stdout)
        self.assertNotIn("CONTINUED", result.stdout)

    def test_failed_postgresql_install_removes_the_new_runtime_unless_it_created_state(self):
        body = '''
apt_status=$1
apt-get() { printf 'APT %s\\n' "$*"; return "$apt_status"; }
controller_apt_install_postgresql
printf 'CONTINUED\\n'
'''
        for apt_status, state in ((0, None), (100, None), (100, "etc/postgresql"), (100, "var/lib/postgresql")):
            with self.subTest(apt_status=apt_status, state=state), tempfile.TemporaryDirectory() as directory:
                # Only the paths move into the test folder; the function's logic runs unchanged.
                root = Path(directory)
                text = COMMON.read_text()
                for path in ("/etc/postgresql", "/var/lib/postgresql", "/opt/ansible-venv"):
                    text = text.replace(path, directory + path)
                common = root / "controller-common.sh"
                common.write_text(text)
                runtime = root / "opt" / "ansible-venv"
                (runtime / "bin").mkdir(parents=True)
                if state:
                    (root / state).mkdir(parents=True)
                result = self.run_common(body, str(apt_status), common=common)
                self.assertIn("APT -o DPkg::Lock::Timeout=600 install -y postgresql-16", result.stdout)
                if apt_status == 0:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("CONTINUED", result.stdout)
                    self.assertTrue(runtime.is_dir())
                    continue
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertNotIn("CONTINUED", result.stdout)
                self.assertIn("Installing PostgreSQL 16 failed", result.stdout)
                if state:
                    # A rerun is refused anyway, so the runtime stays until the reader starts over.
                    self.assertTrue(runtime.is_dir())
                    self.assertIn('refuses to run again as it is', result.stdout)
                    self.assertIn('docs/stage-1-controller.md, "Start over after a stop"', result.stdout)
                else:
                    self.assertFalse(runtime.exists())
                    self.assertIn("rerun --apply", result.stdout)

    def test_ubuntu_installer_apt_get_waits_for_the_dpkg_lock(self):
        # apt-get gives up at once on a held dpkg lock unless DPkg::Lock::Timeout is set,
        # and apt-get update takes another lock, so only the retrying helper runs it.
        invocations = []
        for script in ("install-controller.sh", "controller-common.sh"):
            for line in (ROOT / "controller" / script).read_text().splitlines():
                command = line.strip().removeprefix("if ")
                if command.startswith("apt-get "):
                    invocations.append(command)
        self.assertEqual(len(invocations), 4, invocations)
        for command in invocations:
            with self.subTest(command=command):
                if command.startswith("apt-get update"):
                    self.assertEqual(command, "apt-get update; then return; fi")
                else:
                    self.assertTrue(command.startswith("apt-get -o DPkg::Lock::Timeout=600 install -y "))


class SharedFinishTests(unittest.TestCase):
    """The optional exposure step, with expose-semaphore.sh and the readiness check simulated."""

    def finish(self, expose="", address="", expose_status=0, check_status=0):
        with tempfile.TemporaryDirectory() as directory:
            scripts = Path(directory) / "scripts"
            scripts.mkdir()
            calls = Path(directory) / "calls"
            (scripts / "expose-semaphore.sh").write_text(
                'printf "EXPOSE %s\\n" "$*" >> "$CALL_LOG"\nexit "$EXPOSE_STATUS"\n')
            body = '''
script_dir=$1 expose=$2 expose_address=$3 lab_dir=/opt/ansible-lab editor=labeditor
python3.12() { printf 'CHECK %s\\n' "$*" >> "$CALL_LOG"; return "$CHECK_STATUS"; }
controller_finish
printf 'FINISHED\\n'
'''
            result = subprocess.run(["/bin/bash", "-c", 'set -euo pipefail; source "$1"; shift; ' + body,
                                     "controller-test", str(COMMON), str(scripts), expose, address],
                                    env={**os.environ, "CALL_LOG": str(calls), "EXPOSE_STATUS": str(expose_status),
                                         "CHECK_STATUS": str(check_status)},
                                    capture_output=True, text=True, timeout=10)
            return result, calls.read_text().splitlines() if calls.exists() else [], str(scripts)

    def test_exposure_gets_the_address_and_the_readiness_check(self):
        for expose, address, arguments in (("https", "controller.example.test",
                                            "--mode https --address controller.example.test"),
                                           ("http", "", "--mode http")):
            with self.subTest(expose=expose, address=address):
                result, calls, scripts = self.finish(expose, address)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls, [f"EXPOSE {arguments}", f"CHECK {scripts}/check-controller.py"])
                self.assertIn("Controller installed and seeded.", result.stdout)
                self.assertNotIn("failed", result.stdout)
                self.assertIn("FINISHED", result.stdout)

    def test_without_expose_nothing_is_published(self):
        result, calls, _scripts = self.finish()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, [])
        self.assertIn("Controller installed and seeded.", result.stdout)

    def test_failed_exposure_ends_with_next_steps_and_only_the_exposure_command(self):
        for expose_status, check_status, expected_calls in ((100, 0, 1), (0, 1, 2)):
            with self.subTest(expose_status=expose_status, check_status=check_status):
                result, calls, scripts = self.finish("https", "controller.example.test",
                                                     expose_status, check_status)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(len(calls), expected_calls)
                self.assertNotIn("FINISHED", result.stdout)
                # The next steps still print, and the last lines name the one step to repeat.
                self.assertIn("Controller installed and seeded.", result.stdout)
                self.assertIn("Automation public key: /etc/semaphore/svc_ansible.pub", result.stdout)
                self.assertIn("Only the --expose https step failed. Do not run the installer again",
                              result.stdout)
                self.assertEqual(result.stdout.splitlines()[-2:], [
                    f"  sudo bash {scripts}/expose-semaphore.sh --mode https --address controller.example.test",
                    f"  sudo python3.12 {scripts}/check-controller.py"])


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class SharedLabTests(unittest.TestCase):
    def populate(self, directory, family="deb", readable=True):
        lab = Path(directory) / "lab"
        # Only files in this disposable lab are created. Service-account changes,
        # private-key creation, SELinux relabeling and API calls are simulated.
        # Git and the file copying/modes execute normally as the test runner.
        body = '''
set -euo pipefail
umask 077
source "$1"
repo_dir=$2; script_dir=$repo_dir/scripts; lab_dir=$3
controller_family=$4; SERVICE_READABLE=$5; editor=labeditor
ssh-keygen() { :; }
chmod() {
  case "${*: -1}" in
    /etc/semaphore/svc_ansible|/etc/semaphore/svc_ansible.pub) ;;
    "$lab_dir"|"$lab_dir"/*) command chmod "$@" ;;
    *) echo 'Unexpected chmod outside the test lab' >&2; return 99 ;;
  esac
}
install() {
  local arguments=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -o|-g) shift 2 ;;
      *) arguments+=("$1"); shift ;;
    esac
  done
  case "${arguments[-1]}" in
    "$lab_dir"|"$lab_dir"/*) command install "${arguments[@]}" ;;
    *) echo 'Unexpected install outside the test lab' >&2; return 99 ;;
  esac
}
chown() { :; }
runuser() {
  if [[ "$2" == semaphore && "$SERVICE_READABLE" == no ]]; then return 1; fi
  shift 3
  "$@"
}
restorecon() { printf 'SELINUX_RELABELED\\n'; }
python3.12() {
  [[ "$1" == "$script_dir/seed-semaphore.py" ]] || return 99
  printf 'API_SEED_CALLED\\n'
  printf 'ARG=%s\\n' "$@"
}
controller_seed_lab
'''
        result = subprocess.run(["/bin/bash", "-c", body, "controller-test", str(COMMON),
                                 str(ROOT), str(lab), family, "yes" if readable else "no"],
                                env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1",
                                     "GIT_CONFIG_GLOBAL": "/dev/null"},
                                capture_output=True, text=True, timeout=20)
        return result, lab

    def test_both_families_populate_readable_local_repository_and_empty_inventory(self):
        for family in ("deb", "el"):
            with self.subTest(family=family), tempfile.TemporaryDirectory() as directory:
                result, lab = self.populate(directory, family)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("API_SEED_CALLED", result.stdout)
                self.assertIn(f"ARG={lab}", result.stdout)
                self.assertEqual("SELINUX_RELABELED" in result.stdout, family == "el")
                inventory = (lab / "inventories" / "lab.ini").read_text()
                active_lines = [line for line in inventory.splitlines() if line and not line.startswith("#")]
                self.assertEqual(active_lines, ["[ubuntu]", "[enterprise_linux]", "[lab:children]",
                                                "ubuntu", "enterprise_linux", "[lab:vars]",
                                                "ansible_user=svc_ansible",
                                                "ansible_python_interpreter=/usr/bin/python3"])
                for relative in ("ansible.cfg", "playbooks/stig/audit.yml", "playbooks/stig/apply.yml",
                                 "playbooks/tasks/stig_scan.yml", "scripts/summarize_xccdf.py"):
                    self.assertEqual((lab / relative).read_bytes(), (ROOT / relative).read_bytes())
                self.assertTrue((lab / "playbooks/callback_plugins/__pycache__").is_dir())
                for path in [lab, *lab.rglob("*")]:
                    with self.subTest(path=path.relative_to(lab)):
                        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o2750 if path.is_dir() else 0o640)
                tracked = subprocess.run(["git", "-C", str(lab), "ls-files"],
                                         capture_output=True, text=True, check=True).stdout.splitlines()
                self.assertIn("scripts/summarize_xccdf.py", tracked)
                self.assertNotIn("inventories/lab.ini", tracked)
                ignored = subprocess.run(["git", "-C", str(lab), "check-ignore", "inventories/lab.ini",
                                          "host_vars/target.yml", "group_vars/lab.yml"],
                                         capture_output=True, text=True, check=True).stdout.splitlines()
                self.assertEqual(ignored, ["inventories/lab.ini", "host_vars/target.yml", "group_vars/lab.yml"])

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-core is not installed")
    def test_an_administrators_run_under_umask_077_leaves_pythons_folder_open_to_the_service(self):
        # Ansible ends every job of an account that may not list a folder below its plugins.
        with tempfile.TemporaryDirectory() as directory:
            result, lab = self.populate(directory)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            (lab / "inventories/lab.ini").write_text("[lab]\nhere ansible_connection=local\n")
            (lab / "playbooks/site/mine.yml").write_text("- hosts: lab\n  gather_facts: false\n  tasks: []\n")
            environment = {name: value for name, value in os.environ.items() if name != "PYTHONDONTWRITEBYTECODE"}
            folder = lab / "playbooks/callback_plugins/__pycache__"
            for made_beforehand in (True, False):
                with self.subTest(made_beforehand=made_beforehand):
                    if not made_beforehand:
                        shutil.rmtree(folder)
                    subprocess.run(["bash", "-c", "umask 077; ansible-playbook playbooks/site/mine.yml --limit lab"],
                                   cwd=lab, env={**environment, "HOME": directory}, capture_output=True, check=True, timeout=60)
                    self.assertEqual(len(list(folder.iterdir())), 1)
                    self.assertEqual(folder.stat().st_mode & 0o050 == 0o050, made_beforehand)

    def test_unreadable_inventory_refuses_api_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.populate(directory, readable=False)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("cannot read", result.stdout)
            self.assertIn("Nothing was seeded", result.stdout)
            self.assertNotIn("API_SEED_CALLED", result.stdout)


if __name__ == "__main__":
    unittest.main()
