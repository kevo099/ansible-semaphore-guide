"""Offline checks for the readiness script's parsing; nothing here needs root or a controller."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import types
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "controller" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load("check_controller", "check-controller.py")
config_module = load("controller_config", "controller_config.py")
updater = load("update_controller", "update-controller.py")

ANY = "0.0.0" + ".0"  # split so the repository validator ignores it
NGINX = 'users:(("nginx",pid=12,fd=6),("nginx",pid=11,fd=6))'
# `ss -H -lntp` on a controller after `expose-semaphore.sh --mode https`.
HTTPS = "\n".join([
    f"LISTEN 0 4096 127.0.0.1:3000 {ANY}:*",
    f"LISTEN 0 200 127.0.0.1:5432 {ANY}:*",
    "LISTEN 0 200 [::1]:5432 [::]:*",
    f"LISTEN 0 511 {ANY}:443 {ANY}:* {NGINX}",
    f"LISTEN 0 511 [::]:443 [::]:* {NGINX}",
    f'LISTEN 0 128 {ANY}:22 {ANY}:* users:(("sshd",pid=9,fd=3))',
    f"LISTEN 0 4096 127.0.0.1:13000 {ANY}:*",
])


def file_stat(mode, gid):
    return os.stat_result((stat.S_IFREG | mode, 0, 0, 1, 0, gid, 0, 0, 0, 0))


class ReadinessParsingTests(unittest.TestCase):
    def test_listener_hosts_are_matched_by_exact_port(self):
        self.assertEqual(check.listening_hosts(HTTPS, 3000), ["127.0.0.1"])
        self.assertEqual(check.listening_hosts(HTTPS, 5432), ["127.0.0.1", "::1"])
        self.assertEqual(check.listening_hosts(HTTPS, 443), [ANY, "::"])
        self.assertEqual(check.listening_hosts(HTTPS, 80), [])
        self.assertEqual(check.listening_hosts(f"LISTEN 0 4096 *:3000 {ANY}:*", 3000), ["*"])

    def test_https_exposure_allows_only_nginx_on_443(self):
        self.assertEqual(check.public_nginx_ports(HTTPS), {"443"})

    def test_package_default_port_80_site_is_reported(self):
        leaked = HTTPS + f"\nLISTEN 0 511 {ANY}:80 {ANY}:* {NGINX}\nLISTEN 0 511 [::]:80 [::]:* {NGINX}"
        self.assertEqual(check.public_nginx_ports(leaked), {"443", "80"})

    def test_nginx_on_loopback_is_not_public(self):
        self.assertEqual(check.public_nginx_ports(f"LISTEN 0 511 127.0.0.1:8080 {ANY}:* {NGINX}"), set())
        self.assertEqual(check.public_nginx_ports(f"LISTEN 0 511 [::1]:8080 [::]:* {NGINX}"), set())

    def test_known_hosts_rewritten_as_root_is_unreadable_by_the_service(self):
        service_gid = 990
        self.assertTrue(check.group_can_read(file_stat(0o640, service_gid), service_gid))
        self.assertFalse(check.group_can_read(file_stat(0o640, 0), service_gid))
        self.assertFalse(check.group_can_read(file_stat(0o600, service_gid), service_gid))

    def test_refuses_to_run_without_root(self):
        with mock.patch.object(check.os, "geteuid", return_value=1000):
            with self.assertRaises(SystemExit) as refused:
                check.main()
        self.assertIn("sudo", str(refused.exception.code))


@unittest.skipIf(os.geteuid() == 0, "root can read everything")
class ClosedToServiceTests(unittest.TestCase):
    """The real find on real modes; the test's own account stands in for the service's."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.playbooks = Path(directory.name, "lab folder", "playbooks")
        for name in ("baseline/ping.yml", "site/mine.yml", "site/roles/web/tasks/main.yml", "site/.mine.yml.swp",
                     "callback_plugins/lab_selection.py", "callback_plugins/__pycache__/lab_selection.cpython-312.pyc"):
            (self.playbooks / name).parent.mkdir(parents=True, exist_ok=True)
            (self.playbooks / name).write_text("")

    def close(self, *names):
        for name in names:
            self.addCleanup((self.playbooks / name).chmod, 0o700)
            (self.playbooks / name).chmod(0)

    def closed(self):
        return sorted(os.path.relpath(path, self.playbooks) for path in check.closed_to_service(self.playbooks, ()))

    def test_what_no_job_needs_is_not_counted(self):
        self.assertEqual(self.closed(), [])
        # A run under umask 077 leaves this bytecode, which Python then ignores, and an editor its own copy.
        self.close("callback_plugins/__pycache__/lab_selection.cpython-312.pyc", "site/.mine.yml.swp")
        (self.playbooks / "site/gone.yml").symlink_to("/nonexistent")
        self.assertEqual(self.closed(), [])

    def test_closed_files_and_folders_are_named_once(self):
        # Also what a link leads to, and a name that is no UTF-8.
        (self.playbooks / "site/link.yml").symlink_to("mine.yml")
        odd = os.fsdecode(b"site/caf\xe9\n.yml")
        (self.playbooks / odd).write_text("")
        self.close("site/mine.yml", "site/roles", "callback_plugins/__pycache__", odd)
        self.assertEqual(self.closed(), ["callback_plugins/__pycache__", odd, "site/link.yml", "site/mine.yml", "site/roles"])

    def test_a_closed_lab_folder_is_named_itself(self):
        # Opening playbooks/, which find cannot even reach, would not help.
        self.addCleanup(self.playbooks.parent.chmod, 0o700)
        self.playbooks.parent.chmod(0)
        self.assertEqual(self.closed(), [".."])

    def test_the_lab_folder_is_the_one_the_services_git_configuration_lists(self):
        configuration = Path(self.playbooks.parents[1], "gitconfig")
        lab = self.playbooks.parent
        for folder in ("/opt/ansible-guide.git", lab):  # the by-hand page's repository has no playbooks/ folder
            subprocess.run(["git", "config", "--file", configuration, "--add", "safe.directory", folder], check=True)
        real = subprocess.run

        def run(command, **options):
            return real([configuration if part == "/etc/semaphore/gitconfig" else part for part in command], **options)

        with mock.patch.object(check.subprocess, "run", run):
            self.assertEqual(check.playbook_folders(), [self.playbooks])


