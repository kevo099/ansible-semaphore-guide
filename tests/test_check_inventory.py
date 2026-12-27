"""Check the seeded names and API binding separately from real, local Ansible listings."""
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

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
        self.template.update(arguments="[]", task_params={"limit": ["lab", "old"]})
        with self.assertRaisesRegex(checker.SelectionError, "every machine in lab"):
            checker.ping_settings(self.client, 1, self.lab)

    def test_inventory_prompt_warns_that_only_the_saved_default_is_checked(self):
        self.template["task_params"]["allow_override_inventory"] = True
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            checker.ping_settings(self.client, 1, self.lab, preflight=True)
        self.assertIn("saved defaults only", output.getvalue())

    def test_connection_override_in_template_variables_is_flagged(self):
        self.template["environment_ids"] = [5]
        with self.assertRaisesRegex(checker.SelectionError, "overrides"):
            checker.ping_settings(self.client, 1, self.lab)

    def test_explicit_project_and_token_cannot_fall_back_to_a_local_check(self):
        seed = Mock()
        seed.log_in.side_effect = SystemExit("not authorized")
        with patch.object(checker.importlib.util, "module_from_spec", return_value=seed), \
                patch.object(checker.importlib.util, "spec_from_file_location", return_value=Mock()):
            seed.Client.return_value.token = None
            with self.assertRaisesRegex(checker.SelectionError, "requested Semaphore"):
                checker.settings(self.lab, 3)
            seed.Client.return_value.token = "test"
            with self.assertRaisesRegex(checker.SelectionError, "requested Semaphore"):
                checker.settings(self.lab, None)

    def test_inventory_process_does_not_inherit_the_semaphore_token(self):
        with patch.dict(os.environ, {"SEMAPHORE_API_TOKEN": "test-value"}), patch.object(subprocess, "run") as run:
            checker.service_cli(self.lab, "ansible-inventory", "--list")
            self.assertNotIn("SEMAPHORE_API_TOKEN", run.call_args.kwargs["env"])
            self.assertNotIn("test-value", str(run.call_args.args))

    def test_preflight_stops_before_project_access_on_controller_failure(self):
        for result in (subprocess.CompletedProcess([], 1, "private-data"),
                       subprocess.CompletedProcess([], 0, '{"passed":true,"checks":{"ssh":false}}'),
                       subprocess.CompletedProcess([], 0, '{"passed":true,"checks":{}}'),
                       subprocess.TimeoutExpired("controller", 60)):
            with self.subTest(result=result), patch.object(checker.os, "geteuid", return_value=0), \
                    patch.object(checker.sys, "argv", ["check-inventory.py", "--preflight"]), \
                    patch.object(checker, "settings") as settings, \
                    patch.object(subprocess, "run", side_effect=[result]) as run, \
                    patch.dict(os.environ, {"SEMAPHORE_API_TOKEN": "private-token"}):
                with self.assertRaisesRegex(SystemExit, "Controller readiness failed") as refused:
                    checker.main()
                settings.assert_not_called()
                self.assertNotIn("private-data", str(refused.exception))
                self.assertNotIn("SEMAPHORE_API_TOKEN", run.call_args.kwargs["env"])
                self.assertIn("-I", run.call_args.args[0])

    def test_preflight_rejects_ambiguous_expectations_before_login(self):
        for args in (["--expect", "old="], ["--expect", "old", "--expect", "old=example.test"]):
            with patch.object(checker.os, "geteuid", return_value=0), patch.object(checker, "check_controller") as ready, \
                    patch.object(checker.sys, "argv", ["check-inventory.py", "--preflight", *args]), \
                    patch.object(checker.sys, "stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    checker.main()
                self.assertEqual(error.exception.code, 2)
                ready.assert_not_called()

    def test_preflight_disallows_local_login_fallback(self):
        seed = Mock()
        seed.Client.return_value.token = None
        seed.log_in.side_effect = SystemExit("login problem")
        with patch.object(checker.importlib.util, "module_from_spec", return_value=seed), \
                patch.object(checker.importlib.util, "spec_from_file_location", return_value=Mock()), \
                patch("builtins.print") as say:
            self.assertEqual(checker.settings(self.lab, None), (checker.PING, "lab"))
            # Its way on works as printed: through sudo a token in the environment would be gone.
            [message] = say.call_args.args
            self.assertIn("the installer's admin password does not log in to Semaphore", message)
            self.assertTrue(message.endswith(": sudo python3.12 -I controller/check-inventory.py --preflight"), message)
            self.assertNotIn("SEMAPHORE_API_TOKEN", message)
            # A stopped Semaphore is not a changed password.
            seed.log_in.side_effect = OSError("Connection refused")
            self.assertEqual(checker.settings(self.lab, None), (checker.PING, "lab"))
            [message] = say.call_args.args
            self.assertTrue(message.startswith("Checked the inventory only: Semaphore did not answer.\n"), message)
            with self.assertRaisesRegex(checker.SelectionError, "working Semaphore login"):
                checker.settings(self.lab, None, preflight=True)
            self.assertTrue(seed.log_in.call_args.kwargs["ask"])

    def test_preflight_combines_readiness_and_exact_saved_selection(self):
        config = self.lab / "config.json"
        config.write_text(json.dumps({"env_vars": {"ANSIBLE_SSH_ARGS": (
            "-o ControlMaster=auto -o ControlPersist=60s "
            "-o UserKnownHostsFile=/etc/semaphore/known_hosts -o StrictHostKeyChecking=yes")}}))
        cli = self.cli
        real_check = checker.check
        def listing(*args, **kwargs):
            return real_check(*args, cli=cli, **kwargs)
        args = ["check-inventory.py", "--lab-dir", str(self.lab), "--preflight", "--project-id", "1",
                "--expect", "old", "--expect", "new=new.example.test"]
        report = subprocess.CompletedProcess([], 0, '{"passed":true,"checks":{"ssh":true}}')
        seed = Mock()
        seed.Client.return_value = self.client
        original_run = subprocess.run
        def simulate(command, **kwargs):
            if command[0] == checker.sys.executable:
                return report
            return original_run(command, **kwargs)
        with patch.object(checker, "CONFIG", config), patch.object(checker.os, "geteuid", return_value=0), \
                patch.object(checker.sys, "argv", args), \
                patch.object(checker.importlib.util, "module_from_spec", return_value=seed), \
                patch.object(checker.importlib.util, "spec_from_file_location", return_value=Mock()), \
                patch.object(checker, "check", side_effect=listing), patch.object(subprocess, "run", side_effect=simulate), \
                patch.object(checker, "has_host_key", return_value=True) as key, patch("builtins.print") as say:
            checker.main()
            self.assertEqual([call.args[0] for call in key.call_args_list], ["old", "new.example.test"])
            self.assertIn("Preflight passed", str(say.call_args))
            self.assertTrue(all(call.args[0] == "GET" for call in self.client.call.call_args_list))

    def test_preflight_requires_the_guide_trust_file_and_no_conflicting_ssh_arguments(self):
        config = self.lab / "config.json"
        report = subprocess.CompletedProcess([], 0, '{"passed":true,"checks":{"ssh":true}}')
        trust = "-o UserKnownHostsFile=/etc/semaphore/known_hosts -o StrictHostKeyChecking=yes"
        with patch.object(checker, "CONFIG", config), patch.object(subprocess, "run", return_value=report):
            for env in ({"ANSIBLE_SSH_ARGS": trust.replace("known_hosts", "different")},
                        {"ANSIBLE_SSH_ARGS": "-o StrictHostKeyChecking=no " + trust},
                        {"ANSIBLE_SSH_ARGS": trust, "ANSIBLE_SSH_EXTRA_ARGS": "custom"}):
                config.write_text(json.dumps({"env_vars": env}))
                with self.assertRaisesRegex(checker.SelectionError, "custom SSH settings"):
                    checker.check_controller()

    def test_preflight_matches_launch_guard_for_named_hosts_outside_lab(self):
        with patch.object(checker, "has_host_key", return_value=True):
            with self.assertRaisesRegex(checker.SelectionError, "named host in Limit is outside lab"):
                checker.check(self.lab, checker.PING, "old,other", [("old", None)], cli=self.cli, preflight=True)

    def test_preflight_stops_on_extra_missing_excluded_and_untrusted_hosts(self):
        for limit, expected, key, reason in [
                ("lab", [("old", None)], True, "unexpected host"),
                ("lab", [], True, "outside lab"),
                ("old", [("old", None), ("new", None)], True, "excluded by the Ping Limit"),
                ("old", [("old", None), ("absent", None)], True, "missing from inventory"),
                ("old", [("old", "former.example.test")], True, "connection conflict"),
                ("old", [("old", None)], False, "no usable SSH host key")]:
            with self.subTest(reason=reason), patch("builtins.print") as say, \
                    patch.object(checker, "has_host_key", return_value=key):
                with self.assertRaisesRegex(checker.SelectionError, "Preflight failed"):
                    checker.check(self.lab, checker.PING, limit, expected, cli=self.cli, preflight=True)
                self.assertIn(reason, str(say.call_args_list))
                self.assertNotIn("Preflight passed", str(say.call_args_list))
        with patch.object(checker, "has_host_key") as key, patch("builtins.print"):
            checker.check(self.lab, checker.PING, "lab", [("old", None)], cli=self.cli)
            key.assert_not_called()

    def test_preflight_rejects_unreadable_vault_and_ssh_overrides(self):
        cli = Mock(side_effect=[subprocess.CompletedProcess([], 0, "hosts (1):\nold\n"),
                                subprocess.CompletedProcess([], 1, "", "Vault decrypt error private-value")])
        with self.assertRaisesRegex(checker.SelectionError, "encrypted destinations") as refused:
            checker.check(self.lab, checker.PING, "lab", [], cli=cli, preflight=True)
        self.assertNotIn("private-value", str(refused.exception))
        (self.lab / checker.INVENTORY).write_text("[lab]\nold ansible_ssh_extra_args=private-value\n")
        with patch("builtins.print") as say, patch.object(checker, "has_host_key") as key:
            with self.assertRaisesRegex(checker.SelectionError, "Preflight failed"):
                checker.check(self.lab, checker.PING, "lab", [], cli=self.cli, preflight=True)
            key.assert_not_called()
            self.assertNotIn("private-value", str(say.call_args_list))
        self.template["environment_ids"] = [5]
        self.client.call.side_effect = lambda method, path: {
            "/project/1/templates": [self.template], "/project/1/inventory/2": self.inventory,
            "/project/1/repositories": [{"id": 3, "git_url": str(self.lab)}],
            "/project/1/environment": [{"id": 5, "json": '{"ansible_ssh_args":"private-value"}'}],
        }[path]
        with self.assertRaisesRegex(checker.SelectionError, "overrides"):
            checker.ping_settings(self.client, 1, self.lab, preflight=True)

    def test_local_key_lookup_uses_service_account_and_never_prints_keys(self):
        with patch.dict(os.environ, {"SEMAPHORE_API_TOKEN": "test-value"}), \
                patch.object(subprocess, "run") as run, patch("builtins.print") as say:
            self.assertFalse(checker.has_host_key("-invalid"))
            run.assert_not_called()
            key = b"example.test ED25519 SHA256:private\n"
            for data, ok in [(b"# match\n" + key, True), (b"", False), (b"example.test key malformed\n", False),
                             (key + b"@revoked name key private\n", False),
                             (key + b"# Host example.test found: line 2 REVOKED\n" + key, False),
                             (b"# Host example.test found: line 1 CA\n" + key, False)]:
                run.return_value = subprocess.CompletedProcess([], 0, data)
                self.assertEqual(checker.has_host_key("example.test"), ok)
            self.assertEqual(run.call_args.args[0], ["runuser", "-u", "semaphore", "--", "ssh-keygen",
                                                     "-F", "example.test", "-l", "-E", "sha256",
                                                     "-f", "/etc/semaphore/known_hosts"])
            self.assertNotIn("SEMAPHORE_API_TOKEN", run.call_args.kwargs["env"])
            say.assert_not_called()

    def test_alias_only_check_reports_port_conflicts_and_disconnected_groups(self):
        (self.lab / checker.INVENTORY).write_text("[lab]\nold ansible_port=2222\n[other]\nextra\n")
        with patch("builtins.print") as say:
            with self.assertRaises(checker.SelectionError):
                checker.check(self.lab, checker.PING, "lab", [], cli=self.cli)
            self.assertIn("1 inventory host(s) outside lab", str(say.call_args_list))
            self.assertIn("connection conflict", str(say.call_args_list))

    def test_existing_and_new_then_filtered_and_stale(self):
        expected = [("new", "new.example.test"), ("old", None)]
        with unittest.mock.patch("builtins.print") as say:
            checker.check(self.lab, *checker.ping_settings(self.client, 1, self.lab), expected, cli=self.cli)
            say.assert_any_call("new: selected")
            self.template.update(task_params={"limit": ["old"]})
            with self.assertRaises(checker.SelectionError):
                checker.check(self.lab, *checker.ping_settings(self.client, 1, self.lab),
                              expected + [("other", None), ("missing", None)], cli=self.cli)
            say.assert_any_call("new: excluded by the Ping Limit")
            say.assert_any_call("other: outside lab, check [lab:children]")
            say.assert_any_call("missing: missing from inventory")
            with self.assertRaises(checker.SelectionError):
                checker.check(self.lab, checker.PING, "lab", [("new", "old.example.test")], cli=self.cli)
            self.assertIn("connection conflict", str(say.call_args))
