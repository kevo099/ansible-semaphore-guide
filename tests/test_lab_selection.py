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
                              "when": "inventory_hostname == (fail_on | default(''))"},
                             {"name": "Connect", "ansible.builtin.ping": {}, "become": False, "when": "connect is defined"}]
            lesson.write_text(yaml.safe_dump([play], sort_keys=False))

    def job(self, *options, lesson="patching/patch.yml", limit="lab", ok=True, inventory="test.ini", **env):
        environment = dict(os.environ, HOME=str(self.home), ANSIBLE_CONFIG=str(self.lab / "ansible.cfg"))
        result = subprocess.run(["ansible-playbook", "-i", inventory, "playbooks/" + lesson, "--limit", limit, *options],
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

    def test_a_machine_that_is_off_is_named_with_the_limit_that_leaves_it_out(self):
        # What ssh does for a machine that is switched off.
        ssh = self.home / "ssh"
        ssh.write_text("#!/bin/sh\necho 'ssh: connect to host port 22: No route to host' >&2\nexit 255\n")
        ssh.chmod(0o755)
        self.inv.write_text(self.initial.replace("bravo ansible_connection=local", "bravo ansible_connection=ssh "
                            f"ansible_ssh_executable={ssh}\ncharlie ansible_connection=local"))
        on = ("-e", "connect=true")
        preview = self.job("--check", *on, ok=False)
        self.assertIn("No patch preview was saved: bravo failed or did not answer, and the error above says why. Not started: "
                      "charlie. Repair it, or, if the others do not have that problem, go on without it: run the preview "
                      "and then the apply with Limit lab,!bravo.", preview)
        self.assertIn("Saved patch preview for 2 lab host(s).", self.job("--check", *on, limit="lab,!bravo"))
        # The Run dialog starts with lab again. That apply is refused, and the message says why.
        self.assertIn("needs the same Limit as its preview, for example lab,!NAME", self.job(*on, ok=False))
        self.job("--check", *on, limit="lab,!bravo")
        # The named Limit works too as one more entry beside lab, which Semaphore joins with a comma, and with
        # the colon of earlier releases.
        self.assertIn("Preview matched", self.job(*on, limit="lab,lab,!bravo"))
        self.job("--check", *on, limit="lab:!bravo")
        self.assertIn("Preview matched", self.job(*on, limit="lab,!bravo"))
        # Every machine of a Baseline runs at once, so none is left waiting.
        self.assertIn("No baseline preview was saved: bravo failed or did not answer, and the error above says why. Repair it, or,",
                      self.job("--check", *on, lesson="baseline/baseline.yml", ok=False))

    def test_a_name_beside_the_whole_group_is_refused_instead_of_run_on_every_machine(self):
        # The Run dialog starts with lab. Its + button adds a name, and lab,alpha is still all of lab.
        for lesson, limit in (("patching/patch.yml", "lab,alpha"), ("patching/patch.yml", "lab,alpha,!bravo"),
                              ("baseline/baseline.yml", "lab:alpha"), ("baseline/ping.yml", "alpha,lab")):
            with self.subTest(lesson=lesson, limit=limit):
                refused = self.job("--check", limit=limit, lesson=lesson, ok=False)
                self.assertIn("Limit names lab and others beside it, which is still every machine in lab. Take lab out "
                              "of Limit to run on the others alone. Nothing was changed.", refused)
                self.assertNotIn("target reached", refused)
        self.assertIn("Saved patch preview for 1 lab host(s).", self.job("--check", limit="alpha"))
        self.assertIn("Saved patch preview for 1 lab host(s).", self.job("--check", limit="lab,&alpha"))
        # localhost beside lab serves a play of the reader's own on the controller, and a file can hold exclusions.
        self.assertIn("Saved patch preview for 2 lab host(s).", self.job("--check", limit="lab,localhost"))
        (self.lab / "off.txt").write_text("!bravo\n")
        self.assertIn("Saved patch preview for 1 lab host(s).", self.job("--check", limit="lab,@off.txt"))

    def test_universal_selectors_cannot_widen_a_named_selection(self):
        for env in ("lab", "prod"):
            self.inv.write_text(self.initial.replace("[lab]", f"[{env}]"))
            for limit in ("all,alpha", "alpha:*", "*,alpha", "alpha,all"):
                with self.subTest(environment=env, limit=limit):
                    refused = self.job("--check", limit=limit, ok=False)
                    self.assertIn("Remove all and *", refused)
                    self.assertNotIn("target reached", refused)
            self.assertIn(f"Saved patch preview for 1 {env} host(s).", self.job("--check", limit="alpha"))

    def test_examples_refuse_a_multi_host_group_before_any_connection(self):
        for example in ("users", "webserver"):
            refused = self.job("--check", lesson=f"examples/{example}.yml", limit="lab", ok=False)
            self.assertIn("Enter one Lab host in Limit", refused)
            self.assertNotIn("Gather operating-system facts", refused)

    def test_groups_named_test_and_prod_in_lab_ini_are_the_readers_own(self):
        # Earlier releases had no Prod. Readers marked their machines with groups at the end of lab.ini.
        own = self.initial + "[test]\nalpha\n[prod]\nbravo\n"
        self.inv.write_text(own + "[prod_ubuntu]\nbravo\n")
        (self.lab / "playbooks/first.yml").write_text(yaml.safe_dump([{"hosts": "lab", "gather_facts": False, "tasks":
            yaml.safe_load((ROOT / "playbooks/tasks/preflight.yml").read_text())[:1]}]))
        plain = self.lab / "plain.cfg"
        plain.write_text("[defaults]\n")
        self.job(lesson="first.yml", ANSIBLE_CONFIG=str(plain))
        for limit, count in (("lab", 2), ("test", 1), ("prod", 1)):
            with self.subTest(limit=limit):
                self.assertIn(f"Saved patch preview for {count} lab host(s).", self.job("--check", limit=limit))
                self.assertIn("Preview matched", self.job(limit=limit))
        self.assertEqual(self.job(lesson="first.yml").count("unreachable=0"), 2)

    def test_a_run_that_reads_both_files_refuses_a_machine_of_both_sides(self):
        together = self.lab / "all"
        together.mkdir()
        (together / "lab.ini").symlink_to("../test.ini")
        prod = together / "prod.ini"
        plain = self.lab / "plain.cfg"
        plain.write_text("[defaults]\n")
        first = yaml.safe_load((ROOT / "playbooks/tasks/preflight.yml").read_text())[:1]
        for group in ("lab", "prod"):
            (self.lab / f"playbooks/{group}.yml").write_text(yaml.safe_dump(
                [{"hosts": group, "gather_facts": False, "tasks": first}]))
        guide = "charlie ansible_connection=local\n[prod:children]\nprod_ubuntu\n"
        both = "A selected host is in Lab and in Prod."
        for case, lab, other, lesson, limit in (
                ("listed in both", "", "[prod_ubuntu]\nbravo ansible_connection=local\n" + guide, "lab.yml", "lab"),
                ("a group of the reader's own named prod", "[prod]\nbravo\n", "[prod_ubuntu]\n" + guide, "prod.yml", "prod"),
                ("a copy of lab.ini", "", "[lab]\ncharlie ansible_connection=local\n[prod:children]\nlab\n", "lab.yml", "lab")):
            with self.subTest(case=case):
                self.inv.write_text(self.initial + lab)
                prod.write_text(other)
                self.assertIn(both, self.job(lesson=lesson, limit=limit, ok=False, inventory="all"))
                self.assertIn("A host cannot be in both files.", self.job(
                    lesson=lesson, limit=limit, ok=False, inventory="all", ANSIBLE_CONFIG=str(plain)))
        # The machines that only one side lists run.
        self.inv.write_text(self.initial)
        prod.write_text("[prod_ubuntu]\n" + guide)
        self.job(lesson="lab.yml", inventory="all")
        self.job(lesson="prod.yml", limit="prod", inventory="all")

    def test_a_job_that_stops_keeps_the_exclusions_it_was_given(self):
        self.inv.write_text(self.initial.replace("[other]", "charlie ansible_connection=local\n[other]"))
        # Semaphore joins the entries of its Limit field with commas, which Ansible does not mix with colons.
        self.job("--check", limit="lab,!alpha")
        stopped = self.job("-e", "fail_on=bravo", limit="lab,!alpha", ok=False)
        self.assertIn("The patch job stopped: bravo failed or did not answer, and the error above says why. Not started: "
                      "charlie. Repair it, or, if the others do not have that problem, go on without it: run the preview "
                      "and then the apply with Limit lab,!alpha,!bravo.", stopped)
        self.assertIn("Saved patch preview for 1 lab host(s).", self.job("--check", limit="lab,!alpha,!bravo"))
        # Whatever the Limit had, the one that is named has commas, which also hold a range of machines.
        for limit, named in (("lab:!alpha", "lab,!alpha,!bravo"), ("lab[0:1],charlie", "lab[0:1],charlie,!bravo")):
            self.assertIn(f"the apply with Limit {named}.", self.job("--check", "-e", "fail_on=bravo", limit=limit, ok=False))
        # With one machine selected there is nothing to go on with.
        alone = self.job("--check", "-e", "fail_on=alpha", limit="alpha", ok=False)
        self.assertIn("No patch preview was saved: alpha failed or did not answer, and the error above says why.\n", alone)

    def test_a_job_without_a_limit_does_not_blame_its_first_machine(self):
        # In the Run dialog one click removes the Limit. The preflight refuses that for every machine.
        for path in ("baseline/baseline.yml", "patching/patch.yml"):
            shutil.copy(ROOT / "playbooks" / path, self.lab / "playbooks" / path)
            for limit in ("", "all"):
                with self.subTest(lesson=path, limit=limit):
                    refused = self.job("--check", lesson=path, limit=limit, ok=False)
                    self.assertIn("Choose a host or group with --limit", refused)
                    self.assertNotIn("did not answer", refused)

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

    def test_an_old_preview_still_counts_and_says_its_age(self):
        self.job("--check")
        self.assertNotIn("day(s) old", self.job())
        self.job("--check")
        receipt, = (self.home / ".ansible/lab-previews").glob("*-patch")
        os.utime(receipt, (receipt.stat().st_atime, receipt.stat().st_mtime - 45 * 86400))
        self.assertIn("Preview matched. It is 45 day(s) old, so this run can do more than it showed.", self.job())
