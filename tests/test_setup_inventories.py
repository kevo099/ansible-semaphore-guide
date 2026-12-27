"""Exercise one-time inventory setup against the updater's offline Semaphore stand-in."""

import contextlib
import copy
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

from test_organize_tabs import project
from test_update_controller import LAB, load

setup = load("setup-inventories")
TEMPLATE = "Ping by inventory"
PLAY = "playbooks/site/inventory-ping.yml"


def controller():
    fake = project()
    fake.inventories[0].update(project_id=1, ssh_key_id=2, become_key_id=5)
    fake.keys = [{"id": 2, "name": "Target SSH key", "type": "ssh", "project_id": 1},
                 {"id": 5, "name": "Target sudo password", "type": "login_password", "project_id": 1}]
    fake.environments[0].update(json="{}", env="{}", project_id=1)
    fake.tasks = []
    call = fake.call

    def with_tasks(method, path, body=None):
        if method == "GET" and path == "/project/1/tasks":
            return fake.tasks
        return call(method, path, body)

    fake.call = with_tasks
    return fake


class EditorTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.lab = str(Path(root.name).resolve())
        editor = SimpleNamespace(pw_uid=1001, pw_gid=1001, pw_dir="/var/empty")
        service = SimpleNamespace(pw_uid=302, pw_gid=Path(self.lab).stat().st_gid)
        self.owner = self.enterContext(mock.patch.object(setup.pwd, "getpwuid", return_value=editor))
        self.enterContext(mock.patch.object(setup.pwd, "getpwnam", return_value=service))
        self.run = self.enterContext(mock.patch.object(setup.subprocess, "run"))
        self.run.return_value.returncode = 0

    def test_only_editor_writes_and_no_child_gets_api_credentials(self):
        with mock.patch.dict(os.environ, SEMAPHORE_API_TOKEN="test-token"):
            setup.files(self.lab, False)
            self.run.assert_called_once()
            self.assertNotIn("--apply", self.run.call_args.args[0])
            self.run.reset_mock()
            setup.files(self.lab, True)
        editor, *checks = self.run.call_args_list
        self.assertEqual(editor.args[0][3:], ["init", "--with-ping", "--lab-dir", self.lab, "--apply"])
        self.assertEqual(editor.kwargs["user"], 1001)
        self.assertEqual(editor.kwargs["group"], 1001)
        self.assertEqual(len(checks), 4)
        for check in checks:
            self.assertEqual(check.kwargs["user"], 302)
            self.assertEqual(check.args[0][:2], ["/usr/bin/test", "-r"])
        for call in self.run.call_args_list:
            self.assertEqual(call.kwargs["extra_groups"], [])
            self.assertNotIn("SEMAPHORE_API_TOKEN", call.kwargs["env"])
            self.assertEqual(call.kwargs["stdin"], setup.subprocess.DEVNULL)

    def test_refuses_root_service_and_shared_writable_tree(self):
        for uid in (0, 302):
            self.owner.return_value.pw_uid = uid
            with self.assertRaises(SystemExit):
                setup.files(self.lab, True)
        self.owner.return_value.pw_uid = 1001
        Path(self.lab).chmod(0o770)
        with self.assertRaises(SystemExit):
            setup.files(self.lab, True)
        self.run.assert_not_called()

    def test_a_lab_folder_whose_owner_has_no_account_any_more_comes_with_the_repair(self):
        self.owner.side_effect = KeyError("getpwuid(): uid not found: 54321")
        with self.assertRaisesRegex(SystemExit, f"^The account that owned {self.lab} no longer exists. Give the folder to an "
                                                f"administrator, then run this again: sudo chown -Rh ADMIN {self.lab}$"):
            setup.files(self.lab, True)
        self.run.assert_not_called()

    def test_a_refusal_of_the_files_step_adds_no_cause_of_its_own(self):
        self.run.return_value.returncode = 1
        with self.assertRaisesRegex(SystemExit, "^The message above says why. Semaphore was unchanged.$"):
            setup.files(self.lab, True)
        self.run.assert_called_once()

    def test_unreadable_playbook_stops_registration(self):
        self.run.side_effect = [SimpleNamespace(returncode=code) for code in (0, 0, 0, 0, 1)]
        with self.assertRaisesRegex(SystemExit, "cannot read playbooks/site"):
            setup.files(self.lab, True)


class SetupInventoriesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.backup = Path(temp.name) / "backups"
        self.enterContext(mock.patch.object(setup.seed, "BACKUP_DIR", self.backup))
        self.files = self.enterContext(mock.patch.object(setup, "files"))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def configure(self, fake, apply=True, project_id=None):
        self.files.reset_mock()
        fake.calls.clear()
        setup.configure(fake, fake.user, LAB, project_id, apply)
        self.files.assert_called_once_with(LAB, apply)

    def said(self, fake, **options):
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.configure(fake, **options)
        return shown.getvalue()

    def blocked(self, fake):
        with self.assertRaises(SystemExit):
            self.configure(fake)
        self.files.assert_not_called()
        self.assertEqual(fake.writes(), [])

    def test_preview_then_apply_preserves_existing_settings_and_repeats_without_writes(self):
        fake = controller()
        fake.named("Ping").update(description="Local notes")
        fake.add_schedule("Ping", "Paused check")["active"] = False
        original = copy.deepcopy(fake.templates)
        lab = dict(fake.inventories[0])
        kept = copy.deepcopy((fake.views, fake.schedules, fake.keys, fake.environments))
        self.configure(fake, apply=False)
        self.assertEqual(fake.writes(), [])
        self.assertFalse(self.backup.exists())
        self.configure(fake)
        self.assertCountEqual([(m, p) for m, p, _ in fake.writes()],
                              [("PUT", "/project/1/inventory/4"), ("POST", "/project/1/inventory"),
                               ("POST", "/project/1/inventory"), ("POST", "/project/1/templates")])
        self.assertEqual((fake.views, fake.schedules, fake.keys, fake.environments), kept)
        self.assertEqual({i: fake.templates[i] for i in original}, original)
        by_name = {item["name"]: item for item in fake.inventories}
        self.assertEqual(by_name["Lab"], dict(lab, name="Lab"))
        for name, path in (("Prod", "inventories/prod.ini"), ("All", "inventories/all")):
            inventory = by_name[name]
            self.assertEqual((inventory["type"], inventory["inventory"], inventory["repository_id"],
                              inventory["ssh_key_id"]), ("file", path, 3, 2))
            self.assertFalse(inventory.get("become_key_id"))
        ping = fake.named(TEMPLATE)
        self.assertEqual((ping["app"], ping["playbook"], ping["repository_id"], ping["inventory_id"]),
                         ("ansible", PLAY, 3, 4))
        self.assertEqual(ping["task_params"], {"allow_override_inventory": True})
        self.assertEqual(ping["environment_ids"], [fake.environments[0]["id"]])
        self.assertEqual(json.loads(ping["arguments"]), [])
        self.assertFalse(ping.get("allow_override_args_in_task") or ping.get("survey_vars") or ping.get("vaults"))
        self.configure(fake, project_id=1)
        self.assertEqual(fake.writes(), [])
        self.assertEqual((len(fake.inventories), len(fake.templates)), (3, len(original) + 1))
        check = load("check-inventory")
        self.assertEqual(check.ping_settings(fake, 1, Path(LAB), preflight=True), (check.PING, "lab"))

    def test_the_end_names_what_jobs_on_prod_still_need(self):
        fake = controller()
        self.assertNotIn("Next", self.said(fake, apply=False))
        done = "Verified Lab, Prod, All and Ping by inventory. No jobs launched.\n"
        credentials = ("  In Semaphore, under Inventory -> Prod -> Sudo Credentials, choose the key with the sudo password of "
                       "those machines.\n")
        jobs = "  Add the tab Prod with its jobs: sudo bash controller/update-controller.sh --apply"
        self.assertTrue(self.said(fake).endswith(f"{done}Next, for jobs on Prod:\n{credentials}{jobs}\n"))
        # Each step is named until it is done, and with the options that the updater needs too.
        next(i for i in fake.inventories if i["name"] == "Prod")["become_key_id"] = 5
        self.assertTrue(self.said(fake, project_id=1).endswith(f"{done}Next, for jobs on Prod:\n{jobs} --project-id 1\n"))
        found = setup.seed.read_for_renames(fake, setup.seed.resolve(fake, setup.seed.PROJECT_NAME, LAB), fake.user)
        setup.seed.apply_update(fake, found, setup.seed.plan_for(found), self.backup)
        self.assertTrue(self.said(fake).endswith(done))

    def test_no_sudo_key_is_asked_for_where_every_machine_has_its_own_password_in_vault(self):
        fake = controller()
        fake.inventories[0].pop("become_key_id")
        said = self.said(fake)
        self.assertIn("Next, for jobs on Prod:\n  Add the tab Prod", said)
        self.assertNotIn("Sudo Credentials", said)

    def test_duplicate_project_names_require_explicit_selection(self):
        fake = controller()
        fake.add_project(fake.projects[0]["name"])
        self.blocked(fake)
        self.configure(fake, project_id=1)
        self.assertEqual(fake.named(TEMPLATE)["project_id"], 1)
        self.assertTrue(all(path.startswith("/project/1/") for _, path, _ in fake.writes()))

    def test_retry_after_template_failure_only_creates_the_missing_template(self):
        fake = controller()
        fake.refuse = lambda m, p: (503, "retry") if (m, p) == ("POST", "/project/1/templates") else None
        with self.assertRaises(SystemExit):
            self.configure(fake)
        self.assertEqual(len(fake.inventories), 3)
        fake.refuse = lambda *_: None
        self.configure(fake)
        self.assertEqual([(m, p) for m, p, _ in fake.writes()], [("POST", "/project/1/templates")])
        self.assertEqual(sum(t["name"] == TEMPLATE for t in fake.templates.values()), 1)

    def test_unconfirmed_rename_stops_setup(self):
        fake = controller()
        fake.ignore_put = lambda path: path.endswith("/inventory/4")
        with self.assertRaises(SystemExit):
            self.configure(fake)
        self.assertEqual([(m, p) for m, p, _ in fake.writes()], [("PUT", "/project/1/inventory/4")])

    def test_success_response_does_not_replace_checking_the_saved_inventory(self):
        fake = controller()
        call = fake.call

        def ignore_post(method, path, body=None):
            if method == "POST" and path == "/project/1/inventory":
                return dict(body, id=fake.new_id())
            return call(method, path, body)

        with mock.patch.object(fake, "call", side_effect=ignore_post) as api, self.assertRaises(SystemExit):
            self.configure(fake)
        self.assertEqual([c.args[2]["name"] for c in api.call_args_list if c.args[0] == "POST"], ["Prod"])

    def test_project_drift_during_file_validation_stops_before_api_writes(self):
        fake = controller()
        self.files.side_effect = lambda *_: fake.inventories[0].update(become_key_id=9)
        with self.assertRaises(SystemExit):
            self.configure(fake)
        self.assertEqual(fake.writes(), [])

    def test_editor_failure_leaves_the_project_alone(self):
        fake = controller()
        self.files.side_effect = SystemExit("conflicting playbook")
        with self.assertRaisesRegex(SystemExit, "conflicting playbook"):
            self.configure(fake)
        self.assertEqual(fake.writes(), [])

    def test_wrong_project_permissions_or_ssh_credentials_stop_before_files(self):
        for case in ("runner", "wrong repository", "missing Lab", "missing key", "wrong key type", "empty key",
                     "running task", "active schedule", "custom Lab"):
            fake = controller()
            if case == "runner":
                fake.user["admin"], fake.role = False, "task_runner"
            elif case == "wrong repository":
                fake.repositories[0]["git_url"] = "/opt/other"
            elif case == "missing Lab":
                fake.inventories.clear()
            elif case == "missing key":
                fake.keys.clear()
            elif case == "wrong key type":
                fake.keys[0]["type"] = "login_password"
            elif case == "empty key":
                fake.keys[0]["empty"] = True
            elif case == "active schedule":
                fake.add_schedule("Ping", "Daily")
            elif case == "custom Lab":
                fake.inventories[0]["name"] = "Customer data"
            else:
                fake.tasks.append({"id": 8, "status": "running"})
            with self.subTest(case=case):
                self.blocked(fake)

    def test_the_original_ping_is_the_readers_and_never_stops_the_setup(self):
        # Setup neither uses nor changes it: a Limit of the reader's own, a copy with the same name, a renamed one.
        for change in ({"name": "Renamed"}, {"playbook": "other.yml"}, {"task_params": {"limit": ["test"]}},
                       {"vaults": [{"type": "password", "vault_key_id": 65}]}, None):
            fake = controller()
            if change is None:
                fake.store(fake.new_id(), dict(copy.deepcopy(fake.named("Ping")), description="My copy"))
            else:
                fake.named("Ping").update(change)
            before = copy.deepcopy(fake.templates)
            with self.subTest(change=change):
                self.configure(fake)
                self.assertEqual({i: fake.templates[i] for i in before}, before)
                self.configure(fake, apply=False)
                self.assertEqual(fake.writes(), [])

    def test_a_vault_password_per_machine_reaches_the_new_ping_and_may_be_added_later(self):
        fake = controller()
        for template in list(fake.templates.values()):
            template["vaults"] = [{"type": "password", "vault_key_id": 65}]
        self.configure(fake)
        self.assertEqual([v["vault_key_id"] for v in fake.named(TEMPLATE)["vaults"]], [65])
        by_hand = controller()
        self.configure(by_hand)
        self.assertFalse(by_hand.named(TEMPLATE).get("vaults"))
        by_hand.named(TEMPLATE)["vaults"] = [{"type": "password", "vault_key_id": 65}]
        self.configure(by_hand)
        self.assertEqual(by_hand.writes(), [])

    def test_a_template_without_the_vault_password_is_named_in_the_plan_and_the_apply(self):
        # Stage 4 has the reader add it to every template by hand, so one is easily left out.
        for left_out, note in (("Users", "Your seeded templates use different vault passwords, so the new templates have none; "),
                               (None, "The new templates use the same vault password as your seeded templates.\n")):
            fake = controller()
            for template in fake.templates.values():
                template["vaults"] = [] if template["name"] == left_out else [{"type": "password", "vault_key_id": 65}]
            with self.subTest(left_out=left_out):
                for apply in (False, True):
                    self.assertEqual(self.said(fake, apply=apply).count(note), 1)
                self.assertEqual(bool(fake.named(TEMPLATE)["vaults"]), left_out is None)
                self.assertNotIn(note, self.said(fake))

    def test_an_open_job_is_named_with_the_way_out(self):
        fake = controller()
        fake.tasks += [{"id": 57, "status": "running"}, {"id": 56, "status": "success"}, {"id": 41, "status": "waiting"}]
        with self.assertRaisesRegex(SystemExit, r"#57 \(running\), #41 \(waiting\).*Dashboard -> History and choose Stop"):
            self.configure(fake)

    def test_the_repeated_preview_says_that_semaphore_is_done(self):
        fake = controller()
        for expected in ("Use --apply", "Semaphore needs no change"):
            with contextlib.redirect_stdout(io.StringIO()) as shown:
                self.configure(fake, apply=False)
            self.assertIn(expected, shown.getvalue())
            self.configure(fake)

    def test_missing_duplicate_or_customized_defaults_are_never_reused(self):
        for change in ({"name": "Mine"}, {"json": '{"ansible_connection":"local"}'},
                       {"env": '{"ANSIBLE_CONFIG":"other.cfg"}'}, {"secrets": [{"name": "private"}]}, None):
            fake = controller()
            if change is None:
                fake.environments.append(dict(fake.environments[0], id=fake.new_id()))
            else:
                fake.environments[0].update(change)
            with self.subTest(change=change):
                self.blocked(fake)

    def test_inventory_name_or_path_conflicts_stop_before_the_rename(self):
        for name, path in (("Lab", "other.ini"), ("prod", "other.ini"), ("All", "other.ini"),
                           ("Other", "inventories/lab.ini"), ("Other", "inventories/prod.ini"),
                           ("Other", "inventories/all/")):
            fake = controller()
            fake.inventories.append(dict(fake.inventories[0], id=fake.new_id(), name=name, inventory=path))
            with self.subTest(name=name, path=path):
                self.blocked(fake)

    def test_conflicting_template_name_or_playbook_stops_before_the_rename(self):
        for name, playbook in ((TEMPLATE, "other.yml"), ("My own template", PLAY)):
            fake = controller()
            fake.add_template(name=name, playbook=playbook, app="ansible", repository_id=3, inventory_id=4)
            with self.subTest(name=name):
                self.blocked(fake)

    def test_identical_duplicates_are_ambiguous(self):
        fake = controller()
        self.configure(fake)
        prod = next(item for item in fake.inventories if item["name"] == "Prod")
        fake.inventories.append(dict(prod, id=fake.new_id()))
        self.blocked(fake)
        fake.inventories.pop()
        fake.store(fake.new_id(), fake.named(TEMPLATE))
        self.blocked(fake)

    def test_prod_sudo_is_preserved_and_never_copied_to_all(self):
        fake = controller()
        self.configure(fake)
        by_name = {i["name"]: i for i in fake.inventories}
        for key in (5, 6):
            if key == 6:
                fake.keys.append(dict(fake.keys[1], id=6, name="Prod sudo"))
            by_name["Prod"]["become_key_id"] = key
            self.configure(fake)
            self.assertEqual(fake.writes(), [])
            self.assertEqual(by_name["Prod"]["become_key_id"], key)
            self.assertFalse(by_name["All"].get("become_key_id"))
        by_name["All"]["become_key_id"] = 5
        self.blocked(fake)

    def test_invalid_prod_sudo_is_refused(self):
        for changes in ({"type": "ssh"}, {"empty": True}, {"project_id": 2}):
            fake = controller()
            self.configure(fake)
            next(i for i in fake.inventories if i["name"] == "Prod")["become_key_id"] = 5
            fake.keys[1].update(changes)
            self.blocked(fake)

    def test_existing_prod_and_template_customizations_are_never_overwritten(self):
        for change in ({"ssh_key_id": 99}, {"become_key_id": 99}, {"repository_id": 9},
                       {"inventory_id": 99}, {"task_params": {"allow_override_inventory": True, "limit": ["lab"]}},
                       {"arguments": '["--become"]'}, {"allow_override_args_in_task": True}):
            fake = controller()
            self.configure(fake)
            prod = next(item for item in fake.inventories if item["name"] == "Prod")
            item = prod if change.keys() & {"ssh_key_id", "become_key_id", "repository_id"} else fake.named(TEMPLATE)
            item.update(change)
            with self.subTest(change=change):
                self.blocked(fake)
