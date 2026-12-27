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
        self.assertIn("Plan only", self.cli("init"))
        self.assertFalse(self.prod.exists())
        # Before the setup, and beside a prod.ini that is not the guide's, the menu and a move say what is not there
        # and which command makes it: files alone, without Semaphore's inventories, would be half a setup.
        for command in ((), ("list",)):
            refused = self.cli(*command, ok=False)
            self.assertIn("Not found: inventories/prod.ini, inventories/all.", refused)
            self.assertIn("controller/setup-inventories.py --plan", refused)
        self.assertFalse(self.prod.exists())
        self.prod.write_text("[prod]\nmine ansible_host=mine.example.test\n")
        self.assertIn("Not found: inventories/all.", self.cli("guard", "--name", "new", ok=False))
        self.prod.unlink()
        self.cli("init", "--apply")
        self.assertIn("Lab 2   Prod 0   All 2", self.cli(stdin="\n"))
        self.assertEqual(original, self.labfile.read_bytes())
        self.assertEqual(self.inventory(self.all), self.inventory(self.labfile))

    def test_setup_with_ping_before_the_first_join(self):
        shutil.rmtree(self.all)
        self.prod.unlink()
        (self.lab / "playbooks").chmod(0o2750)
        empty = b"".join(line for line in self.labfile.read_bytes().splitlines(keepends=True)
                         if b" ansible_host=" not in line)
        self.labfile.write_bytes(empty)
        self.cli("init", "--with-ping", "--apply")
        self.assertEqual(self.labfile.read_bytes(), empty)
        self.assertIn("Lab 0   Prod 0   All 0", self.cli("list"))
        self.assertEqual(self.inventory(self.all), {})

    def test_the_new_playbook_is_committed_and_nothing_else(self):
        (self.lab / "playbooks").chmod(0o2750)
        git = ["git", "-C", str(self.lab), "-c", "user.name=t", "-c", "user.email=t@example.test"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "first"], check=True)
        (self.lab / "playbooks/mine.yml").write_text("---\n")
        self.assertIn("Committed it in", self.cli("init", "--with-ping", "--apply"))
        names = subprocess.run([*git, "show", "--name-only", "--format=%s"], capture_output=True, text=True, check=True).stdout.split("\n")
        self.assertEqual([name for name in names if name], ["Add Ping by inventory", "playbooks/site/inventory-ping.yml"])
        # The reader's own new file stays as it was, and a second run has nothing to commit.
        self.assertIn("?? playbooks/mine.yml", subprocess.run([*git, "status", "--short"], capture_output=True, text=True).stdout)
        self.assertNotIn("Committed", self.cli("init", "--with-ping", "--apply"))

    def test_setup_with_ping_preview_install_and_repeat(self):
        plays = self.lab / "playbooks"
        plays.chmod(0o2750)
        target = plays / "site/inventory-ping.yml"
        shutil.rmtree(self.all)
        self.prod.unlink()
        original = self.labfile.read_bytes()
        self.assertIn("Install playbooks/site/", self.cli("init", "--with-ping"))
        self.assertFalse(target.parent.exists())
        self.assertFalse(self.prod.exists())
        self.assertFalse(self.all.exists())
        self.cli("init", "--with-ping", "--apply")
        self.assertEqual(self.labfile.read_bytes(), original)
        self.assertEqual(target.read_bytes(), PING.read_bytes())
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o2750)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        self.assertEqual(target.stat().st_gid, self.directory.stat().st_gid)
        self.move()
        files = (target, self.labfile, self.prod, self.all)
        before = [(f.stat().st_ino, f.stat().st_mtime_ns) for f in files]
        self.assertNotIn("Install playbooks/site/", self.cli("init", "--with-ping", "--apply"))
        self.assertEqual(before, [(f.stat().st_ino, f.stat().st_mtime_ns) for f in files])

    def test_setup_with_ping_after_inventory_setup_and_concurrent_edit(self):
        plays = self.lab / "playbooks"
        plays.chmod(0o2750)
        (plays / "site").mkdir(mode=0o750)
        target = plays / "site/inventory-ping.yml"
        self.move()
        before = self.prod.read_bytes()
        self.cli("init", "--apply")
        self.assertFalse(target.exists())
        link = os.link

        def concurrent(source, destination):
            target.write_bytes(b"mine")
            return link(source, destination)

        with patch.object(move.os, "link", concurrent), self.assertRaises(FileExistsError):
            move.install_ping(self.directory, PING.read_bytes())
        self.assertEqual(target.read_bytes(), b"mine")
        self.assertEqual(list(target.parent.iterdir()), [target])
        target.unlink()
        self.cli("init", "--with-ping", "--apply")
        self.assertEqual(target.read_bytes(), PING.read_bytes())
        self.assertEqual(self.prod.read_bytes(), before)

    def test_setup_with_ping_refuses_conflicts_before_inventory_writes(self):
        plays = self.lab / "playbooks"
        plays.chmod(0o2750)
        site = plays / "site"
        target = site / "inventory-ping.yml"
        shutil.rmtree(self.all)
        self.prod.unlink()
        site.symlink_to(self.directory)
        self.assertIn("permissions", self.cli("init", "--with-ping", "--apply", ok=False))
        self.assertFalse(target.exists())
        site.unlink()
        site.mkdir(mode=0o750)
        target.symlink_to(self.labfile)
        self.assertIn("without links", self.cli("init", "--with-ping", "--apply", ok=False))
        target.unlink()
        target.write_bytes(b"mine")
        target.chmod(0o640)
        for flags in ([], ["--apply"]):
            self.assertIn("differs from the guide", self.cli("init", "--with-ping", *flags, ok=False))
        self.assertEqual(target.read_bytes(), b"mine")
        self.assertFalse(self.prod.exists())
        self.assertFalse(self.all.exists())

    def test_roundtrip_menu_preview_empty_prod_and_all(self):
        original = self.labfile.read_bytes(), self.prod.read_bytes()
        self.assertIn("already configured", self.cli("init", "--apply"))
        self.assertIn("Plan only", self.cli("move", "lab-alma", "--to", "prod"))
        self.assertEqual(original, (self.labfile.read_bytes(), self.prod.read_bytes()))
        self.assertIn("Cancelled", self.cli(stdin="1\nwrong\n"))
        self.assertEqual(original, (self.labfile.read_bytes(), self.prod.read_bytes()))
        said = self.cli(stdin="1\nlab-alma\n")
        self.assertIn("Moved.", said)
        # What a move does to schedules depends on its direction.
        self.assertIn("No schedule needs a pause, but a move between a scheduled preview and its apply makes that apply refuse.", said)
        self.assertTrue(said.endswith("Lab schedules no longer reach lab-alma. Prod jobs need schedules of their own, "
                                      "for example Prod · Health report.\n"), said)
        self.assertIn("Lab 1   Prod 1   All 2", self.cli("list"))
        self.assertIn("already in Prod", self.cli("move", "lab-alma", "--to", "prod", "--apply"))
        self.assertEqual(set(self.inventory(self.prod)), {"lab-alma"})
        self.assertEqual(set(self.inventory(self.labfile)), {"lab-ubuntu"})
        self.assertEqual(set(self.inventory(self.all)), {"lab-alma", "lab-ubuntu"})
        said = self.cli("move", "lab-alma", "--to", "lab", "--apply")
        self.assertIn("Moved.", said)
        self.assertIn("Pause the Lab schedules first: once lab-alma is in Lab, they reach it.", said)
        for only_to_prod in ("No schedule needs a pause", "schedules of their own"):
            self.assertNotIn(only_to_prod, said)
        self.assertEqual(original, (self.labfile.read_bytes(), self.prod.read_bytes()))
        self.assertEqual(self.inventory(self.prod), {})
        self.assertIn("Lab 2   Prod 0   All 2", self.cli("list"))
        self.assertEqual(len(list(self.directory.glob(".before-move-*"))), 2)
        self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o640 for p in (self.labfile, self.prod)))

    def test_prevents_reenrollment_by_alias_and_address_and_checks_pending(self):
        self.move()
        way_out = [
            "Machines join through Lab only, so nothing was changed on this controller. If that machine is gone, or a new one "
            "replaces it, retire it, then repeat this:",
            f"  sudo bash controller/remove-target.sh --name lab-ubuntu --lab-dir {self.lab}",
            "If it is the same machine, pause the Lab schedules, move it to Lab, repeat this, and move it back with --to prod:",
            f"  python3.12 -I controller/move-target.py move lab-ubuntu --to lab --apply --lab-dir {self.lab}"]
        in_prod = "lab-ubuntu (ubuntu.example.test) is in Prod."
        twin = " If this is another machine with the same host name, give it a name of its own with --name."
        for args, expected in [
                (("--name", "LAB-ubuntu"), [in_prod]), (("--address", "ubuntu.EXAMPLE.test."), [in_prod]),
                (("--name", "lab-ubuntu", "--address", "ubuntu.example.test"), [in_prod]),
                # The same host name at another address can be another machine.
                (("--name", "lab-ubuntu", "--address", "other.test"), [in_prod + twin]),
                # Its alias typed as the address is this machine, which no --name could add.
                (("--address", "lab-ubuntu"), [in_prod]), (("--name", "other", "--address", "lab-ubuntu"), [in_prod])]:
            with self.subTest(args=args):
                self.assertEqual(self.cli("guard", *args, ok=False).splitlines(), expected + way_out)
        # A batch hears of every machine in it that is in Prod.
        self.move("lab-alma")
        output = self.cli("guard", "--address", "other.test", "--address", "lab-ubuntu", "--address", "alma.example.test", ok=False)
        for name in ("lab-ubuntu", "lab-alma"):
            self.assertRegex(output, rf"(?m)^{name} \(\S+\) is in Prod\.$")
            self.assertIn(f"  sudo bash controller/remove-target.sh --name {name} ", output)
            self.assertIn(f"move {name} --to lab --apply", output)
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
        # Groups that a reader made in lab.ini are named with their line, not guessed at.
        lab = self.labfile.read_text()
        for heading in ("[test]", "[Prod-2]"):
            self.labfile.write_text(lab + heading + " # never-display\nlab-ubuntu\n")
            said = self.cli("list", ok=False)
            self.assertIn(f"lab.ini has a group of your own at line {len(lab.splitlines()) + 1}, {heading}.", said)
            self.assertNotIn("never-display", said)
        # Values for a group are no group of the reader's own to take out.
        self.labfile.write_text(lab + "[all:vars]\nmine=1\n")
        self.assertIn(f"Unsupported entry in lab.ini at line {len(lab.splitlines()) + 1}. Review it manually.",
                      self.cli("list", ok=False))
        self.labfile.write_text(lab)
        (self.all / "extra.ini").write_text("unexpected\n")
        self.assertIn("only the original", self.cli("move", "lab-alma", "--to", "prod", "--apply", ok=False))

    @unittest.skipUnless(shutil.which("python3.12"), "needs python3.12, as the printed command does")
    def test_another_administrator_gets_a_command_that_works(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home, programs, owner = Path(temp.name) / "home", Path(temp.name) / "bin", self.lab.owner()
        shutil.copytree(ROOT / "controller", home / "guide/controller")
        programs.mkdir()
        # Until sudo makes it the owner, this account may not enter the lab folder. The owner in turn may not enter
        # the other one's home, so a command that has to read the guide's copy there fails here as on a controller.
        self.lab.chmod(0)
        self.addCleanup(self.lab.chmod, 0o700)
        (programs / "sudo").write_text(f'#!/bin/sh\ntest "$1 $2" = "-u {owner}" || exit 99\nshift 2\n'
                                       f'chmod 0700 "{self.lab}"; chmod 0 "{home}"\n"$@"\nstatus=$?\n'
                                       f'chmod 0700 "{home}"; chmod 0 "{self.lab}"\nexit $status\n')
        (programs / "sudo").chmod(0o755)

        def run(command):
            return subprocess.run(["bash", "-c", command], cwd=home / "guide", text=True, capture_output=True, timeout=60,
                                  env=dict(os.environ, PATH=f"{programs}:{os.environ['PATH']}"))

        def printed(typed):
            """The commands in the refusal of what this account typed in its own copy of the guide."""
            refused = run(f"python3.12 -I controller/move-target.py --lab-dir {self.lab} {typed}")
            first, *commands = refused.stderr.splitlines()
            self.assertEqual((refused.returncode, first), (1, f"{self.lab} belongs to {owner}, who runs this without sudo. "
                                                              "Another administrator runs, in a copy of the guide:"))
            return commands

        [move_it] = printed("move lab-ubuntu --to prod --apply")
        result = run(move_it)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Moved.", result.stdout)
        # The menu's questions cannot be answered that way, so its two steps are printed.
        shown, example = printed("")
        self.assertIn("Lab 1   Prod 1   All 2", run(shown).stdout)
        self.assertIn(" move NAME --to prod --apply < controller/move-target.py", example)
        back = run(example.replace("NAME", "lab-ubuntu").replace("--to prod", "--to lab"))
        self.assertIn("Moved.", back.stdout, back.stderr)
        # With sudo in front of the plain command it is root, who gets the same answer and never works on the files.
        with patch.object(move.os, "geteuid", return_value=0), patch.object(sys, "argv", ["move-target.py", "--lab-dir", str(self.lab), "list"]), \
                self.assertRaisesRegex(SystemExit, f"sudo -u {owner} python3.12 -I - --lab-dir {self.lab} list < "):
            move.main()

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

    def test_vault_files_are_named_and_stop_neither_the_setup_nor_a_move(self):
        # Stage 4's option of one sudo password per target, a folder of files for one of them.
        from ansible.parsing.vault import VaultLib, VaultSecret
        secret = VaultSecret(os.urandom(32))
        folder = self.directory / "host_vars"
        (folder / "lab-alma").mkdir(parents=True)
        for file in ("lab-ubuntu.yml", "lab-alma/vault.yml"):
            (folder / file).write_bytes(VaultLib().encrypt(b"ansible_become_password: private-marker", secret=secret))
        beside = self.lab / "playbooks/baseline/host_vars"
        beside.mkdir(parents=True)
        shutil.copy(folder / "lab-ubuntu.yml", beside)
        # Every file that is not encrypted is still checked, beside the inventory and beside a playbook.
        for path in (folder / "lab-alma/plain.yml", beside / "lab-alma.yml"):
            path.write_text("ansible_port: 2222\n")
            self.assertIn("lab-alma has conflicting connection settings", self.cli("move", "lab-ubuntu", "--to", "prod", ok=False))
            path.unlink()
        for args, done in ((("init", "--apply"), "already configured"), (("move", "lab-ubuntu", "--to", "prod", "--apply"), "Moved.")):
            output = self.cli(*args)
            self.assertIn(done, output)
            self.assertIn("Encrypted, so not checked: inventories/host_vars/lab-alma/vault.yml, "
                          "inventories/host_vars/lab-ubuntu.yml, playbooks/baseline/host_vars/lab-ubuntu.yml.", output)
            self.assertNotIn("private-marker", output)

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

    def add_fixture(self):
        """The real add-target.sh on a lab folder of its own that has Lab, Prod and All."""
        fixture = test_add_target.AddTargetTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.inventory.parent.chmod(0o2750)
        fixture.inventory.chmod(0o640)
        with patch.object(move, "verify"), patch("builtins.print"):
            move.initialize(fixture.inventory.parent, True)
        return fixture

    def test_another_administrators_copy_adds_and_removes_although_the_owner_cannot_read_it(self):
        fixture = self.add_fixture()
        home = fixture.work / "colleague"
        shutil.copytree(ROOT / "controller", home / "guide/controller")
        # Homes are closed to other accounts, so this one is while a command runs as the owner.
        (fixture.bin / "runuser").write_text(
            f'#!/bin/sh\nchmod 0 "{home}"\nshift 3\n"$@"\nstatus=$?\nchmod 0700 "{home}"\nexit $status\n')
        for script, args in (("add-target.sh", ["--address", "alma.example.test", "--group", "enterprise_linux",
                                                "--fingerprint", fixture.key["fingerprint"]]), ("remove-target.sh", [])):
            result = subprocess.run(["bash", str(home / "guide/controller" / script), "--name", "lab-alma", *args,
                                     "--lab-dir", str(fixture.lab), "--known-hosts", str(fixture.known_hosts)],
                                    capture_output=True, text=True, env=fixture.environment(), timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual("lab-alma" in fixture.inventory.read_text(), script == "add-target.sh")

    def test_a_machine_that_is_gone_from_prod_makes_room_with_the_printed_command(self):
        fixture = self.add_fixture()
        self.assertEqual(fixture.add().returncode, 0)
        self.directory = fixture.inventory.parent
        self.move("lab-alma")
        # The cloud gave its address to a new machine, which has a host key of its own.
        new = dict(name="web02", fingerprint=fixture.other_key["fingerprint"], served=fixture.other_key)
        refused = fixture.add(**new)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        [retire] = [line for line in refused.stderr.splitlines() if "remove-target.sh" in line]
        self.assertEqual(retire, f"  sudo bash controller/remove-target.sh --name lab-alma --lab-dir {fixture.lab}")
        result = subprocess.run([*retire.split()[1:], "--known-hosts", str(fixture.known_hosts)], cwd=ROOT, text=True,
                                capture_output=True, env=fixture.environment(), timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = fixture.add(**new)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({name: host[0] for name, host in move.read_pair(self.directory)[1].items()}, {"web02": "lab"})

    def test_real_add_after_promotion_and_production_guard(self):
        fixture = self.add_fixture()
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
        # Under another address and name, its host key still tells which machine it is.
        r = fixture.add(name="alma-by-address", address="same-machine.test")
        self.assertIn(f"same-machine.test answers with the SSH host key of lab-alma ({test_add_target.TEST_NET}.12), "
                      "which is in Prod.", r.stdout)
        self.assertEqual((r.returncode, fixture.state()), (1, before))
        r = fixture.add(name="third", address="third.test", group="ubuntu", served=fixture.other_key,
                        fingerprint=fixture.other_key["fingerprint"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("third is in Lab now, so scheduled Lab jobs reach it. Move it to Prod when it is in use:", r.stdout)
        self.assertEqual(set(self.inventory(self.directory / "all")), {"third", "lab-alma"})
        before = fixture.state()
        fourth = fixture.make_key("fourth")
        r = fixture.add(name="THIRD", address="other.test", fingerprint=fourth["fingerprint"], served=fourth)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Duplicate alias or address", r.stderr)
        self.assertEqual(before, fixture.state())
