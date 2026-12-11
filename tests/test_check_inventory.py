"""Check the seeded names and API binding separately from real, local Ansible listings."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_inventory", ROOT / "controller/check-inventory.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class CheckInventoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.lab = Path(folder.name)
        (self.lab / "inventories").mkdir()
        shutil.copy(ROOT / "ansible.cfg", self.lab)
        shutil.copytree(ROOT / "playbooks", self.lab / "playbooks")
        (self.lab / checker.INVENTORY).write_text("[lab]\nold\nnew ansible_host=new.example.test\n[elsewhere]\nother\n")
        self.template = dict(name="Ping", id=1, inventory_id=2, repository_id=3, playbook=checker.PING,
                             task_params={"limit": ["lab"]}, arguments="[]", app="ansible")
        self.inventory = dict(id=2, type="file", repository_id=3, inventory=checker.INVENTORY)
        self.client = Mock()
        self.client.call.side_effect = lambda method, path: {
            "/project/1/templates": [self.template],
            "/project/1/environment": [{"id": 5, "json": '{"ansible_host":"former.example.test"}'}],
            "/project/1/inventory/2": self.inventory,
            "/project/1/repositories": [{"id": 3, "git_url": str(self.lab)}],
        }[path]

    def cli(self, lab, program, *args):
        return subprocess.run([program, "-i", checker.INVENTORY, *args], capture_output=True, text=True, cwd=lab,
                              timeout=60, env=dict(os.environ, ANSIBLE_CONFIG=str(lab / "ansible.cfg")))

    def test_distinguish_static_wrong_repository_and_two_limits(self):
        self.inventory.update(type="static")
        with self.assertRaisesRegex(checker.SelectionError, "File inventory"):
            checker.ping_settings(self.client, 1, self.lab)
        self.inventory.update(type="file", repository_id=4)
        with self.assertRaisesRegex(checker.SelectionError, "another inventory"):
            checker.ping_settings(self.client, 1, self.lab)
        self.inventory.update(repository_id=3)
        self.template.update(arguments=json.dumps(["--limit", "old"]))
        with self.assertRaisesRegex(checker.SelectionError, "two limits"):
            checker.ping_settings(self.client, 1, self.lab)

    def test_connection_override_in_template_variables_is_flagged(self):
        self.template["environment_ids"] = [5]
        with self.assertRaisesRegex(checker.SelectionError, "overrides"):
            checker.ping_settings(self.client, 1, self.lab)

    def test_existing_and_new_then_filtered_and_stale(self):
        expected = [("new", "new.example.test"), ("old", None)]
        with unittest.mock.patch("builtins.print") as say:
            checker.check(self.lab, *checker.ping_settings(self.client, 1, self.lab), expected, cli=self.cli)
            say.assert_any_call("new — selected")
            self.template.update(task_params={"limit": ["old"]})
            with self.assertRaises(checker.SelectionError):
                checker.check(self.lab, *checker.ping_settings(self.client, 1, self.lab),
                              expected + [("other", None), ("missing", None)], cli=self.cli)
            say.assert_any_call("new — excluded by the Ping Limit")
            say.assert_any_call("other — outside lab, check [lab:children]")
            say.assert_any_call("missing — missing from inventory")
            with self.assertRaises(checker.SelectionError):
                checker.check(self.lab, checker.PING, "lab", [("new", "old.example.test")], cli=self.cli)
            self.assertIn("connection conflict", str(say.call_args))
