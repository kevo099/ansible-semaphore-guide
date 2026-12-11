"""Run the real pinned CLI. Guarded lessons use a harmless local debug task."""
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class LabSelectionTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name)
        self.lab = self.home / "lab"
        shutil.copytree(ROOT / "playbooks", self.lab / "playbooks")
        shutil.copy(ROOT / "ansible.cfg", self.lab)
        self.inv = self.lab / "test.ini"
        self.initial = ("[lab]\nalpha ansible_connection=local ansible_host=first.example.test\n"
                        "bravo ansible_connection=local\n[other]\noutside ansible_connection=local\n")
        self.inv.write_text(self.initial)
        for path in ("baseline/baseline.yml", "patching/patch.yml"):
            lesson = self.lab / "playbooks" / path
            play, = yaml.safe_load(lesson.read_text())
            play["pre_tasks"] = play["pre_tasks"][:1]
            play["tasks"] = [{"name": "Test marker", "ansible.builtin.debug": {"msg": "target reached"}},
                             {"name": "Simulate failure", "ansible.builtin.fail": {"msg": "failed preview"},
                              "when": "inventory_hostname == (fail_on | default(''))"}]
            lesson.write_text(yaml.safe_dump([play], sort_keys=False))

    def job(self, *options, lesson="patching/patch.yml", limit="lab", ok=True, **env):
        environment = dict(os.environ, HOME=str(self.home), ANSIBLE_CONFIG=str(self.lab / "ansible.cfg"))
        result = subprocess.run(["ansible-playbook", "-i", "test.ini", "playbooks/" + lesson, "--limit", limit, *options],
                                env={**environment, **env}, cwd=self.lab, capture_output=True, text=True, timeout=60)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, ok, output)
        return output

    def test_real_outside_host_cannot_make_an_empty_job_green(self):
        for lesson in ("baseline/ping.yml", "patching/patch.yml", "baseline/baseline.yml", "operations/report.yml"):
            with self.subTest(lesson=lesson):
                self.assertIn("Zero lab hosts", self.job(limit="outside", lesson=lesson, ok=False))
        self.assertIn("host pattern", self.job(limit="alpha,typo", lesson="baseline/ping.yml", ok=False))

    def test_explicit_list_cannot_silently_drop_a_valid_alias(self):
        self.assertIn("outside lab", self.job(limit="alpha,outside", lesson="baseline/ping.yml", ok=False))

    def test_extra_vars_and_partial_previews_cannot_reuse_a_receipt(self):
        self.job("--check")
        self.assertIn("Missing or different", self.job("-e", "ansible_host=changed.example.test", ok=False))
        self.assertIn("complete preview", self.job("--check", "--tags", "always", ok=False))
        self.assertIn("Missing or different", self.job(ok=False))

    def test_serial_full_selection_and_single_use(self):
        self.assertIn("Missing or different", self.job(ok=False))
        self.assertIn("Saved patch preview for 2", self.job("--check", "--diff"))
        self.assertIn("Preview matched", self.job())
        self.assertIn("Missing or different", self.job(ok=False))

    def test_private_receipt_and_concurrent_runs(self):
        self.job("--check")
        folder = self.home / ".ansible/lab-previews"
        receipt, = folder.glob("*-patch")
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        self.assertRegex(receipt.read_text(), "^[0-9a-f]{64}$")
        with receipt.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("job is in progress", self.job(ok=False))
        self.assertTrue(receipt.exists())
        self.assertIn("Preview matched", self.job())

    def test_changes_to_later_batches_stop_before_the_first_task(self):
        for changed in (self.initial.replace("[other]", "charlie ansible_connection=local\n[other]"),
                        self.initial.replace("bravo ", "bravo ansible_host=other.example.test "),
                        self.initial.replace("bravo ", "bravo ansible_port=2002 ")):
            self.inv.write_text(self.initial)
            self.job("--check")
            self.inv.write_text(changed)
            output = self.job(ok=False)
            self.assertIn("Missing or different", output)
            self.assertNotIn("target reached", output)

    def test_failed_second_batch_clears_the_previous_preview(self):
        self.job("--check")
        self.assertIn("failed preview", self.job("--check", "-e", "fail_on=bravo", ok=False))
        self.assertIn("Missing or different", self.job(ok=False))

    def test_baseline_preview_requires_matching_scope_source_and_plugin(self):
        lesson = "baseline/baseline.yml"
        self.job("--check", lesson=lesson, limit="alpha")
        self.assertIn("Missing or different", self.job(lesson=lesson, ok=False))
        self.assertIn("Missing or different", self.job(limit="alpha", ok=False))
        self.job("--check", lesson=lesson, limit="alpha")
        self.assertIn("Preview matched", self.job(lesson=lesson, limit="alpha"))
        self.job("--check", lesson=lesson)
        with (self.lab / "playbooks" / lesson).open("a") as stream:
            stream.write("\n# Changed lesson\n")
        self.assertIn("Missing or different", self.job(lesson=lesson, ok=False))
        empty = self.lab / "empty.cfg"
        empty.write_text("[defaults]\n")
        self.assertIn("lab_selection callback", self.job(lesson=lesson, ANSIBLE_CONFIG=str(empty), ok=False))
