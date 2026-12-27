"""Exercise the menu-only migration with the updater's Semaphore API stand-in."""

import contextlib
import copy
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest

from test_update_controller import FakeSemaphore, LAB, load, release_1_11_project, view_id

menus = load("organize-tabs")
seed = menus.seed


def project():
    fake = FakeSemaphore(templates=(), environments=tuple(seed.VARIABLE_GROUPS),
                         views=[(title, i) for i, (title, _) in enumerate(seed.PREVIOUS_VIEWS, 1)])
    ids = {"inventory": 4, "repository": 3, "views": {v["title"]: v["id"] for v in fake.views},
           "environments": {e["name"]: e["id"] for e in fake.environments}}
    for lesson in seed.LESSONS:
        fake.add_template(**seed.template_payload(1, ids, lesson, view_of=menus.PREVIOUS))
    return fake


def found(fake):
    return seed.resolve(fake, seed.PROJECT_NAME, LAB)


def order(fake):
    return [v["title"] for v in sorted(fake.views, key=lambda v: v["position"])]


class OrganizeTabsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.backup = Path(temp.name) / "backup"

    def apply(self, fake, original=None):
        state = original or found(fake)
        with contextlib.redirect_stdout(io.StringIO()):
            menus.apply(fake, state, menus.plan(state), self.backup)

    def test_plan_and_apply_only_edit_views_and_two_assignments(self):
        fake = project()
        fake.add_schedule("Ping", "Daily check")
        fake.add_integration("Health report", "Status")
        ping = fake.named("Ping")
        fake.store(ping["id"], dict(ping, vaults=[{"vault_key_id": 77, "type": "password"}]))
        before = copy.deepcopy(fake.templates)
        changes = menus.plan(found(fake))
        self.assertEqual([item["name"] for item in changes["moves"]], ["Ping", "Health report"])
        self.assertEqual(fake.writes(), [])
        self.assertFalse(self.backup.exists())
        self.apply(fake)
        self.assertEqual(order(fake), ["All"] + [title for title, _ in seed.VIEWS])
        self.assertEqual(set(fake.templates), set(before))
        for number, old in before.items():
            new = fake.templates[number]
            self.assertEqual(new["view_id"], view_id(fake, seed.VIEW_OF[old["name"]]))
            self.assertEqual({k: v for k, v in new.items() if k in old}, dict(old, view_id=new["view_id"]))
        self.assertEqual(len([p for m, p, _ in fake.writes() if m == "PUT" and "/templates/" in p]), 2)
        self.assertTrue(all(m != "DELETE" and ("/views" in p or "/templates/" in p)
                            for m, p, _ in fake.writes()))
        (backup,) = self.backup.glob("semaphore-tabs-*.json")
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        saved = json.loads(backup.read_text())
        self.assertEqual(len(saved["templates"]), len(seed.LESSONS))
        self.assertEqual(saved["views"][-2]["title"], "Operations")
        fake.calls.clear()
        self.apply(fake)
        self.assertFalse(fake.writes())
        self.assertFalse(any(seed.plan_for(found(fake))[key] for key in ("views", "tabs", "moves", "templates")))

    def test_pre_folder_release_retains_old_paths_and_shifts_the_tie_with_all(self):
        fake = release_1_11_project()
        for t in fake.templates.values():
            t["app"] = "ansible"
        paths = {t["name"]: t["playbook"] for t in fake.templates.values()}
        self.apply(fake)
        self.assertEqual(order(fake), ["All"] + [title for title, _ in seed.VIEWS])
        self.assertEqual({t["name"]: t["playbook"] for t in fake.templates.values()}, paths)
        self.assertEqual(fake.projects[0]["name"], "Ansible Practice")
        self.assertFalse(any(menus.plan(found(fake)).values()))

    def test_custom_tab_and_non_guide_templates_stay_put(self):
        fake = project()
        private = {"id": fake.new_id(), "title": "My team", "position": 10}
        fake.views.append(dict(private))
        fake.named("Ping")["view_id"] = private["id"]
        fake.add_template(name="Ping", repository_id=8, inventory_id=9, playbook="other.yml", app="ansible")
        fake.add_template(name="Custom", repository_id=3, inventory_id=4, playbook="custom.yml", app="ansible")
        self.apply(fake)
        self.assertIn(private, fake.views)
        self.assertEqual(fake.named("Ping")["view_id"], private["id"])
        self.assertIsNone(fake.named("Custom")["view_id"])
        self.assertIsNone(next(t["view_id"] for t in fake.templates.values() if t["repository_id"] == 8))

    def test_the_prod_tab_and_its_jobs_stay_as_they_are(self):
        fake = project()
        fake.inventories.append({"id": 40, "name": "Prod", "type": "file", "repository_id": 3,
                                 "inventory": seed.PROD_INVENTORY})
        state = seed.read_for_renames(fake, found(fake), fake.user)
        seed.apply_update(fake, state, seed.plan_for(state), self.backup, say=lambda _text: None)

        def prod():
            return ([dict(v) for v in fake.views if v["title"] == "Prod"],
                    [copy.deepcopy(t) for t in fake.templates.values() if t["inventory_id"] == 40])

        before = prod()
        self.assertEqual((len(before[0]), len(before[1])), (1, len(seed.PROD_LESSONS)))
        self.apply(fake)
        self.assertEqual(prod(), before)
        self.assertEqual([title for title in order(fake) if title != "Prod"], ["All"] + [title for title, _ in seed.VIEWS])

    def test_shared_filtered_and_ambiguous_tabs_require_review(self):
        for case in ("shared", "filtered", "duplicate", "hidden", "wrong_playbook"):
            fake = project()
            if case == "shared":
                fake.add_template(name="Custom", view_id=view_id(fake, "Operations"))
            elif case == "duplicate":
                fake.views.append({"id": fake.new_id(), "title": "Baseline", "position": 12})
            elif case == "wrong_playbook":
                fake.named("Ping")["playbook"] = "mine.yml"
            else:
                fake.views[1]["hidden" if case == "hidden" else "filter"] = True
            with self.subTest(case=case), self.assertRaisesRegex(SystemExit, "Review"):
                self.apply(fake)
            self.assertFalse(fake.writes())

    def test_changed_assignment_and_unconfirmed_edits_block_writes(self):
        fake = project()
        original = found(fake)
        fake.named("Ping")["view_id"] = None
        with self.assertRaisesRegex(SystemExit, "changed during backup"):
            self.apply(fake, original)
        (self.backup / "pending-template-1.json").write_text("{}")
        with self.assertRaisesRegex(SystemExit, "unconfirmed"):
            self.apply(fake)
        self.assertFalse(fake.writes())

    def test_interrupted_run_can_be_completed_without_duplicate_tabs(self):
        fake = project()
        blocked = f"/project/1/templates/{fake.named('Health report')['id']}"
        fake.refuse = lambda m, p: (500, "failed") if m == "PUT" and p == blocked else None
        with self.assertRaisesRegex(SystemExit, "did not save"):
            self.apply(fake)
        self.assertIn("Operations", order(fake))
        self.assertEqual(len(list(self.backup.glob("pending-template-*.json"))), 1)
        fake.refuse = lambda *_: None
        for record in self.backup.glob("pending-template-*.json"):
            self.assertEqual(fake.call("GET", blocked), json.loads(record.read_text()))
            record.unlink()
        self.apply(fake)
        self.assertEqual(order(fake), ["All"] + [title for title, _ in seed.VIEWS])
        self.assertFalse(any(menus.plan(found(fake)).values()))

    def test_a_success_response_that_did_not_save_the_tab_is_rejected(self):
        fake = project()
        fake.ignore_put = lambda path: path.endswith("/views/" + str(view_id(fake, "Baseline")))
        with self.assertRaisesRegex(SystemExit, "Could not confirm tab"):
            self.apply(fake)

    def test_v16_keeps_all_twelve_templates_without_creating_empty_tabs(self):
        fake = FakeSemaphore(templates=(), views=(("Lessons", 0), ("Patching", 1), ("STIG", 2)),
                             projects=("Ansible Practice",))
        old_path = {new: old for old, new in seed.MOVED_PLAYBOOKS.items()}
        for name in [lesson[0] for lesson in seed.LESSONS[:8]] + seed.REPLACED_TEMPLATES:
            tab = "STIG" if name.startswith("STIG") else "Patching" if name.startswith("Patch") else "Lessons"
            fake.add_template(name=name, app="ansible", repository_id=3, inventory_id=4,
                              playbook=old_path[menus.PATHS[name]], view_id=view_id(fake, tab))
        before = copy.deepcopy(fake.templates)
        self.apply(fake)
        self.assertEqual(order(fake), ["All", "Checks", "Baseline", "Patching", "STIG", "Examples"])
        self.assertEqual(set(fake.templates), set(before))
        for number, old in before.items():
            self.assertEqual(fake.templates[number]["playbook"], old["playbook"])
            self.assertEqual(fake.templates[number]["view_id"], view_id(fake, seed.VIEW_OF.get(old["name"], "STIG")))
        self.assertFalse(any(menus.plan(found(fake)).values()))

    def test_normal_update_keeps_a_previous_project_until_organization_is_requested(self):
        fake = project()
        old = found(fake)
        changes = seed.plan_for(old)
        self.assertFalse(any(changes[key] for key in ("tabs", "views", "positions", "moves", "templates")))
        seed.apply_update(fake, old, changes, self.backup)
        self.assertFalse(fake.writes())
        self.assertEqual(order(fake), ["All"] + [title for title, _ in seed.PREVIOUS_VIEWS])

    def test_a_job_that_a_release_adds_goes_on_its_tab_while_the_controller_keeps_the_earlier_ones(self):
        fake = project()
        added = "Set the sudo password"
        del fake.templates[fake.named(added)["id"]]
        old = found(fake)
        changes = seed.plan_for(old)
        self.assertEqual((changes["templates"], changes["views"]), ([added], []))
        seed.apply_update(fake, old, changes, self.backup)
        self.assertEqual(order(fake), ["All"] + [title for title, _ in seed.PREVIOUS_VIEWS])
        self.assertEqual(fake.named(added)["view_id"], view_id(fake, menus.PREVIOUS[added]))
        # Organizing the tabs afterwards leaves it on the tab of today.
        self.apply(fake)
        self.assertEqual(fake.named(added)["view_id"], view_id(fake, seed.VIEW_OF[added]))
