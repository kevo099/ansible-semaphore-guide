"""Offline runs of controller/update-runtime.sh on a temporary controller; no package index, service or root."""

import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
PINS = (ROOT / "requirements-controller.txt").read_text()
# What a controller installed from v1.1.0 or v1.2.0 holds: four packages older than the pins.
OLD_FREEZE = textwrap.dedent("""\
    ansible-core==2.20.8
    cffi==2.1.1
    cryptography==50.0.1
    Jinja2==3.1.6
    MarkupSafe==3.0.2
    packaging==26.3
    pycparser==2.23
    PyYAML==6.0.3
    resolvelib==1.2.1
    """)
CURRENT_FREEZE = "".join(line + "\n" for line in PINS.splitlines() if line and not line.startswith("#"))
PINNED = dict(line.split("==") for line in CURRENT_FREEZE.splitlines())
CORE = PINNED["ansible-core"]
OLD_ARGS = "-o UserKnownHostsFile=/etc/semaphore/known_hosts -o StrictHostKeyChecking=yes"
REUSE = "-o ControlMaster=auto -o ControlPersist=60s "
ALIVE = "-o ServerAliveInterval=15 -o ServerAliveCountMax=8 "
OLD_SEMAPHORE = "2.19.12"
CLUSTER = "postgresql@16-main.service"
SEMAPHORE = next(line for line in (ROOT / "controller" / "controller-common.sh").read_text().splitlines()
                 if line.startswith("semaphore_version=")).partition("=")[2]

MOCK_PIP = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

state, log = Path(os.environ["MOCK_FREEZE"]), Path(os.environ["MOCK_LOG"])
args = [a for a in sys.argv[1:] if a != "--disable-pip-version-check"]
with log.open("a") as stream:
    stream.write(json.dumps(["pip", *args, f"umask={os.umask(0):03o}"]) + "\n")


def read(path):
    found = {}
    for line in Path(path).read_text().splitlines():
        line = line.split("#")[0].strip()
        if "==" in line:
            name, version = line.split("==")
            found[name.lower()] = (name, version)
    return found


if args[0] == "freeze":
    sys.stdout.write(state.read_text())
elif args[0] == "install":
    counter = Path(str(log) + ".installs")
    count = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(count))
    if str(count) in os.environ.get("MOCK_PIP_FAILS", "").split(","):
        sys.exit(1)
    have = read(state)
    have.update(read(args[args.index("--requirement") + 1]))
    if os.environ.get("MOCK_PIP_KEEPS"):
        have[os.environ["MOCK_PIP_KEEPS"].lower()] = (os.environ["MOCK_PIP_KEEPS"], "0")
    state.write_text("".join(f"{name}=={version}\n" for name, version in have.values()))
'''

MOCK_COMMAND = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

name, args = Path(sys.argv[0]).name, sys.argv[1:]
with open(os.environ["MOCK_LOG"], "a") as stream:
    stream.write(json.dumps([name, *args]) + "\n")
if name == "id":
    print(os.environ.get("MOCK_UID", "0"))
elif name == "pgrep":
    sys.exit(0 if os.environ.get("MOCK_TASK_RUNNING") else 1)
elif name == "systemctl" and args[0] == "is-active":
    sys.exit(3 if os.environ.get("MOCK_SEMAPHORE_STOPPED") else 0)
elif name == "systemctl" and args[0] == "is-enabled":
    sys.exit(1 if os.environ.get("MOCK_SEMAPHORE_DISABLED") else 0)
elif name == "systemctl" and args[0] == "show":
    # semaphore.service as Ubuntu's installer made it, unless the test names another PostgreSQL unit.
    cluster, wants = os.environ.get("MOCK_REQUIRES", "postgresql@16-main.service"), Path(os.environ["MOCK_LOG"] + ".wants")
    print({"--property=Requires": f"system.slice {cluster} sysinit.target",
           "--property=WantedBy": f"multi-user.target{' ' + cluster if wants.exists() else ''}"}[args[1]])
elif name == "systemctl" and args[0] == "add-wants":
    Path(os.environ["MOCK_LOG"] + ".wants").touch()
elif name == "runuser":
    # runuser -u ACCOUNT -- PROGRAM ARGUMENTS..; the program saves, restores or prepares the database.
    program = Path(args[3]).name
    if program == os.environ.get("MOCK_RUNUSER_FAILS"):
        sys.exit(1)
    if program == "pg_dump":
        sys.stdout.write("the database as it was")
    elif program == "pg_restore":
        Path(os.environ["MOCK_LOG"] + ".restored").write_text(sys.stdin.read())
elif name == "curl":
    # The new release answers unless the test says it does not; the earlier one always does.
    running = Path(os.environ["MOCK_SEMAPHORE"]).read_text()
    sys.exit(7 if os.environ.get("MOCK_NEW_RELEASE_SILENT") and "earlier" not in running else 0)
elif name == "python3.12":
    failed = int(os.environ.get("MOCK_READINESS", "0"))
    print(json.dumps({"passed": not failed, "checks": {"http_ping": True, "ansible_is_available": not failed}}))
    sys.exit(failed)
'''

