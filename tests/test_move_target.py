"""Use disposable files, real Ansible and local-only connections. No remote credentials."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_add_target

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "controller/move-target.py"
PING = ROOT / "examples/semaphore/inventory-ping.yml"
spec = importlib.util.spec_from_file_location("move_target", SCRIPT)
move = importlib.util.module_from_spec(spec)
spec.loader.exec_module(move)


class MoveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lab = Path(temp.name)
        shutil.copy(ROOT / "ansible.cfg", self.lab)
        shutil.copytree(ROOT / "playbooks/callback_plugins", self.lab / "playbooks/callback_plugins")
        self.directory = self.lab / "inventories"
        self.directory.mkdir()
        self.directory.chmod(0o2750)
        self.labfile = self.directory / "lab.ini"
        self.labfile.write_bytes((ROOT / "inventories/lab.ini.example").read_bytes())
        self.labfile.chmod(0o640)
        self.prod = self.directory / "prod.ini"
        self.all = self.directory / "all"
        with patch.object(move, "verify"), patch("builtins.print"):
            move.initialize(self.directory, True)

    def cli(self, *args, stdin="", ok=True):
        p = subprocess.run([sys.executable, "-I", SCRIPT, "--lab-dir", self.lab, *args],
                           input=stdin, text=True, capture_output=True, timeout=60)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def inventory(self, file):
        p = subprocess.run(["ansible-inventory", "-i", file, "--list"], cwd=self.lab, text=True,
                           capture_output=True, check=True, timeout=30)
        return json.loads(p.stdout)["_meta"]["hostvars"]

    def move(self, name="lab-ubuntu", to="prod"):
        files, hosts = move.read_pair(self.directory)
        proposed = move.transfer(files, hosts, name, to)
        with patch("builtins.print"):
            move.publish(self.directory, files, proposed, hosts[name][0], to)

    def test_setup_is_optional_and_never_edits_lab(self):
        original = self.labfile.read_bytes()
        shutil.rmtree(self.all)
        self.prod.unlink()
        self.assertIn("Plan only", self.cli(stdin="\n"))
        self.assertFalse(self.prod.exists())
        self.assertIn("Lab 2   Prod 0   All 2", self.cli(stdin="SETUP\n\n"))
        self.assertEqual(original, self.labfile.read_bytes())
        self.assertEqual(self.inventory(self.all), self.inventory(self.labfile))

    def test_roundtrip_menu_preview_empty_prod_and_all(self):
        original = self.labfile.read_bytes(), self.prod.read_bytes()
        self.assertIn("already configured", self.cli("init", "--apply"))
        self.assertIn("Plan only", self.cli("move", "lab-alma", "--to", "prod"))
        self.assertEqual(original, (self.labfile.read_bytes(), self.prod.read_bytes()))
        self.assertIn("Cancelled", self.cli(stdin="1\nwrong\n"))
        self.assertEqual(original, (self.labfile.read_bytes(), self.prod.read_bytes()))
        self.assertIn("Moved.", self.cli(stdin="1\nlab-alma\n"))
        self.assertIn("Lab 1   Prod 1   All 2", self.cli("list"))
        self.assertIn("already in Prod", self.cli("move", "lab-alma", "--to", "prod", "--apply"))
        self.assertEqual(set(self.inventory(self.prod)), {"lab-alma"})
        self.assertEqual(set(self.inventory(self.labfile)), {"lab-ubuntu"})
        self.assertEqual(set(self.inventory(self.all)), {"lab-alma", "lab-ubuntu"})
        self.assertIn("Moved.", self.cli("move", "lab-alma", "--to", "lab", "--apply"))
        self.assertEqual(original, (self.labfile.read_bytes(), self.prod.read_bytes()))
        self.assertEqual(self.inventory(self.prod), {})
        self.assertIn("Lab 2   Prod 0   All 2", self.cli("list"))
        self.assertEqual(len(list(self.directory.glob(".before-move-*"))), 2)
        self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o640 for p in (self.labfile, self.prod)))

    def test_prevents_reenrollment_by_alias_and_address_and_checks_pending(self):
        self.move()
        for args in [("--name", "LAB-ubuntu"), ("--address", "ubuntu.EXAMPLE.test."),
                     ("--address", "other.test", "--address", "lab-ubuntu")]:
            self.assertIn("is in Prod", self.cli("guard", *args, ok=False))
        self.assertIn("distinct from inventory groups", self.cli("guard", "--name", "prod_ubuntu", ok=False))
        self.cli("guard", "--address", "next.test")
        (self.directory / ".move-pending").mkdir()
        self.assertIn("Interrupted", self.cli("guard", "--address", "next.test", ok=False))

    def test_duplicate_alias_address_custom_line_and_extra_source_are_rejected(self):
        content = self.prod.read_text()
        for entry in ["LAB-ubuntu ansible_host=different.test", "other ansible_host=ALMA.example.test.",
                      "other ansible_host=alma.example.test password=never-display",
                      "other ansible_host=lab-ubuntu", "lab ansible_host=bad.test"]:
            self.prod.write_text(content.replace("[prod_ubuntu]", "[prod_ubuntu]\n" + entry))
            self.assertNotIn("never-display", self.cli("list", ok=False))
        self.prod.write_text(content)
        (self.all / "extra.ini").write_text("unexpected\n")
        self.assertIn("only the original", self.cli("move", "lab-alma", "--to", "prod", "--apply", ok=False))

    def test_lock_and_symlink_and_unsafe_permissions_refused(self):
        for folder in (self.lab, self.directory):
            fd = os.open(folder, os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.assertIn("operation is active", self.cli("list", ok=False))
            finally:
                os.close(fd)
        self.all.chmod(0o700)
        self.assertIn("permissions", self.cli("list", ok=False))
        self.all.chmod(0o750)
        self.prod.chmod(0o666)
        self.assertIn("permissions", self.cli("list", ok=False))
        self.prod.unlink()
        self.prod.symlink_to(self.labfile)
        self.assertIn("without links", self.cli("list", ok=False))

    def test_preserve_selinux_label_before_publishing(self):
        for status, after in ((0, b"original"), (0, b"other"), (1, b"original")):
            with self.subTest(status=status, after=after), \
                    patch.object(move.os, "listxattr", return_value=["security.selinux"]), \
                    patch.object(move.os, "getxattr", side_effect=[b"original", b"editor", after]), \
                    patch.object(move.subprocess, "run") as run:
                run.return_value.returncode = status
                name = f"staged-{status}-{after.decode()}"
                if status or after != b"original":
                    with self.assertRaisesRegex(SystemExit, "SELinux label"):
                        move.staged(self.directory, name, b"content", self.labfile)
                else:
                    staged = move.staged(self.directory, name, b"content", self.labfile)
                    self.assertEqual(staged.read_bytes(), b"content")
                run.assert_called_once_with(["chcon", "--reference", self.labfile, "--", self.directory / name],
                                            capture_output=True, timeout=10)

    def test_concurrent_edit_is_preserved(self):
        files, hosts = move.read_pair(self.directory)
        proposed = move.transfer(files, hosts, "lab-ubuntu", "prod")
        self.prod.write_text(self.prod.read_text() + "# concurrent\n")
        with self.assertRaisesRegex(SystemExit, "Inventory changed"):
            move.publish(self.directory, files, proposed, "lab", "prod")
        self.assertEqual(self.labfile.read_bytes(), files["lab"])
        self.assertTrue(self.prod.read_text().endswith("# concurrent\n"))

    def test_failed_second_write_rolls_back(self):
        files, _ = move.read_pair(self.directory)
        replace = Path.replace
        def fail(path, target):
            if target == self.prod:
                raise OSError("simulated write failure")
            return replace(path, target)
        with patch.object(Path, "replace", fail), self.assertRaisesRegex(SystemExit, "restored"):
            self.move()
        self.assertEqual(move.read_pair(self.directory)[0], files)

    def test_group_change_cannot_redirect_connection(self):
        folder = self.directory / "group_vars"
        folder.mkdir()
        (folder / "prod.yml").write_text("ansible_ssh_host: wrong.example.test\n")
        self.assertIn("conflicting connection", self.cli("move", "lab-ubuntu", "--to", "prod", "--apply", ok=False))
        self.assertFalse(list(self.directory.glob(".before-move-*")))

    def test_playbook_side_override_rejected(self):
        folder = self.lab / "playbooks/site/group_vars"
        folder.mkdir(parents=True)
        (folder / "prod.yml").write_text("ansible_port: 2222\n")
        self.assertIn("conflicting connection", self.cli("move", "lab-ubuntu", "--to", "prod", ok=False))

    def test_ping_refuses_empty_or_unrelated_inventory(self):
        other = self.directory / "unrelated.ini"
        other.write_bytes(self.labfile.read_bytes())
        for file in (self.prod, other):
            result = subprocess.run(["ansible-playbook", "-i", file, "-e", "ansible_connection=local", PING],
                                    cwd=self.lab, text=True, capture_output=True, timeout=60)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Verify access and Python", result.stdout)

    def test_all_tracks_additions_and_preserves_host_variables(self):
        self.move()
        folder = self.directory / "host_vars"
        folder.mkdir()
        (folder / "lab-ubuntu.yml").write_text("test_marker: retained\n")
        groups = self.directory / "group_vars"
        groups.mkdir()
        (groups / "prod.yml").write_text("prod_marker: retained\n")
        (self.directory / "old-backup.ini").write_text("[unrelated]\nignored\n")
        self.labfile.write_text(self.labfile.read_text().replace("[ubuntu]", "[ubuntu]\nthird ansible_host=third.test"))
        data = self.inventory(self.all)
        self.assertEqual(set(data), {"third", "lab-ubuntu", "lab-alma"})
        self.assertEqual(data["lab-ubuntu"]["test_marker"], "retained")
        self.assertEqual(data["lab-ubuntu"]["prod_marker"], "retained")
        self.assertNotIn("prod_marker", data["lab-alma"])
        for file, names in [(self.labfile, {"third", "lab-alma"}), (self.prod, {"lab-ubuntu"}),
                            (self.all, set(data))]:
            # Exercise the optional prompt play locally, even for synthetic hostnames.
            r = subprocess.run(["ansible-playbook", "-i", file, "-e", "ansible_connection=local", PING],
                               cwd=self.lab, text=True, capture_output=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout[-600:])
            recap = r.stdout.split("PLAY RECAP")[-1]
            self.assertEqual({line.split()[0] for line in recap.splitlines() if "ok=" in line} - {"localhost"}, names)

    def test_prod_membership_excluded_from_old_change_jobs(self):
        self.move()
        for path in ("baseline/baseline", "examples/webserver", "examples/users", "patching/patch"):
            r = subprocess.run(["ansible-playbook", "-i", self.all, f"playbooks/{path}.yml",
                                "--limit", "lab", "--list-hosts"], cwd=ROOT, capture_output=True,
                               text=True, timeout=30, check=True)
            self.assertIn("lab-alma", r.stdout)
            self.assertNotIn("lab-ubuntu", r.stdout)

    def test_real_add_after_promotion_and_production_guard(self):
        fixture = test_add_target.AddTargetTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.inventory.parent.chmod(0o2750)
        fixture.inventory.chmod(0o640)
        with patch.object(move, "verify"), patch("builtins.print"):
            move.initialize(fixture.inventory.parent, True)
        self.assertEqual(fixture.add().returncode, 0)
        self.directory = fixture.inventory.parent
        self.move("lab-alma")
        before = fixture.state()
        scans = fixture.calls.read_text().count("ssh-keyscan ")
        r = fixture.add()
        self.assertIn("in Prod", r.stderr)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(before, fixture.state())
        self.assertEqual(scans, fixture.calls.read_text().count("ssh-keyscan "))
        r = fixture.add(name="third", address="third.test", group="ubuntu", served=fixture.other_key,
                        fingerprint=fixture.other_key["fingerprint"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(set(self.inventory(self.directory / "all")), {"third", "lab-alma"})
        before = fixture.state()
        r = fixture.add(name="THIRD", address="other.test")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Duplicate alias or address", r.stderr)
        self.assertEqual(before, fixture.state())