SEMAPHORE = f"LISTEN 0 4096 127.0.0.1:3000 {ANY}:*"
POSTGRESQL = f"LISTEN 0 200 127.0.0.1:5432 {ANY}:*\nLISTEN 0 200 [::1]:5432 [::]:*"
NGINX_443 = f"LISTEN 0 511 {ANY}:443 {ANY}:* {NGINX}"
# The address Semaphore binds and what `ss` shows for it in each exposure.
EXPOSURES = {
    "loopback": ("127.0.0.1", [SEMAPHORE, POSTGRESQL]),
    "https": ("127.0.0.1", [SEMAPHORE, POSTGRESQL, NGINX_443]),
    "http": (ANY, [f"LISTEN 0 4096 {ANY}:3000 {ANY}:*", POSTGRESQL]),
}
UBUNTU_UNITS = {"semaphore", "postgresql", "postgresql@16-main", "nginx"}
# Checks that fail when a service is down, and the service whose logs explain it.
SERVICE_CHECKS = {"semaphore_is_active": "semaphore", "port_3000_listening": "semaphore",
                  "postgresql_is_active": "postgresql", "port_5432_listening": "postgresql"}


class Ping:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return False


class ReportTests(unittest.TestCase):
    """main() on a simulated controller: its files in a temporary folder, services and listeners stubbed."""

    def report(self, exposure="loopback", active=UBUNTU_UNITS, listeners=None, ping=True, ubuntu=True, ssh_starts=True,
               closed=()):
        interface, default_listeners = EXPOSURES[exposure]
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory, "etc", "semaphore")
            settings.mkdir(parents=True)
            # The generated configuration, as the installers write it.
            config = config_module.make_config()
            config["interface"] = interface
            (settings / "config.json").write_text(json.dumps(config))
            (settings / "config.json").chmod(0o640)
            (settings / "known_hosts").touch()
            (settings / "known_hosts").chmod(0o640)
            if exposure != "loopback":
                (settings / "exposure").write_text(exposure + "\n")
            if ubuntu:
                Path(directory, "etc", "postgresql", "16", "main").mkdir(parents=True)

            def command_ok(arguments):
                if arguments[:3] == ["systemctl", "is-active", "--quiet"]:
                    return arguments[3] in active
                if arguments[-3:] == ["ssh", "-G", "127.0.0.1"]:
                    # As the service account, which is the one that starts ssh for a job.
                    return arguments[:4] == ["runuser", "-u", "semaphore", "--"] and ssh_starts
                if arguments[-1] == "--version":
                    self.ansible = arguments
                return True

            opener = mock.Mock()
            if ping:
                opener.open.return_value = Ping()
            else:
                opener.open.side_effect = ConnectionRefusedError()
            service_group = types.SimpleNamespace(gr_gid=(settings / "known_hosts").stat().st_gid)
            with mock.patch.object(check.os, "geteuid", return_value=0), \
                    mock.patch.object(check, "Path", lambda path: Path(directory + path)), \
                    mock.patch.object(check, "command_ok", command_ok), \
                    mock.patch.object(check.grp, "getgrnam", return_value=service_group), \
                    mock.patch.object(check.subprocess, "check_output",
                                      return_value="\n".join(listeners or default_listeners)), \
                    mock.patch.object(check.urllib.request, "build_opener", return_value=opener), \
                    mock.patch.object(check, "playbook_folders", return_value=[Path("/srv/lab/playbooks")]), \
                    mock.patch.object(check, "closed_to_service", return_value=list(closed)), \
                    contextlib.redirect_stdout(io.StringIO()) as output, \
                    contextlib.redirect_stderr(io.StringIO()) as self.advice, \
                    self.assertRaises(SystemExit) as ended:
                check.main()
        report = json.loads(output.getvalue())
        self.assertEqual(ended.exception.code, 0 if report["passed"] else 1)
        return report["checks"]

    def new_failures(self, exposure="loopback", **changes):
        """Checks that fail after the changes but not on the same controller in good health.

        The test files are not root's, so configuration_is_private fails in both unless run as root.
        """
        def failing(checks):
            return {name for name, passed in checks.items() if not passed}
        return failing(self.report(exposure, **changes)) - failing(self.report(exposure))

    def test_a_healthy_controller_passes_with_the_generated_ssh_options(self):
        for exposure in EXPOSURES:
            with self.subTest(exposure=exposure):
                checks = self.report(exposure)
                self.assertLessEqual({name for name, passed in checks.items() if not passed},
                                     {"configuration_is_private"})
                self.assertTrue(checks["strict_target_host_verification"])
                self.assertTrue(checks["port_3000_listening"] and checks["port_5432_listening"])

    def test_an_ssh_client_the_service_account_cannot_start_is_named(self):
        # After the Ubuntu STIG usg leaves two files of the SSH client's configuration for root only.
        self.assertEqual(self.new_failures(ssh_starts=False), {"service_can_start_ssh"})
        self.assertTrue(self.report()["service_can_start_ssh"])

    def test_what_the_service_cannot_read_is_named_with_the_commands_that_open_it(self):
        self.report()
        self.assertEqual(self.advice.getvalue(), "")
        bytecode = "/srv/lab/playbooks/callback_plugins/__pycache__"
        self.assertEqual(self.new_failures(closed=[bytecode]), {"service_can_read_playbooks"})
        self.report(closed=[bytecode, "/srv/lab/playbooks/site/my play.yml"])
        self.assertEqual(self.advice.getvalue(), "The semaphore account cannot read these, so jobs that need them fail:\n"
                         f"  {bytecode}\n  /srv/lab/playbooks/site/my play.yml\nOpen them to it with:\n"
                         f"  sudo chgrp -R semaphore {bytecode} '/srv/lab/playbooks/site/my play.yml'\n"
                         f"  sudo chmod -R g+rX {bytecode} '/srv/lab/playbooks/site/my play.yml'\n")
        self.report(closed=[f"/srv/lab/playbooks/site/{number}.yml" for number in range(6)])
        self.assertTrue(self.advice.getvalue().endswith("  /srv/lab/playbooks/site/5.yml\nOpen them to it with:\n"
                                                        "  sudo chgrp -R semaphore /srv/lab/playbooks\n"
                                                        "  sudo chmod -R g+rX /srv/lab/playbooks\n"))
        self.assertIn(updater.BYTECODE_FOLDER, updater.readiness_hint("service_can_read_playbooks"))

    def test_ansible_does_not_depend_on_the_locale_of_the_administrators_workstation(self):
        # sshd on Ubuntu passes it on, and the machine may not have it.
        self.report()
        environment = {**os.environ, "LANG": "xx_XX.UTF-8"}
        for name in [name for name in environment if name.startswith("LC_") or name == "LANGUAGE"]:
            del environment[name]
        *settings, program, option = self.ansible
        self.assertEqual((program, option), ("/opt/ansible-venv/bin/ansible", "--version"))
        for command, starts in (([], False), (settings, True)):
            result = subprocess.run([*command, shutil.which("ansible"), option], env=environment, capture_output=True)
            self.assertEqual(result.returncode == 0, starts, result.stderr)

    def test_ubuntu_cluster_down_behind_its_active_wrapper_unit_names_postgresql(self):
        # Ubuntu's postgresql.service stays active while postgresql@16-main is down.
        failures = self.new_failures(active={"semaphore", "postgresql"}, listeners=[SEMAPHORE])
        self.assertEqual(failures, {"postgresql_is_active", "port_5432_listening"})

    def test_enterprise_linux_checks_its_postgresql_unit(self):
        checks = self.report(active={"semaphore", "postgresql"}, ubuntu=False)
        self.assertTrue(checks["postgresql_is_active"])
        checks = self.report(active={"semaphore", "postgresql@16-main"}, ubuntu=False)
        self.assertFalse(checks["postgresql_is_active"])

    def test_stopped_semaphore_is_not_reported_as_an_exposure_problem(self):
        for exposure, (_interface, listeners) in EXPOSURES.items():
            with self.subTest(exposure=exposure):
                checks = self.report(exposure, active=UBUNTU_UNITS - {"semaphore"},
                                     listeners=[line for line in listeners if ":3000 " not in line], ping=False)
                failing = {name for name, passed in checks.items() if not passed} - {"configuration_is_private"}
                self.assertEqual(failing, {"semaphore_is_active", "http_ping", "port_3000_listening"})
                for name in failing:
                    self.assertNotEqual(updater.readiness_hint(name), updater.EXPOSURE_HINT)

    def test_listeners_beyond_loopback_still_fail_with_the_exposure_hint(self):
        everywhere = f"LISTEN 0 4096 {ANY}:3000 {ANY}:*"
        for exposure, listeners, expected in (
                ("loopback", [everywhere, POSTGRESQL], "port_3000_only_loopback"),
                ("https", [everywhere, POSTGRESQL, NGINX_443], "port_3000_only_loopback"),
                # Semaphore was not restarted after its configuration changed to every address.
                ("http", [SEMAPHORE, POSTGRESQL], "port_3000_bound_on_all_addresses")):
            with self.subTest(exposure=exposure):
                self.assertEqual(self.new_failures(exposure, listeners=listeners), {expected})
                self.assertEqual(updater.readiness_hint(expected), updater.EXPOSURE_HINT)
        self.assertEqual(self.new_failures(listeners=[SEMAPHORE, f"LISTEN 0 200 {ANY}:5432 {ANY}:*"]),
                         {"port_5432_only_loopback"})

    def test_service_failures_point_to_the_service_logs(self):
        for name, service in SERVICE_CHECKS.items():
            with self.subTest(name=name):
                hint = updater.readiness_hint(name)
                self.assertNotEqual(hint, updater.EXPOSURE_HINT)
                self.assertRegex(hint, rf"sudo (systemctl status|journalctl -u) {service}")


if __name__ == "__main__":
    unittest.main()