# The disk is full for the file that the test names: what was at its place is gone, as with the real install.
MOCK_INSTALL = r'''#!/bin/bash
if [[ -n ${MOCK_NO_SPACE_FOR:-} && "$*" == *"$MOCK_NO_SPACE_FOR"* ]]; then
  : > "${!#}"; echo "install: error writing '${!#}': No space left on device" >&2; exit 1
fi
exec REAL_INSTALL "$@"
'''.replace("REAL_INSTALL", shutil.which("install") or "install")


class UpdateRuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.venv = self.work / "ansible-venv"
        (self.venv / "bin").mkdir(parents=True)
        pip = self.venv / "bin" / "pip"
        pip.write_text(MOCK_PIP)
        pip.chmod(0o755)
        self.freeze = self.work / "freeze.txt"
        self.freeze.write_text(OLD_FREEZE)
        self.etc = self.work / "etc-semaphore"
        self.etc.mkdir()
        self.config = self.etc / "config.json"
        self.write_config(OLD_ARGS)
        self.saved = self.work / "saved"
        self.log = self.work / "commands.jsonl"
        self.log.touch()
        self.wants = Path(str(self.log) + ".wants")
        self.semaphore = self.work / "semaphore"
        self.cache = self.work / "cache"
        self.install_semaphore(OLD_SEMAPHORE)
        self.bin = self.work / "bin"
        self.bin.mkdir()
        for name in ("id", "pgrep", "systemctl", "chown", "curl", "sleep", "runuser", "restorecon", "python3.12"):
            (self.bin / name).write_text(MOCK_COMMAND)
            (self.bin / name).chmod(0o755)
        (self.bin / "install").write_text(MOCK_INSTALL)
        (self.bin / "install").chmod(0o755)
        # Only the filesystem locations are relocated; the script's own logic runs.
        self.repo = self.work / "guide"
        (self.repo / "controller").mkdir(parents=True)
        (self.repo / "requirements-controller.txt").write_text(PINS)
        # The download itself is tested with the installers; here it always gives the pinned release.
        (self.repo / "controller" / "controller-common.sh").write_text(
            (ROOT / "controller" / "controller-common.sh").read_text() + textwrap.dedent(f"""
                controller_fetch_semaphore() {{
                  echo '["fetch"]' >> "$MOCK_LOG"
                  [[ -z ${{MOCK_DOWNLOAD_FAILS:-}} ]] || return 1
                  cache={self.cache}; mkdir -p "$cache"
                  printf '#!/bin/sh\\necho {SEMAPHORE}-abc-1\\n' > "$cache/semaphore"; chmod +x "$cache/semaphore"
                }}
                """))
        script = (ROOT / "controller" / "update-runtime.sh").read_text()
        for original, replacement in (("/opt/ansible-venv", self.venv), ("/etc/semaphore", self.etc),
                                      ("/root/ansible-lab-update", self.saved),
                                      ("/usr/local/bin/semaphore", self.semaphore)):
            script = script.replace(original, str(replacement))
        self.script = self.repo / "controller" / "update-runtime.sh"
        self.script.write_text(script)

    def write_config(self, arguments, **extra):
        env_vars = {"PATH": "/usr/bin", **({"ANSIBLE_SSH_ARGS": arguments} if arguments is not None else {})}
        database = {"host": "127.0.0.1:5432", "user": "semaphore", "name": "semaphore", "pass": "kept"}
        self.config.write_text(json.dumps({"interface": "127.0.0.1", "cookie_hash": "kept", "postgres": database,
                                           "env_vars": env_vars, **extra}, indent=2) + "\n")
        self.config.chmod(0o640)

    def install_semaphore(self, version):
        self.semaphore.write_text(f"#!/bin/sh\n# earlier\necho {version}-012ed06-1788086239\n")
        self.semaphore.chmod(0o755)

    def everything_current(self):
        self.freeze.write_text(CURRENT_FREEZE)
        self.write_config(REUSE + ALIVE + OLD_ARGS)
        self.install_semaphore(SEMAPHORE)
        self.wants.touch()

    def run_script(self, *arguments, **environment):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", MOCK_LOG=str(self.log),
                   MOCK_FREEZE=str(self.freeze), MOCK_SEMAPHORE=str(self.semaphore), **environment)
        return subprocess.run(["bash", str(self.script), *arguments], env=env, capture_output=True, text=True, timeout=60)

    def commands(self, name=None):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [call for call in calls if name is None or call[0] == name]

    def unit_changes(self):
        """The systemctl calls that change something; the others only read a unit's state."""
        return [call[1:] for call in self.commands("systemctl") if call[1] not in ("show", "is-active", "is-enabled")]

    def ssh_arguments(self):
        return json.loads(self.config.read_text())["env_vars"].get("ANSIBLE_SSH_ARGS")

    def test_the_plan_lists_what_is_older_and_changes_nothing(self):
        before = (self.freeze.read_text(), self.config.read_text(), self.semaphore.read_text())
        older = [name for name, version in (line.split("==") for line in OLD_FREEZE.splitlines()) if PINNED[name] != version]
        for arguments in ((), ("--plan",)):
            with self.subTest(arguments=arguments):
                result = self.run_script(*arguments)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"packages to install at the pinned version: {len(older)}\n"
                              f"    ansible-core 2.20.8 -> {CORE}\n", result.stdout)
                for line in (f"    cryptography 50.0.1 -> {PINNED['cryptography']}", f"    pycparser 2.23 -> {PINNED['pycparser']}",
                             f"  Semaphore {OLD_SEMAPHORE} -> {SEMAPHORE}; its database is saved first.",
                             f"  SSH connection reuse for Semaphore jobs: to add to ANSIBLE_SSH_ARGS in {self.config}.",
                             f"  SSH connection check for Semaphore jobs: to add to ANSIBLE_SSH_ARGS in {self.config}.",
                             f"  Semaphore's start after a PostgreSQL update: to add to {CLUSTER}; without it Semaphore stays stopped.",
                             "Plan only. Run again with --apply to make these changes; Semaphore stops while they are made."):
                    self.assertIn(line, result.stdout)
                self.assertEqual((self.freeze.read_text(), self.config.read_text(), self.semaphore.read_text()), before)
                self.assertEqual(self.unit_changes() + self.commands("fetch") + self.commands("runuser"), [])
                self.assertFalse(self.saved.exists())

    def test_the_update_page_shows_the_plan_of_a_v1_16_0_controller(self):
        page = (ROOT / "docs" / "controller-update.md").read_text()
        self.freeze.write_text("ansible-core==2.21.4\ncffi==2.1.1\ncryptography==50.0.1\nJinja2==3.1.6\nMarkupSafe==3.0.3\n"
                               "packaging==26.3\npycparser==3.0\nPyYAML==6.0.3\nresolvelib==1.2.1\n")
        self.write_config(REUSE + OLD_ARGS)
        plan = self.run_script().stdout.replace(str(self.venv), "/opt/ansible-venv").replace(str(self.etc), "/etc/semaphore")
        self.assertEqual(plan, re.search(r"^```text\n(This copy of the guide .*?)^```", page, re.MULTILINE | re.DOTALL)[1])

    def test_apply_updates_all_with_semaphore_stopped_and_checks_readiness(self):
        config_before, program_before = self.config.read_text(), self.semaphore.read_text()
        result = self.run_script("--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.freeze.read_text().lower(), CURRENT_FREEZE.lower())
        self.assertEqual(self.ssh_arguments(), REUSE + ALIVE + OLD_ARGS)
        after = json.loads(self.config.read_text())
        self.assertEqual((after["cookie_hash"], after["env_vars"]["PATH"]), ("kept", "/usr/bin"))
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o640)
        self.assertIn(["chown", "root:semaphore", str(self.config)], self.commands("chown"))
        # Stopped before anything changes, started after everything has.
        order = [call for call in self.commands() if call[0] in ("fetch", "systemctl", "pip", "runuser", "python3.12")
                 and call[1:2] != ["freeze"] and (call[0] != "systemctl" or call[1:] in self.unit_changes())]
        self.assertEqual([call[0] if call[0] != "runuser" else Path(call[4]).name for call in order],
                         ["fetch", "systemctl", "pip", "pg_dump", "semaphore", "systemctl", "systemctl", "python3.12"])
        self.assertEqual([call[1] for call in order if call[0] == "systemctl"], ["stop", "start", "add-wants"])
        self.assertEqual([call[2] for call in order if call[0] == "runuser"], ["postgres", "semaphore"])
        self.assertTrue(order[-1][1].endswith("controller/check-controller.py"))
        self.assertIn(SEMAPHORE, self.semaphore.read_text())
        # pip writes files the service must read: not with this script's private umask.
        install = [call for call in self.commands("pip") if call[1] == "install"]
        self.assertEqual([call[-1] for call in install], ["umask=022"])
        self.assertEqual(install[0][1:4], ["install", "--requirement", str(self.repo / "requirements-controller.txt")])
        # What was there before is saved root-only.
        self.assertEqual(stat.S_IMODE(self.saved.stat().st_mode), 0o700)
        saved = sorted(self.saved.iterdir())
        self.assertEqual([path.name.split("-before-")[0].rpartition("-2026")[0] or path.name.split("-before-")[0] for path in saved],
                         ["ansible-venv", f"semaphore-{OLD_SEMAPHORE}", "semaphore-config", "semaphore-db"])
        self.assertEqual([path.read_text() for path in saved],
                         [OLD_FREEZE, program_before, config_before, "the database as it was"])
        self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in saved], [0o600, 0o700, 0o600, 0o600])
        self.assertIn("package(s) are now at their pinned version.", result.stdout)
        self.assertIn(f"Semaphore updated: {OLD_SEMAPHORE} -> {SEMAPHORE}.", result.stdout)
        self.assertEqual(result.stdout.splitlines()[-1], "Updated. The readiness check passed.")

        self.log.write_text("")
        for arguments in (("--apply",), ()):
            again = self.run_script(*arguments)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertEqual(again.stdout.splitlines()[-1], "Nothing to do: all of it matches this copy of the guide.")
        self.assertEqual(self.unit_changes(), [])
        self.assertEqual(len(list(self.saved.iterdir())), 4)

    def test_only_what_is_older_changes(self):
        self.everything_current()
        self.write_config(OLD_ARGS)
        result = self.run_script("--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("every pinned package is at its pinned version", result.stdout)
        self.assertIn(f"  Semaphore: at the pinned release, {SEMAPHORE}.", result.stdout)
        self.assertEqual([call for call in self.commands("pip") if call[1] == "install"], [])
        self.assertEqual(self.commands("fetch") + self.commands("runuser"), [])
        self.assertEqual(self.ssh_arguments(), REUSE + ALIVE + OLD_ARGS)
        self.assertEqual([path.name.split("-before-")[0] for path in self.saved.iterdir()], ["semaphore-config"])

        # What releases v1.8.0 to v1.16.0 installed lacks the connection check only.
        self.setUp()
        self.everything_current()
        self.write_config(REUSE + OLD_ARGS)
        result = self.run_script("--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SSH connection reuse for Semaphore jobs: already set.", result.stdout)
        self.assertEqual(self.ssh_arguments(), ALIVE + REUSE + OLD_ARGS)

        self.setUp()
        self.everything_current()
        self.freeze.write_text(OLD_FREEZE)
        config_before = self.config.read_text()
        result = self.run_script("--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.config.read_text(), config_before)
        self.assertEqual(self.freeze.read_text().lower(), CURRENT_FREEZE.lower())

    def test_a_newer_or_foreign_semaphore_is_left_alone(self):
        for version, expected in (("2.20.26", "is newer than the"), ("nothing", "is not as the installer set it up")):
            with self.subTest(version=version):
                self.everything_current()
                self.install_semaphore(version)
                program = self.semaphore.read_text()
                result = self.run_script("--apply")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(expected, result.stdout)
                self.assertEqual(self.semaphore.read_text(), program)
        self.everything_current()
        self.install_semaphore(OLD_SEMAPHORE)
        self.write_config(REUSE + ALIVE + OLD_ARGS, postgres={"host": "db.example.test:5432", "user": "semaphore", "name": "semaphore"})
        result = self.run_script("--apply")
        self.assertIn("is not as the installer set it up; left alone.", result.stdout)
        self.assertEqual(self.commands("fetch") + self.unit_changes(), [])

    def test_semaphores_start_after_a_postgresql_update_is_added_without_a_stop(self):
        self.everything_current()
        self.wants.unlink()
        plan = self.run_script()
        self.assertEqual(plan.returncode, 0, plan.stdout + plan.stderr)
        self.assertIn(f"  Semaphore's start after a PostgreSQL update: to add to {CLUSTER}; ", plan.stdout)
        self.assertEqual(plan.stdout.splitlines()[-1], "Plan only. Run again with --apply to make this change; Semaphore keeps running.")
        self.assertEqual(self.unit_changes(), [])
        # A running task goes on, because nothing here stops Semaphore.
        result = self.run_script("--apply", MOCK_TASK_RUNNING="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.unit_changes(), [["add-wants", "--quiet", CLUSTER, "semaphore.service"]])
        self.assertIn(f"Added: {CLUSTER} starts Semaphore too, so a PostgreSQL update no longer leaves it stopped.\n", result.stdout)
        self.assertEqual(result.stdout.splitlines()[-1], "Updated. The readiness check passed.")
        self.assertFalse(self.saved.exists())
        again = self.run_script("--apply")
        self.assertIn("  Semaphore's start after a PostgreSQL update: already set.\n", again.stdout)
        self.assertEqual(again.stdout.splitlines()[-1], "Nothing to do: all of it matches this copy of the guide.")
        self.assertEqual(len(self.unit_changes()), 1)

    def test_a_controller_whose_semaphore_comes_back_by_itself_or_is_not_enabled_is_left_alone(self):
        # Enterprise Linux restarts postgresql.service for an update, and systemd restarts Semaphore with it.
        for environment in ({"MOCK_REQUIRES": "postgresql.service"}, {"MOCK_SEMAPHORE_DISABLED": "1"}):
            with self.subTest(environment=environment):
                self.everything_current()
                self.wants.unlink()
                result = self.run_script("--apply", **environment)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("PostgreSQL update", result.stdout)
                self.assertEqual(result.stdout.splitlines()[-1], "Nothing to do: all of it matches this copy of the guide.")
                self.assertEqual(self.run_script("--hint", **environment).stdout, "")
                self.assertEqual(self.unit_changes(), [])

    def test_a_download_that_fails_changes_nothing(self):
        before = (self.freeze.read_text(), self.config.read_text(), self.semaphore.read_text())
        result = self.run_script("--apply", MOCK_DOWNLOAD_FAILS="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], f"Could not download Semaphore {SEMAPHORE}. Nothing was changed.")
        self.assertEqual((self.freeze.read_text(), self.config.read_text(), self.semaphore.read_text()), before)
        self.assertEqual([call for call in self.commands("systemctl") if call[1] in ("stop", "start")], [])

    def test_a_release_that_does_not_work_is_replaced_by_the_earlier_one(self):
        for trouble, said in (({"MOCK_NEW_RELEASE_SILENT": "1"}, "did not start"),
                              ({"MOCK_NO_SPACE_FOR": f"{self.cache.name}/semaphore"}, "could not be installed"),
                              ({"MOCK_RUNUSER_FAILS": "semaphore"}, "could not prepare the database")):
            with self.subTest(said=said):
                self.setUp()
                program = self.semaphore.read_text()
                result = self.run_script("--apply", **trouble)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"Semaphore {SEMAPHORE} {said}; putting {OLD_SEMAPHORE} and its database back.", result.stdout)
                self.assertIn(f"Semaphore {OLD_SEMAPHORE} is back, with its database as it was.", result.stdout)
                self.assertEqual(self.semaphore.read_text(), program)
                programs = [Path(call[4]).name for call in self.commands("runuser")]
                self.assertEqual(programs[-3:], ["dropdb", "createdb", "pg_restore"])
                self.assertEqual(Path(str(self.log) + ".restored").read_text(), "the database as it was")
                self.assertEqual(self.unit_changes()[-1], ["start", "semaphore"])

    def test_when_the_earlier_release_cannot_be_put_back_semaphore_stays_stopped(self):
        # Started now, it would run on a database that is empty or half restored.
        result = self.run_script("--apply", MOCK_NEW_RELEASE_SILENT="1", MOCK_RUNUSER_FAILS="pg_restore")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        program, database = (next(self.saved.glob(name)) for name in (f"semaphore-{OLD_SEMAPHORE}-*", "semaphore-db-*"))
        self.assertTrue(result.stdout.endswith(
            f"Could not put them back, so Semaphore stays stopped. They are saved as {program}\nand {database}. "
            'Once the cause is fixed, use the commands of docs/controller-update.md,\n"If it fails, or you want to go back".\n'),
            result.stdout)
        self.assertIn("\n### If it fails, or you want to go back\n", (ROOT / "docs" / "controller-update.md").read_text())
        self.assertEqual(self.unit_changes()[-1], ["stop", "semaphore"])

    def test_a_script_that_ends_unexpectedly_leaves_semaphore_running(self):
        # A full disk, where each part is saved before it changes.
        for part in ("semaphore-config-before-", f"semaphore-{OLD_SEMAPHORE}-"):
            with self.subTest(part=part):
                self.setUp()
                program, config = self.semaphore.read_text(), self.config.read_text()
                result = self.run_script("--apply", MOCK_NO_SPACE_FOR=part)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("No space left on device", result.stderr)
                self.assertEqual(self.unit_changes(), [["stop", "semaphore"], ["start", "semaphore"]])
                self.assertEqual(self.semaphore.read_text(), program)
                self.assertEqual(json.loads(self.config.read_text())["cookie_hash"], json.loads(config)["cookie_hash"])

    def test_without_a_saved_database_semaphore_stays_as_it_is(self):
        program = self.semaphore.read_text()
        result = self.run_script("--apply", MOCK_RUNUSER_FAILS="pg_dump")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"Could not save Semaphore's database, so Semaphore stays at {OLD_SEMAPHORE}.", result.stdout)
        self.assertEqual(self.semaphore.read_text(), program)
        self.assertEqual(list(self.saved.glob("semaphore-db-*")), [])
        self.assertEqual(self.commands("systemctl")[-1][1:], ["start", "semaphore"])

    def test_a_running_task_stops_it_unless_forced(self):
        before = (self.freeze.read_text(), self.config.read_text())
        result = self.run_script("--apply", MOCK_TASK_RUNNING="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("A Semaphore task is running", result.stdout)
        self.assertIn("Nothing was changed", result.stdout)
        self.assertEqual((self.freeze.read_text(), self.config.read_text()), before)
        self.assertEqual([call for call in self.commands("systemctl") if call[1] in ("stop", "start")], [])
        self.assertIn(["pgrep", "-u", "semaphore", "-f", "ansible-playbook"], self.commands("pgrep"))
        # A plan never needs Semaphore stopped.
        self.assertEqual(self.run_script(MOCK_TASK_RUNNING="1").returncode, 0)
        forced = self.run_script("--apply", "--force", MOCK_TASK_RUNNING="1")
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        self.assertEqual(self.ssh_arguments(), REUSE + ALIVE + OLD_ARGS)

    def test_a_failed_installation_puts_the_earlier_versions_back(self):
        config_before = self.config.read_text()
        result = self.run_script("--apply", MOCK_PIP_FAILS="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Installing the pinned versions failed; installing the earlier versions again.", result.stdout)
        self.assertIn("The earlier versions are back. Nothing else was changed.", result.stdout)
        installs = [call for call in self.commands("pip") if call[1] == "install"]
        saved = next(self.saved.glob("ansible-venv-before-*.txt"))
        self.assertEqual([call[3] for call in installs], [str(self.repo / "requirements-controller.txt"), str(saved)])
        self.assertEqual(self.freeze.read_text(), OLD_FREEZE)
        self.assertEqual(self.config.read_text(), config_before)
        self.assertEqual([call[1] for call in self.commands("systemctl") if call[1] in ("stop", "start")], ["stop", "start"])

        self.setUp()
        result = self.run_script("--apply", MOCK_PIP_FAILS="1,2")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        saved = next(self.saved.glob("ansible-venv-before-*.txt"))
        self.assertIn(f"Could not put the earlier versions back. Once the cause is fixed, run:\n"
                      f"  sudo {self.venv}/bin/pip install --requirement {saved}\n", result.stdout)

    def test_a_package_pip_leaves_behind_is_reported(self):
        result = self.run_script("--apply", MOCK_PIP_KEEPS="pycparser")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"still not at their pinned version:\n  pycparser 0 (pinned {PINNED['pycparser']})\n", result.stdout)
        self.assertEqual([call[1] for call in self.commands("systemctl") if call[1] in ("stop", "start")], ["stop", "start"])

    def test_packages_you_added_are_listed_and_kept(self):
        self.freeze.write_text(OLD_FREEZE + "pywinrm==0.5.0\nlocal-tool @ file:///srv/local-tool\n")
        result = self.run_script()
        self.assertIn("  Packages you added, kept as they are: 2\n    pywinrm\n    local-tool\n", result.stdout)
        result = self.run_script("--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("pywinrm==0.5.0\n", self.freeze.read_text())

    def test_a_configuration_of_another_form_is_left_alone(self):
        self.everything_current()
        for arguments in (None, "-F /etc/semaphore/ssh_config"):
            with self.subTest(arguments=arguments):
                self.write_config(arguments)
                before = self.config.read_text()
                result = self.run_script("--apply")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("has no ANSIBLE_SSH_ARGS of the installer's form; left alone.", result.stdout)
                self.assertEqual(result.stdout.splitlines()[-1], "Nothing to do: all of it matches this copy of the guide.")
                self.assertEqual(self.config.read_text(), before)

    def test_a_stopped_semaphore_stays_stopped(self):
        result = self.run_script("--apply", MOCK_SEMAPHORE_STOPPED="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([call[0] for call in self.unit_changes()], ["stop", "add-wants"])
        self.assertIn("is still stopped; start it with sudo systemctl start semaphore.", result.stdout)
        self.assertEqual(self.commands("python3.12"), [])

    def test_a_failing_readiness_check_ends_with_an_error(self):
        result = self.run_script("--apply", MOCK_READINESS="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(result.stdout.endswith("Updated, but the readiness check does not pass:\n  ansible_is_available\n"
                                               "For all of it: sudo python3.12 controller/check-controller.py\n"),
                        result.stdout)

    def test_the_hint_is_short_and_silent_when_nothing_is_older(self):
        result = self.run_script("--hint")
        self.assertEqual((result.returncode, result.stdout), (0, textwrap.dedent("""\
            Also older than this copy of the guide, and left alone by update-controller.sh:
              Ansible runtime /opt/ansible-venv: 2.20.8 installed, PINNED_CORE pinned
              Semaphore: OLD_SEMAPHORE installed, PINNED_SEMAPHORE pinned
              SSH connection reuse for Semaphore jobs: not set
              SSH connection check for Semaphore jobs: not set
              Semaphore's start after a PostgreSQL update: not set
            To see and apply those: sudo bash controller/update-runtime.sh
            """).replace("/opt/ansible-venv", str(self.venv)).replace("PINNED_CORE", CORE)
             .replace("OLD_SEMAPHORE", OLD_SEMAPHORE).replace("PINNED_SEMAPHORE", SEMAPHORE)))
        self.everything_current()
        self.assertEqual((self.run_script("--hint").returncode, self.run_script("--hint").stdout), (0, ""))
        # A controller built by hand has neither file: nothing to say, and no error.
        self.config.unlink()
        result = self.run_script("--hint")
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertEqual(self.unit_changes(), [])

    def test_it_needs_root_a_made_controller_and_known_options(self):
        result = self.run_script(MOCK_UID="1000")
        self.assertEqual((result.returncode, result.stderr), (1, "Run it with sudo on the controller.\n"))
        self.assertEqual(self.run_script("--apply", "--plan").returncode, 2)
        self.assertEqual(self.run_script("--runtime").returncode, 2)
        self.assertIn("Usage: sudo bash controller/update-runtime.sh", self.run_script("--help").stdout)
        self.config.unlink()
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("this controller was not made by the guide's installer", result.stdout)

    def test_the_pins_are_all_of_the_form_it_reads(self):
        (self.repo / "requirements-controller.txt").write_text(PINS + "ansible-core>=2.21\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("has a line this script cannot read: ansible-core>=2.21", result.stderr)


class UpdateControllerHintTests(unittest.TestCase):
    """controller/update-controller.sh names the runtime after a plan or an update, and keeps its own result."""

    def run_wrapper(self, status):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        work = Path(directory.name)
        (work / "controller").mkdir()
        wrapper = work / "controller" / "update-controller.sh"
        wrapper.write_text((ROOT / "controller" / "update-controller.sh").read_text())
        (work / "controller" / "update-runtime.sh").write_text('echo "runtime $*"\n')
        (work / "bin").mkdir()
        for name, body in (("id", "echo 0"), ("python3.12", f'echo "tool $2"; exit {status}')):
            (work / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
            (work / "bin" / name).chmod(0o755)
        return subprocess.run(["bash", str(wrapper), "--apply"], capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, PATH=f"{work / 'bin'}:{os.environ['PATH']}"))

    def test_the_hint_follows_a_plan_or_an_update_and_never_changes_the_status(self):
        for status, hinted in ((0, True), (1, True), (2, False), (130, False)):
            with self.subTest(status=status):
                result = self.run_wrapper(status)
                self.assertEqual(result.returncode, status)
                self.assertEqual(result.stdout, "tool --apply\n" + ("runtime --hint\n" if hinted else ""))


if __name__ == "__main__":
    unittest.main()
