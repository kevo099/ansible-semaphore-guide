"""Exercise the shell wrappers without touching SSH, sudo or a real inventory."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ProdGuardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = Path(directory.name) / "lab with spaces"
        self.inv = self.lab / "inventories"
        self.inv.mkdir(parents=True)
        (self.inv / "lab.ini").write_text("[ubuntu]\n")
        (self.inv / "lab.ini").chmod(0o640)
        self.trust = self.lab / "known_hosts"
        self.trust.touch()
        self.bin = self.lab / "bin"
        self.bin.mkdir()
        self.called = self.lab / "unexpected"
        for program in ("ssh", "scp", "ssh-keyscan", "ssh-keygen", "sudo"):
            self.stub(program, 'touch "$UNEXPECTED"; exit 1')
        self.stub("id", 'echo "$FAKE_UID"')
        self.stub("stat", 'test "$2" = %U || exit 1; echo editor')
        self.stub("runuser", 'test "$2" = editor || exit 1; shift 3; export AS_EDITOR=1; exec "$@"')
        # Verify the lock with a separate open file description, then stop at the guard.
        self.stub("python3.12", 'test "$FAKE_UID" != 0 || test "$AS_EDITOR" = 1 || exit 1\n'
                                'if flock -n -x "$LOCK" true; then exit 1; fi\n'
                                'printf "%s\\n" "$@"\nexit 53')

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)

    def refused(self, operation, args, expected):
        onboarding = operation == "onboard"
        command = ["bash", str(ROOT / "controller" / (operation + "-target.sh")), "--lab-dir", str(self.lab), *args]
        if not onboarding:
            command.extend(["--known-hosts", str(self.trust)])
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", UNEXPECTED=str(self.called),
                   FAKE_UID="1000" if onboarding else "0", LOCK=str(self.lab if onboarding else self.inv))
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 53, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["-I", str(ROOT / "controller/move-target.py"), "guard",
                                                      "--lab-dir", str(self.lab), *expected])
        self.assertFalse(self.called.exists())

    def test_whole_batch_checked_before_first_login(self):
        (self.inv / "prod.ini").touch(0o640)
        self.refused("onboard", ["admin@one.test", "admin@two.test"],
                     ["--address", "one.test", "--address", "two.test"])
        self.refused("onboard", ["--name", "host", "admin@one.test"],
                     ["--name", "host", "--address", "one.test"])

    def test_broken_prod_link_and_interrupted_move_still_run_guard(self):
        for filename in ("prod.ini", ".move-pending"):
            with self.subTest(filename=filename):
                marker = self.inv / filename
                marker.symlink_to("missing")
                expected = ["--name", "host", "--address", "one.test"]
                self.refused("add", [*expected, "--group", "ubuntu", "--fingerprint", "SHA256:sample"], expected)
                self.refused("remove", ["--name", "host"], ["--name", "host"])
                self.refused("onboard", ["admin@one.test"], ["--address", "one.test"])
                marker.unlink()

    def test_never_load_guard_as_root(self):
        (self.inv / "prod.ini").touch(0o640)
        self.stub("stat", "echo root")
        for operation in ("add", "remove"):
            cmd = ["bash", str(ROOT / "controller" / (operation + "-target.sh")), "--name", "host",
                   "--lab-dir", str(self.lab), "--known-hosts", str(self.trust)]
            if operation == "add":
                cmd.extend(["--address", "one.test", "--group", "ubuntu", "--fingerprint", "SHA256:sample"])
            result = subprocess.run(cmd, text=True, capture_output=True, timeout=10,
                                    env=dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_UID="0"))
            self.assertEqual(result.returncode, 1)
            self.assertIn("non-root editor", result.stdout)
