"""Prod gets the same reviewed jobs once its File inventory exists, and Lab's stay as they are."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import yaml

try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar, trust_as_template
except ImportError:  # CI and the gate install ansible-core; without it that test is skipped.
    Templar = None

spec = importlib.util.spec_from_file_location("test_update_controller", Path(__file__).with_name("test_update_controller.py"))
fakes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fakes)
seed = fakes.seed


def current_project():
    fake = fakes.FakeSemaphore(templates=[], environments=tuple(seed.VARIABLE_GROUPS))
    ids = {"repository": 3, "inventory": 4, "environments": {e["name"]: e["id"] for e in fake.environments}, "views": {}}
    for title, body in seed.view_payloads(1).items():
        ids["views"][title] = fake.call("POST", "/project/1/views", body)["id"]
    for lesson in seed.LESSONS:
        fake.call("POST", "/project/1/templates", seed.template_payload(1, ids, lesson))
    fake.calls.clear()
    return fake


class ProdTemplateTests(unittest.TestCase):
    def update(self, fake):
        found = seed.read_for_renames(fake, seed.resolve(fake, seed.PROJECT_NAME, fakes.LAB), fake.user)
        plan = seed.plan_for(found)
        with tempfile.TemporaryDirectory() as folder:
            seed.apply_update(fake, found, plan, Path(folder), say=lambda message: None)
        return plan

    @staticmethod
    def add_prod(fake, number=40, name="Prod", **fields):
        fake.inventories.append({"id": number, "name": name, "type": "file", "repository_id": 3,
                                 "inventory": seed.PROD_INVENTORY, **fields})

    def test_nothing_changes_without_a_prod_inventory(self):
        fake = current_project()
        plan = self.update(fake)
        self.assertEqual((plan["templates"], plan["views"], plan["environments"], fake.writes()), ([], [], [], []))

    def test_prod_gets_one_tab_whose_jobs_read_only_its_own_inventory(self):
        fake = current_project()
        before = json.dumps(fake.templates, sort_keys=True)
        lab = set(fake.templates)
        self.add_prod(fake)
        plan = self.update(fake)
        self.assertEqual((plan["views"], plan["environments"]), (["Prod"], ["DISA SCAP file · Prod"]))
        added = {t["name"]: t for number, t in fake.templates.items() if number not in lab}
        day_to_day = ["Ping", "Baseline preview", "Baseline apply", "Patch preview", "Patch, no reboot",
                      "Patch, allow required reboot", "Health report", "Reboot one target", "Set the sudo password"]
        stig = ["STIG audit", "STIG apply (approval required)", "STIG apply, allow required reboot",
                "STIG audit, DISA SCAP file"]
        self.assertEqual(list(added), [f"Prod · {name}" for name in day_to_day + stig])
        self.assertEqual({(t["inventory_id"], t["view_id"]) for t in added.values()}, {(40, fakes.view_id(fake, "Prod"))})
        # A day-to-day job is its Lab twin, a STIG job the one of RHEL 9 for every system at once.
        for name, template in added.items():
            twin = fake.named(name.removeprefix("Prod · ").replace("STIG", "RHEL 9 · STIG", 1))
            with self.subTest(template=name):
                self.assertEqual(template["playbook"], twin["playbook"].replace("/rhel/9/", "/"))
                self.assertTrue((fakes.ROOT / template["playbook"]).is_file())
                self.assertEqual(template["task_params"], dict(twin["task_params"], limit=["prod"] * len(twin["task_params"]["limit"])))
                for field in ("arguments", "survey_vars"):
                    self.assertEqual(template[field], twin[field])
                if "DISA" not in name:
                    self.assertEqual(template["environment_ids"], twin["environment_ids"])
        self.assertEqual(json.dumps({k: v for k, v in fake.templates.items() if k in lab}, sort_keys=True), before)
        fake.calls.clear()
        self.update(fake)
        self.assertEqual(fake.writes(), [])

    @unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
    def test_the_disa_audit_of_prod_reads_each_hosts_own_folder(self):
        fake = current_project()
        self.add_prod(fake)
        self.update(fake)
        group = next(e for e in fake.environments if e["name"] == "DISA SCAP file · Prod")
        self.assertEqual(fake.named("Prod · STIG audit, DISA SCAP file")["environment_ids"], [group["id"]])
        values = json.loads(group["json"])
        self.assertEqual(values["stig_content_profile"], seed.DISA_PROFILE)
        # Semaphore passes the value on as it is, and Ansible fills it in with the facts of each host.
        systems = yaml.safe_load((fakes.ROOT / "playbooks/vars/stig_systems.yml").read_text())
        folders = [Templar(loader=DataLoader(), variables=dict(systems, stig_os_key=key)).template(
            trust_as_template(values["stig_content_file"])) for key in systems["stig_systems"]]
        self.assertEqual(folders, [f"content/{folder}" for _label, folder, _group, _file in seed.STIG_SYSTEMS])

    def test_a_prod_inventory_without_a_sudo_password_is_named_in_the_plan(self):
        for lab_key, prod_key, noted in ((5, None, True), (5, 6, False), (None, None, False)):
            with self.subTest(lab=lab_key, prod=prod_key):
                fake = current_project()
                fake.inventories[0]["become_key_id"] = lab_key
                self.add_prod(fake, become_key_id=prod_key)
                notes = self.update(fake)["notes"]
                self.assertEqual(len(notes), int(noted))
                if noted:
                    self.assertIn("The inventory 'Prod' has no Sudo Credentials", notes[0])
                    self.assertIn("under Inventory -> Prod -> Sudo Credentials", notes[0])

    def test_two_prod_inventories_are_reported_and_stop_the_update(self):
        fake = current_project()
        for number in (40, 41):
            self.add_prod(fake, number, f"Prod {number}")
        with self.assertRaisesRegex(SystemExit, "inventories/prod.ini"):
            self.update(fake)
        self.assertEqual(fake.writes(), [])

    def test_a_second_prod_inventory_beside_complete_jobs_changes_nothing(self):
        # One with and one without Sudo Credentials, for example. There is nothing left to choose.
        fake = current_project()
        self.add_prod(fake)
        self.update(fake)
        self.add_prod(fake, 41, "Prod without sudo")
        fake.calls.clear()
        plan = self.update(fake)
        self.assertEqual((plan["ambiguous"], plan["templates"], fake.writes()), ([], [], []))
        # The note about Sudo Credentials looks at the inventory that the jobs read, not at the other one.
        for jobs, other, noted in ((6, None, 0), (None, 6, 1)):
            fake.inventories[0]["become_key_id"] = 5
            fake.inventories[-2]["become_key_id"], fake.inventories[-1]["become_key_id"] = jobs, other
            fake.inventories.sort(key=lambda i: i["id"] != 41)
            notes = self.update(fake)["notes"]
            fake.inventories.sort(key=lambda i: i["id"])
            self.assertEqual([("'Prod' has no Sudo Credentials" in note) for note in notes], [True] * noted)


if __name__ == "__main__":
    unittest.main()
