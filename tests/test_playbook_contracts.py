"""Offline checks that the lesson playbooks agree with each other and with the seeder."""

import ast
import base64
import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import jinja2
from jinja2.nativetypes import NativeEnvironment
import yaml


ROOT = Path(__file__).resolve().parents[1]
# Each accepted Enterprise Linux distribution and the data stream its own
# scap-security-guide package ships. Update both playbooks and this table together.
VENDOR_DATA_STREAMS = {"RedHat": "rhel9", "AlmaLinux": "almalinux9", "Rocky": "rl9", "OracleLinux": "ol9"}
STIG_PLAYBOOKS = ("playbooks/stig/audit.yml", "playbooks/stig/apply.yml")
# Every playbook with plays of its own is one folder below playbooks/, the folder of its
# feature; tasks/ and vars/ hold what they share. The files directly in playbooks/ and
# below stig/<system>/ only import one of them.
FEATURE_PLAYBOOKS = sorted(path for path in (ROOT / "playbooks").glob("*/*.yml") if path.parent.name not in ("tasks", "vars"))


def tasks(relative):
    return yaml.safe_load((ROOT / relative).read_text())


def named(task_list, prefix):
    return next(t for t in task_list if t.get("name", "").startswith(prefix))


def walk(task_list, inherited=None):
    """Yield each task with the become and delegate_to it inherits, through blocks and imports."""
    for task in task_list or []:
        effective = dict(inherited or {}, **{key: task[key] for key in ("become", "delegate_to") if key in task})
        if "ansible.builtin.import_tasks" in task:
            # The path is relative to the playbook's own folder, one below playbooks/.
            yield from walk(tasks(os.path.normpath(f"playbooks/feature/{task['ansible.builtin.import_tasks']}")), effective)
        elif "block" in task:
            for section in ("block", "rescue", "always"):
                yield from walk(task.get(section), effective)
        else:
            yield dict(task, **effective)


def package_tasks(data):
    """Yield every apt or dnf task in a parsed playbook or task file."""
    if isinstance(data, list):
        for item in data:
            yield from package_tasks(item)
    elif isinstance(data, dict):
        if {"ansible.builtin.apt", "ansible.builtin.dnf"} & data.keys():
            yield data
        for value in data.values():
            yield from package_tasks(value)


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "controller" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def native(expression, **variables):
    """Render one playbook expression the way Ansible does: keeping its native type."""
    environment = NativeEnvironment(undefined=jinja2.StrictUndefined)
    environment.filters["from_json"] = json.loads
    return environment.from_string(expression).render(**variables)


class DataStreamTests(unittest.TestCase):
    def accepted_enterprise_linux(self):
        task = named(tasks("playbooks/tasks/preflight.yml"), "Reject operating systems outside this lesson")
        condition = task["ansible.builtin.assert"]["that"][0]
        return set(ast.literal_eval(re.search(r"\['distribution'\] in (\[[^\]]*\])", condition).group(1)))

    def datastream_expression(self):
        task = next(t for t in tasks("playbooks/tasks/stig_scan.yml")
                    if "stig_datastream" in t.get("ansible.builtin.set_fact", {}))
        return task["ansible.builtin.set_fact"]["stig_datastream"]

    def test_preflight_accepts_exactly_the_distributions_the_scan_maps(self):
        mapping = ast.literal_eval(re.search(r"\{\{ (\{[^}]*\})\[", self.datastream_expression()).group(1))
        self.assertEqual(self.accepted_enterprise_linux(), set(mapping))
        self.assertEqual(set(mapping), set(VENDOR_DATA_STREAMS))

    def test_each_distribution_uses_its_own_vendor_data_stream(self):
        template = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(self.datastream_expression())
        for distribution, short in VENDOR_DATA_STREAMS.items():
            with self.subTest(distribution=distribution):
                path = template.render(ansible_facts={"distribution": distribution})
                self.assertNotRegex(path, r"\s")
                self.assertEqual(path, f"/usr/share/xml/scap/ssg/content/ssg-{short}-ds.xml")
        with self.assertRaises(jinja2.UndefinedError):
            template.render(ansible_facts={"distribution": "CentOS"})


class ApprovalTests(unittest.TestCase):
    def stig_confirm(self):
        return tasks("playbooks/stig/apply.yml")[0]["vars"]["stig_confirm"]

    def test_seeded_recovery_answer_is_the_one_stig_apply_accepts(self):
        prompt = load("seed-semaphore").RECOVERY_PROMPT[0]
        for choice in prompt["values"]:
            with self.subTest(answer=choice["value"]):
                self.assertIs(native(self.stig_confirm(), **{prompt["name"]: choice["value"]}), True)

    def test_other_answers_are_refused(self):
        prompt = load("seed-semaphore").RECOVERY_PROMPT[0]
        self.assertIs(native(self.stig_confirm()), False)
        for answer in ("", "snapshot ready", prompt["values"][0]["name"]):
            with self.subTest(answer=answer):
                self.assertIs(native(self.stig_confirm(), **{prompt["name"]: answer}), False)


class CheckModeTests(unittest.TestCase):
    def test_stig_playbooks_refuse_check_mode_before_connecting(self):
        for playbook in STIG_PLAYBOOKS:
            with self.subTest(playbook=playbook):
                play = tasks(playbook)[0]
                self.assertFalse(play["gather_facts"])
                names = [t["name"] for t in play["pre_tasks"]]
                refusal = next((i for i, t in enumerate(play["pre_tasks"])
                                if "not ansible_check_mode" in t.get("ansible.builtin.assert", {}).get("that", [])),
                               None)
                self.assertIsNotNone(refusal, "no pre-task refuses check mode")
                # The preflight gathers facts over SSH, so the refusal must come first.
                self.assertLess(refusal, names.index("Check scope and supported operating system"))
                self.assertIn("always", play["pre_tasks"][refusal]["tags"])


class SummaryReportTests(unittest.TestCase):
    """The summarizer exits 2 after printing its JSON when error/unknown outcomes exist."""

    def report(self, summary):
        task = scan_task("Report the scan outcome counts")
        older = render(task["vars"]["stig_summary_older"], stig_summary=summary)
        return render(task["ansible.builtin.debug"]["msg"], stig_summary=summary, stig_report=kept(summary),
                      stig_summary_older=older, inventory_hostname="lab-rhel", stig_phase="audit",
                      stig_outcomes=kept(summary).get("outcome_instances", {}),
                      stig_changed=render(task["vars"]["stig_changed"], stig_since=kept(summary).get("since", {})))

    def warns(self, summary):
        task = scan_task("Warn about scanner errors or unknown outcomes")
        return render("{{ " + task["when"] + " }}", stig_report=kept(summary))

    def summary(self, rc, flagged):
        stdout = json.dumps({"outcome_instances": {"pass": 172, "fail": 260, "notapplicable": 35, "notchecked": 10},
                             "selected_result_instances": 477, "has_scanner_errors_or_unknowns": flagged,
                             "next_steps": ["1 x the content has a fix, which STIG apply runs"]})
        return {"rc": rc, "stdout": stdout, "stderr": "", "msg": ""}

    def test_counts_are_reported_with_and_without_error_outcomes(self):
        for rc, flagged in ((0, False), (2, True)):
            with self.subTest(rc=rc):
                self.assertEqual(self.report(self.summary(rc, flagged)),
                                 "lab-rhel: 260 of 477 rules fail, 172 pass, 35 do not apply, 10 are not checked. Everything the summary "
                                 "counts is in audit-summary.json, beside the report.")
                self.assertIs(self.warns(self.summary(rc, flagged)), flagged)

    def test_the_counts_say_what_changed_since_the_last_scan(self):
        summary = self.summary(0, False)
        since = {"scan": "20261226T100000Z", "opened": ["RHEL-09-1", "RHEL-09-2"], "closed": ["a"]}
        summary["stdout"] = json.dumps(dict(json.loads(summary["stdout"]), since=since))
        self.assertIn("10 are not checked. Since the scan of 20261226T100000Z 2 opened: RHEL-09-1, RHEL-09-2 and 1 closed. Everything",
                      self.report(summary))
        summary["stdout"] = json.dumps(dict(json.loads(summary["stdout"]), since=dict(since, opened=[])))
        self.assertIn("Since the scan of 20261226T100000Z none opened and 1 closed.", self.report(summary))

    def test_a_summarizer_that_printed_nothing_is_reported_as_unavailable(self):
        missing_script = {"rc": 2, "stdout": "", "stderr": "can't open file", "msg": "non-zero return code"}
        invalid_xml = {"rc": 1, "stdout": "", "stderr": "Cannot summarize assessment", "msg": "non-zero return code"}
        for summary in (missing_script, invalid_xml):
            with self.subTest(rc=summary["rc"]):
                result = self.report(summary)
                self.assertTrue(result.startswith("Summary unavailable"))
                self.assertIn(summary["stderr"], result)
                self.assertNotIn("older than this playbook", result)
                self.assertFalse(self.warns(summary))

    def test_an_earlier_copy_of_the_script_is_named_as_the_cause(self):
        # A lab folder that kept its own, earlier summarize_xccdf.py: argparse refuses the options it does not know.
        earlier = {"rc": 2, "stdout": "", "msg": "non-zero return code",
                   "stderr": "usage: summarize_xccdf.py [-h] [--result-id RESULT_ID] xml\n"
                             "summarize_xccdf.py: error: unrecognized arguments: --findings /x/audit-findings.csv"}
        result = self.report(earlier)
        self.assertTrue(result.startswith("Summary unavailable; read the HTML report. The lab folder's "
                                          "scripts/summarize_xccdf.py is older than this playbook; take the guide's copy. "
                                          "usage: summarize_xccdf.py"), result)
        self.assertFalse(self.warns(earlier))


class MissingResultsTests(unittest.TestCase):
    """The usg scan never fails on its own, so the check for its results must carry usg's error."""

    def message(self, usg_result):
        task = named(tasks("playbooks/tasks/stig_scan.yml"), "Stop when no results were produced")
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        variables = {"inventory_hostname": "lab-ubuntu", "stig_usg_chosen": "disa_stig", "stig_scan_usg": usg_result}
        # Ansible templates fail_msg even when the assertion passes, so every path must render.
        variables["stig_usg_output"] = environment.from_string(task["vars"]["stig_usg_output"]).render(**variables)
        return environment.from_string(task["ansible.builtin.assert"]["fail_msg"]).render(**variables)

    def test_a_failed_usg_scan_shows_its_exit_code_and_error(self):
        error = "Error: profile disa_stig is not available in this channel"
        message = self.message({"rc": 1, "stdout_lines": [], "stderr_lines": [error]})
        self.assertIn("usg audit disa_stig exited 1.", message)
        self.assertIn("usg list", message)
        self.assertTrue(message.endswith(f"The end of its output: {error}"))

    def test_long_usg_output_keeps_its_last_lines(self):
        progress = [f"Checking rule {number} of 600" for number in range(600)]
        error = "Error: cannot write the results file"
        message = self.message({"rc": 1, "stdout_lines": progress, "stderr_lines": [error]})
        output = message.split("The end of its output: ", 1)[1]
        self.assertEqual(output, " ".join(progress[-9:] + [error]))
        # One very long line is still cut to its last 800 characters.
        message = self.message({"rc": 1, "stdout_lines": ["x" * 5000], "stderr_lines": [error]})
        output = message.split("The end of its output: ", 1)[1]
        self.assertEqual(len(output), 800)
        self.assertTrue(output.endswith(error))

    def test_silent_usg_and_the_oscap_scans_still_explain_themselves(self):
        silent = self.message({"rc": 2, "stdout_lines": [], "stderr_lines": []})
        self.assertTrue(silent.endswith("The end of its output: none"))
        # On Enterprise Linux and with a local content file the usg task was skipped.
        skipped = self.message({"changed": False, "skipped": True, "skip_reason": "Conditional result was False"})
        self.assertEqual(skipped, "The vendor scanner produced no results on lab-ubuntu. "
                                  "Rerun with -v to see the scanner output.")


def render(expression, **variables):
    """Render a playbook expression with the Ansible filters and tests the STIG tasks use."""
    environment = NativeEnvironment(undefined=jinja2.StrictUndefined)
    environment.filters.update({
        "from_json": json.loads, "basename": os.path.basename, "dirname": os.path.dirname,
        "dict2items": lambda value: [{"key": key, "value": item} for key, item in value.items()],
        "items2dict": lambda value: {item["key"]: item["value"] for item in value},
        "regex_replace": lambda value, pattern, replacement: re.sub(pattern, replacement, value)})
    environment.tests.update({"match": lambda value, pattern: re.match(pattern, value) is not None,
                              "abs": os.path.isabs, "exists": os.path.exists})
    return environment.from_string(expression).render(**variables)


SCAN = "playbooks/tasks/stig_scan.yml"
STIG_PROFILE = "xccdf_org.ssgproject.content_profile_stig"


def in_order(play):
    """The tasks of a play as they run, with those of the file that both STIG jobs import."""
    shared = "../tasks/stig_before_fixes.yml"
    return [step for task in play["tasks"] for step in
            (tasks("playbooks/tasks/stig_before_fixes.yml") if task.get("ansible.builtin.import_tasks") == shared else [task])]


def scan_task(prefix):
    return next(task for task in walk(tasks(SCAN)) if task.get("name", "").startswith(prefix))


def kept(summary):
    """What the scan tasks keep of the summarizer's answer; nothing when it printed no JSON."""
    return render(scan_task("Keep what the scan found")["ansible.builtin.set_fact"]["stig_report"], stig_summary=summary)


class StigMessageTests(unittest.TestCase):
    def test_no_message_carries_a_folded_line_break(self):
        """In a folded YAML scalar a more-indented line keeps its line break, which would show in the job output."""
        def strings(node, key=""):
            if isinstance(node, dict):
                for name, value in node.items():
                    # Most messages are put together from variables.
                    yield from strings(value, "msg" if key == "vars" else name)
            elif isinstance(node, list):
                for value in node:
                    yield from strings(value, key)
            elif isinstance(node, str) and key in ("msg", "fail_msg"):
                yield node

        for path in (SCAN, *STIG_PLAYBOOKS):
            for text in strings(tasks(path)):
                outside = re.sub(r"\{\{.*?\}\}", "", text.strip(), flags=re.S)
                with self.subTest(path=path, text=text[:50]):
                    self.assertNotIn("\n", outside)


class ContentFolderTests(unittest.TestCase):
    """stig_content_file may name the system's content folder, which then holds exactly one DISA benchmark."""

    PROFILE = "xccdf_mil.disa.stig_profile_MAC-1_Classified"

    def verdict(self, content_file, stat, found=None, profile=PROFILE):
        task = scan_task("Refuse a missing file, a placeholder or an incomplete profile ID")
        variables = {"stig_content_file": content_file, "stig_content_profile": profile, "stig_content_stat": {"stat": stat},
                     "stig_content_found": {"files": [{"path": f"/opt/ansible-lab/{content_file}/{name}"}
                                                      for name in found]} if found is not None else {"skipped": True}}
        for name in ("stig_content_names", "stig_content_is_folder", "stig_content_profile_problem", "stig_content_problem"):
            variables[name] = render(task["vars"][name], **variables)
        accepted = all(render(condition if "{{" in condition else "{{ " + condition + " }}", **variables)
                       for condition in task["ansible.builtin.assert"]["that"])
        return accepted, render(task["ansible.builtin.assert"]["fail_msg"], **variables)

    def test_a_file_is_accepted_as_before(self):
        accepted, _message = self.verdict("content/rhel/9/U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml",
                                          {"exists": True, "isreg": True, "isdir": False})
        self.assertTrue(accepted)
        accepted, message = self.verdict("content/rhel/9/missing.xml", {"exists": False})
        self.assertFalse(accepted)
        self.assertTrue(message.startswith("There is no file content/rhel/9/missing.xml in the lab folder yet. Copy an XML"))

    def test_a_folder_stands_for_the_one_benchmark_in_it(self):
        folder = {"exists": True, "isreg": False, "isdir": True}
        accepted, _message = self.verdict("content/rhel/9", folder, ["U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml"])
        self.assertTrue(accepted)
        accepted, message = self.verdict("content/rhel/9", folder, [])
        self.assertFalse(accepted)
        self.assertTrue(message.startswith("The folder content/rhel/9 holds no DISA benchmark, "
                                           "a file whose name ends in _Benchmark.xml. DISA publishes one for RHEL 9, Oracle "
                                           "Linux 9 and Ubuntu 24.04; audit any other system without a file. Copy an XML"))
        accepted, message = self.verdict("content/rhel/9", folder, ["U_RHEL_9_V2R9_STIG_SCAP_1-3_Benchmark.xml",
                                                                   "U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml"])
        self.assertFalse(accepted)
        self.assertIn("holds 2 DISA benchmarks (U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml, "
                      "U_RHEL_9_V2R9_STIG_SCAP_1-3_Benchmark.xml); keep the one to scan with. Copy an XML", message)

    def test_a_short_profile_id_is_named_as_the_problem_not_the_folder(self):
        folder = {"exists": True, "isreg": False, "isdir": True}
        for content_file, stat, found in (("content/rhel/9", folder, ["U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml"]),
                                          ("content/rhel/9/U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml",
                                           {"exists": True, "isreg": True, "isdir": False}, None)):
            with self.subTest(content_file=content_file):
                accepted, message = self.verdict(content_file, stat, found, profile="MAC-1_Classified")
                self.assertFalse(accepted)
                self.assertTrue(message.startswith("stig_content_profile is not a full profile ID. Copy an XML"), message)
                self.assertNotIn("holds", message)

    def test_the_folder_is_searched_on_the_controller_for_disa_names_only(self):
        task = scan_task("List the DISA benchmarks in a content folder on the controller")
        self.assertEqual((task["delegate_to"], task["become"]), ("localhost", False))
        self.assertEqual(task["ansible.builtin.find"]["patterns"], "*_Benchmark.xml")
        self.assertEqual(task["when"], "stig_content_stat.stat.isdir | default(false)")
        chosen = scan_task("Scan with the one benchmark the content folder holds")
        self.assertEqual(chosen["when"], task["when"])
        self.assertEqual(chosen["ansible.builtin.set_fact"], {"stig_content_source": "{{ stig_content_found.files[0].path }}"})


class ExceptionsFileTests(unittest.TestCase):
    """An exceptions (XCCDF tailoring) file leaves rules out of the scan and of the fixes, and every run says so."""

    DESCRIBED = {"tailoring_id": "xccdf_site_tailoring_default", "benchmark": "/usr/share/xml/scap/ssg/content/ssg-rhel9-ds.xml",
                 "profile_id": STIG_PROFILE + "_site", "extends": STIG_PROFILE, "title": "Site exceptions",
                 "left_out": ["xccdf_org.ssgproject.content_rule_grub2_password",
                              "xccdf_org.ssgproject.content_group_partitions"],
                 "left_out_count": 2, "selected_count": 0, "values_set": 1, "sha256": "ab" * 32}

    def source(self, **variables):
        facts = scan_task("Note whether this scan uses a local SCAP content file or an exceptions file")
        seen = {"stig_content_file": "", "stig_report_folder": "rhel/9", "stig_tailoring_file": "", "inventory_hostname": "app01",
                "ansible_search_path": ["/opt/ansible-lab/playbooks/tasks"], **variables}
        own = render(facts["vars"]["stig_own_exceptions"], **seen)
        return render(facts["ansible.builtin.set_fact"]["stig_tailoring_source"], stig_own_exceptions=own, **seen)

    def test_the_named_file_wins_and_a_system_folder_has_a_default(self):
        self.assertEqual(self.source(stig_tailoring_file="content/site.xml"), "/opt/ansible-lab/content/site.xml")
        self.assertEqual(self.source(stig_tailoring_file="/srv/site.xml"), "/srv/site.xml")
        self.assertEqual(self.source(), "/opt/ansible-lab/content/rhel/9/tailoring.xml")
        # A machine's own file comes before the one of its system.
        with tempfile.TemporaryDirectory() as lab:
            content = Path(lab, "content/rhel/9")
            content.mkdir(parents=True)
            (content / "tailoring-app01.xml").touch()
            where = {"ansible_search_path": [f"{lab}/playbooks/tasks"]}
            self.assertEqual(self.source(**where), f"{content}/tailoring-app01.xml")
            self.assertEqual(self.source(**where, inventory_hostname="app02"), f"{content}/tailoring.xml")
            self.assertEqual(self.source(**where, stig_tailoring_file="content/site.xml"), f"{lab}/content/site.xml")
        # The default fits the vendor's content, so a DISA file scan needs the file named.
        self.assertEqual(self.source(stig_content_file="content/rhel/9"), "")

    def test_a_default_file_is_used_only_when_it_exists(self):
        look = scan_task("Look for an exceptions file on the controller")
        self.assertEqual((look["delegate_to"], look["become"], look["when"]),
                         ("localhost", False, "stig_tailoring_source | length > 0"))
        expression = scan_task("Note whether this scan uses an exceptions file")["ansible.builtin.set_fact"]["stig_tailored"]
        for named_file, stat, expected in (("content/site.xml", {"stat": {"exists": False}}, True),
                                           ("", {"stat": {"exists": True}}, True),
                                           ("", {"stat": {"exists": False}}, False),
                                           ("", {"skipped": True}, False)):
            with self.subTest(named_file=named_file, stat=stat):
                self.assertIs(render(expression, stig_tailoring_file=named_file, stig_tailoring_stat=stat), expected)

    def verdict(self, read, family="RedHat", local_content=False, usg_profile="disa_stig",
                content_profile="xccdf_mil.disa.stig_profile_MAC-1_Classified"):
        task = scan_task("Refuse an exceptions file that cannot be read or extends another profile")
        variables = {"stig_tailoring_read": read, "stig_local_content": local_content, "stig_profile_el": STIG_PROFILE,
                     "stig_usg_profile": usg_profile, "stig_content_profile": content_profile,
                     "ansible_facts": {"os_family": family}, "inventory_hostname": "lab-rhel",
                     "stig_tailoring_source": "/opt/ansible-lab/content/rhel/9/tailoring.xml"}
        for name in ("stig_tailoring_seen", "stig_tailoring_base", "stig_tailoring_error", "stig_tailoring_id_ok",
                     "stig_tailoring_problem"):
            variables[name] = render(task["vars"][name], **variables)
        # Ansible evaluates the conditions in order and stops at the first false one.
        accepted = all(render("{{ " + condition + " }}", **variables) for condition in task["ansible.builtin.assert"]["that"])
        return accepted, render(task["ansible.builtin.assert"]["fail_msg"], **variables)

    def read(self, **changes):
        return {"rc": 0, "stdout": json.dumps(dict(self.DESCRIBED, **changes)), "stderr": ""}

    def test_a_file_that_extends_the_runs_profile_is_accepted(self):
        self.assertTrue(self.verdict(self.read())[0])
        # Ubuntu's usg calls its STIG profile disa_stig, stig or stig-v1r6, the same profile ID in each release,
        # and a run without a name takes the latest of them.
        for usg_profile in ("disa_stig", "stig", "stig-v1r6", ""):
            with self.subTest(usg_profile=usg_profile):
                self.assertTrue(self.verdict(self.read(), family="Debian", usg_profile=usg_profile)[0])
        # With a DISA file, the base is the profile chosen for that file.
        disa = self.read(extends="xccdf_mil.disa.stig_profile_MAC-1_Classified",
                         profile_id="xccdf_mil.disa.stig_profile_MAC-1_Classified_site")
        self.assertTrue(self.verdict(disa, local_content=True)[0])

    def test_a_file_for_another_profile_cannot_replace_the_baseline(self):
        other = "xccdf_org.ssgproject.content_profile_cis"
        for arguments in ({"family": "RedHat"}, {"family": "Debian"}, {"family": "RedHat", "local_content": True}):
            with self.subTest(**arguments):
                accepted, message = self.verdict(self.read(extends=other), **arguments)
                self.assertFalse(accepted)
                self.assertIn(f"Its profile {STIG_PROFILE}_site extends {other}, and this run scans with ", message)
                self.assertIn("Nothing was scanned or changed.", message)

    def test_on_ubuntu_a_file_is_checked_against_the_stig_profile_or_refused(self):
        # usg takes the profile from the file, so a file must never decide the baseline by itself.
        cis = "xccdf_org.ssgproject.content_profile_cis_level1_server"
        # A file for another baseline under any of the STIG profile's names, or none.
        for usg_profile in ("disa_stig", "stig", "stig-v1r6", ""):
            with self.subTest(usg_profile=usg_profile):
                accepted, message = self.verdict(self.read(extends=cis), family="Debian", usg_profile=usg_profile)
                self.assertFalse(accepted)
                self.assertIn(f"extends {cis}, and this run scans with {STIG_PROFILE}.", message)
        # Another usg profile: the base is unknown, so neither a STIG file nor a matching one is used.
        for extends in (STIG_PROFILE, cis):
            with self.subTest(extends=extends):
                accepted, message = self.verdict(self.read(extends=extends), family="Debian",
                                                 usg_profile="cis_level1_server-v1.0.0")
                self.assertFalse(accepted)
                self.assertIn("This run uses the Ubuntu Security Guide profile cis_level1_server-v1.0.0, and an exceptions "
                              "file is only checked against its STIG profile. It must be", message)

    def test_a_profile_id_that_is_no_xccdf_id_is_named_as_the_problem(self):
        accepted, message = self.verdict(self.read(profile_id="site_exceptions"))
        self.assertFalse(accepted)
        self.assertIn("Its profile ID site_exceptions is not a full XCCDF profile ID. It must be", message)
        self.assertNotIn("this run scans with", message)

    def test_an_unreadable_file_is_refused_with_the_readers_words(self):
        error = "Cannot read the tailoring file: Expected one Profile in the tailoring file, found 2\n"
        accepted, message = self.verdict({"rc": 1, "stdout": "", "stderr": error})
        self.assertFalse(accepted)
        closing = (" It must be an XCCDF tailoring file with one profile that extends the profile this run uses; "
                   "chapter 9 shows how to make one with the vendor's own tool. Nothing was scanned or changed.")
        self.assertEqual(message, "The exceptions file tailoring.xml cannot be used on lab-rhel. " + error.strip() + "." + closing)
        # The reader's sentence ends once: an error that brings its own period gets no second one.
        missing = "Cannot read the tailoring file: [Errno 2] No such file or directory: '/opt/ansible-lab/content/none.xml'"
        for stderr in (missing, missing + ".\n"):
            _accepted, message = self.verdict({"rc": 1, "stdout": "", "stderr": stderr})
            self.assertIn("none.xml'." + closing, message)
            self.assertNotIn("..", message.replace("playbooks/../", ""))
        # A profile ID that could not be an oscap argument is refused as well.
        self.assertFalse(self.verdict(self.read(profile_id="stig; reboot"))[0])

    def test_every_run_names_the_file_its_hash_and_what_it_leaves_out(self):
        task = scan_task("Name the exceptions file and what it leaves out")
        variables = {"inventory_hostname": "lab-rhel", "stig_tailoring": self.DESCRIBED,
                     "stig_tailoring_source": "/opt/ansible-lab/content/rhel/9/tailoring.xml"}
        def message(described):
            variables["stig_tailoring"] = described
            for name in ("stig_tailoring_left_out", "stig_tailoring_refined", "stig_tailoring_refined_note"):
                variables[name] = render(task["vars"][name], **variables)
            return render(task["ansible.builtin.debug"]["msg"], **variables)

        self.assertEqual(message(self.DESCRIBED),
                         f"lab-rhel: exceptions file tailoring.xml (SHA-256 {'ab' * 32}) extends {STIG_PROFILE}, "
                         "leaves out 2 rule(s) or group(s), sets 1 value(s) and refines 0 rule(s). Left out: "
                         "grub2_password, partitions. What it leaves out is neither scanned nor fixed in this run, unless "
                         "an ID matches no rule, which the log says after the scan; record who accepted each exception.")
        many = dict(self.DESCRIBED, left_out=[f"xccdf_org.ssgproject.content_rule_r{n}" for n in range(45)], left_out_count=45)
        self.assertIn("r39, and 5 more. What it leaves out", message(many))
        # Only the benchmark's prefix is cut: a name that contains _rule_ or _group_ stays whole.
        odd = dict(self.DESCRIBED, left_out_count=3,
                   left_out=["xccdf_org.ssgproject.content_rule_group_unique_id",
                             "xccdf_org.ssgproject.content_rule_gid_passwd_group_same",
                             "xccdf_mil.disa.stig_rule_SV-258155r1045300_rule"])
        self.assertIn("Left out: group_unique_id, gid_passwd_group_same, SV-258155r1045300_rule. What", message(odd))
        # A rule whose role, severity or weight the file changes is named too.
        refined = dict(self.DESCRIBED, rules_refined=["xccdf_org.ssgproject.content_rule_sshd_set_idle_timeout"],
                       rules_refined_count=1)
        self.assertIn("sets 1 value(s) and refines 1 rule(s). Left out: grub2_password, partitions. Refined, with another "
                      "role, severity or weight than the profile gives: sshd_set_idle_timeout. What it leaves out",
                      message(refined))

    def commands(self, tailored, local_content=False, controller=False):
        variables = {"stig_tailored": tailored, "stig_tailoring_remote": "/var/log/stig-scans/S/tailoring.xml" if tailored else "",
                     "stig_tailoring": self.DESCRIBED, "stig_local_content": local_content, "stig_profile_el": STIG_PROFILE,
                     "stig_content_profile": "xccdf_mil.disa.stig_profile_MAC-1_Classified", "stig_usg_chosen": "stig-v1r6",
                     "stig_fetch_remote_resources": False, "stig_remote_dir": "/var/log/stig-scans/S", "stig_phase": "audit",
                     "stig_datastream": "/usr/share/xml/scap/ssg/content/ssg-rhel9-ds.xml"}
        chosen = scan_task("Choose the profile this run scans with")["ansible.builtin.set_fact"]
        variables["stig_scan_profile"] = render(chosen["stig_scan_profile"], **variables)
        self.assertEqual(render(chosen["stig_tailoring_remote"], **variables), variables["stig_tailoring_remote"])
        apply = tasks("playbooks/stig/apply.yml")[0]["tasks"]
        # The Ubuntu fix builds its command from three task variables.
        usg_fix = named(apply, "Apply the vendor remediation on Ubuntu")
        variables.update(stig_is_controller=controller, stig_keep_ssh_client=usg_fix["vars"]["stig_keep_ssh_client"],
                         stig_usg_fix=render(usg_fix["vars"]["stig_usg_fix"], **variables))
        variables["stig_keep_output"] = render(usg_fix["vars"]["stig_keep_output"], **variables)
        variables["item"] = "remediate"
        return {name: render(task["ansible.builtin.command"]["argv"], **variables) for name, task in (
            ("el", scan_task("Scan Enterprise Linux against the vendor STIG profile")),
            ("usg", scan_task("Scan Ubuntu with the Ubuntu Security Guide STIG profile")),
            ("local", scan_task("Scan against the profile in the local content file")),
            ("el_fix", named(apply, "Apply the vendor remediation on Enterprise Linux")),
            ("usg_fix", named(apply, "Apply the vendor remediation on Ubuntu")))}

    def test_without_an_exceptions_file_the_commands_are_the_earlier_ones(self):
        commands = self.commands(False)
        stream, folder = "/usr/share/xml/scap/ssg/content/ssg-rhel9-ds.xml", "/var/log/stig-scans/S"
        self.assertEqual(commands["el"], ["oscap", "xccdf", "eval", "--profile", STIG_PROFILE, "--results",
                                          f"{folder}/audit.xml", "--report", f"{folder}/audit.html", stream])
        self.assertEqual(commands["usg"], ["usg", "audit", "stig-v1r6", "--results-file", f"{folder}/audit.xml",
                                           "--html-file", f"{folder}/audit.html"])
        self.assertEqual(commands["el_fix"], ["oscap", "xccdf", "eval", "--remediate", "--profile", STIG_PROFILE, "--results",
                                              f"{folder}/remediate.xml", "--report", f"{folder}/remediate.html", stream])
        # usg fix keeps no record of its own, so its output goes to a file beside the scans.
        self.assertEqual(commands["usg_fix"][:2] + commands["usg_fix"][3:],
                         ["/bin/sh", "-c", "usg-fix", "usg", "fix", "stig-v1r6"])
        self.assertIn(f"log={folder}/remediate.log;", commands["usg_fix"][2])
        self.assertEqual(self.commands(False, local_content=True)["local"],
                         ["oscap", "xccdf", "eval", "--profile", "xccdf_mil.disa.stig_profile_MAC-1_Classified", "--results",
                          f"{folder}/audit.xml", "--report", f"{folder}/audit.html", f"{folder}/content.xml"])

    def test_the_ubuntu_fix_gives_the_ssh_client_its_files_back(self):
        # usg works with umask 077 and leaves the SSH client's files for root only, which ends ssh for every other
        # account, on a controller for semaphore. The fix and the repair are one command: no later task could connect.
        for controller, tailored, tail in ((False, False, ["usg", "fix", "stig-v1r6"]), (True, False, ["usg", "fix", "stig-v1r6"]),
                                           (True, True, ["usg", "fix", "--tailoring-file", "/var/log/stig-scans/S/tailoring.xml"])):
            argv = self.commands(tailored, controller=controller)["usg_fix"]
            self.assertEqual(argv[:2] + argv[3:], ["/bin/sh", "-c", "usg-fix"] + tail)
        script = argv[2]
        self.assertIn("/etc/ssh/ssh_config.d", script)
        with tempfile.TemporaryDirectory() as work:
            folder, binaries = Path(work, "ssh_config.d"), Path(work, "bin")
            folder.mkdir()
            binaries.mkdir()
            (folder / "50-site.conf").write_text("Host *\n")
            (folder / "50-site.conf").chmod(0o644)
            (folder / "notes.txt").write_text("not a configuration file\n")
            (folder / "notes.txt").chmod(0o600)
            # A stand-in usg: it writes its files and its output as usg does and ends with a status of its own.
            (binaries / "usg").write_text(f"#!/bin/sh\necho \"usg $*\"\numask 077\necho 'Host *' > {folder}/00-cipher-list.conf\n"
                                          f"echo 'Host *' > {folder}/00-mac-list.conf\n"
                                          "for n in $(seq 40); do echo \"Remediating rule $n/40\" >&2; done\nexit 3\n")
            (binaries / "usg").chmod(0o755)
            script = script.replace("/etc/ssh/ssh_config.d", str(folder)).replace("/var/log/stig-scans/S", work)
            result = subprocess.run(["/bin/sh", "-c", script, *argv[3:]], capture_output=True, text=True, timeout=30,
                                    env={"PATH": f"{binaries}{os.pathsep}/usr/bin:/bin"})
            # The whole output is in the file; the task shows its end, where the reason for a failure is.
            log = Path(work, "remediate.log").read_text().splitlines()
            self.assertEqual((len(log), log[0]), (41, "usg fix --tailoring-file /var/log/stig-scans/S/tailoring.xml"))
            self.assertEqual((result.returncode, result.stdout.splitlines(), result.stderr), (3, log[-20:], ""))
            modes = {path.name: oct(path.stat().st_mode & 0o777) for path in folder.iterdir()}
            self.assertEqual(modes, {"00-cipher-list.conf": "0o644", "00-mac-list.conf": "0o644",
                                     "50-site.conf": "0o644", "notes.txt": "0o600"})

    def test_with_one_every_scan_and_fix_uses_the_file_and_its_profile(self):
        commands = self.commands(True)
        remote, tailored = "/var/log/stig-scans/S/tailoring.xml", STIG_PROFILE + "_site"
        # oscap: the vendor's documented pair, --tailoring-file with the file's profile as --profile.
        for name in ("el", "el_fix"):
            with self.subTest(command=name):
                argv = commands[name]
                self.assertEqual(argv[argv.index("--tailoring-file") + 1], remote)
                self.assertEqual(argv[argv.index("--profile") + 1], tailored)
                self.assertNotIn(STIG_PROFILE, argv)
        # usg: the file instead of a profile name, as Canonical documents it.
        self.assertEqual(commands["usg"][:4], ["usg", "audit", "--tailoring-file", remote])
        self.assertNotIn("disa_stig", commands["usg"])
        self.assertEqual(commands["usg_fix"][-4:], ["usg", "fix", "--tailoring-file", remote])
        local = self.commands(True, local_content=True)["local"]
        self.assertEqual(local[3:7], ["--tailoring-file", remote, "--profile", tailored])

    def test_the_file_reaches_the_target_root_only_and_the_summary_reads_the_controllers_copy(self):
        copy = scan_task("Copy the exceptions file to the target")
        self.assertEqual(copy["when"], "stig_tailored")
        self.assertEqual(copy["ansible.builtin.copy"], {"src": "{{ stig_tailoring_source }}", "dest": "{{ stig_tailoring_remote }}",
                                                        "owner": "root", "group": "root", "mode": "0600"})
        summarize = scan_task("Summarize the fetched XCCDF result on the controller")
        folder = render(summarize["vars"]["stig_host_dir"], stig_fetch_dir="/srv/u/stig-reports/rhel/9/S",
                        inventory_hostname="lab-rhel")

        def argv(phase, tailored=False):
            return render(summarize["ansible.builtin.command"]["argv"], stig_phase=phase, stig_tailored=tailored,
                          ansible_search_path=["/opt/ansible-lab/playbooks/tasks"], stig_host_dir=folder,
                          stig_tailoring_source="/opt/t.xml")

        def base(phase):
            return ["/usr/bin/python3", "/opt/ansible-lab/scripts/summarize_xccdf.py", f"{folder}/{phase}.xml",
                    "--findings", f"{folder}/{phase}-findings.csv", "--summary", f"{folder}/{phase}-summary.json"]

        self.assertEqual(folder, "/srv/u/stig-reports/rhel/9/S/lab-rhel")
        self.assertEqual(argv("before"), base("before"))
        self.assertEqual(argv("before", tailored=True), base("before") + ["--tailoring", "/opt/t.xml"])
        # After the fixes the summary also reads the scan before them and what oscap recorded in between.
        self.assertEqual(argv("after"), base("after") + ["--before", f"{folder}/before.xml", "--fixes", f"{folder}/remediate.xml",
                                                         "--fixes", f"{folder}/remediate-again.xml"])

    def test_both_playbooks_take_the_variable_and_apply_fixes_after_the_first_scan(self):
        for playbook in STIG_PLAYBOOKS:
            with self.subTest(playbook=playbook):
                self.assertEqual(tasks(playbook)[0]["vars"]["stig_tailoring_file"], "")
        names = [task["name"] for task in tasks("playbooks/stig/apply.yml")[0]["tasks"]]
        # The scan before the fixes checks the file, chooses its profile and copies it to the target.
        self.assertLess(names.index("Record the posture before remediation"),
                        names.index("Apply the vendor remediation on Enterprise Linux"))


class ReleaseAndFindingsLineTests(unittest.TestCase):
    """Each scan says which STIG release its content follows and lists the failing rules by category."""

    SUMMARY = {"content": {"line": "STIG release V2R9: profile 'DISA STIG for Red Hat Enterprise Linux 9' in 'Guide' 0.1.82, "
                                   "file /usr/share/xml/scap/ssg/content/ssg-rhel9-ds.xml, scanner cpe:/a:redhat:openscap:1.3.14",
                           "from_disa": False},
               "failed_by_category": {"CAT I": 2, "CAT II": 9, "CAT III": 3, "unrated": 1},
               "failed_cat_i": ["RHEL-09-212010 (grub2_password): Set Boot Loader Password in grub2",
                                "RHEL-09-671010 (sysctl_crypto_fips_enabled): Set kernel parameter"],
               "failed_cat_i_ids": ["RHEL-09-212010", "RHEL-09-671010"],
               "undecided_cat_i_ids": ["RHEL-09-231190"],
               "findings_file": "/srv/u/stig-reports/rhel/9/S/lab-rhel/audit-findings.csv",
               "has_scanner_errors_or_unknowns": False}

    def line(self, prefix, summary=None, **variables):
        task = scan_task(prefix)
        stdout = json.dumps(self.SUMMARY if summary is None else summary)
        variables = {"inventory_hostname": "lab-rhel", "stig_report": kept({"rc": 0, "stdout": stdout}),
                     "stig_local_content": False, "stig_tailored": False, **variables}
        if not render("{{ " + task["when"] + " }}", **variables):
            return False, ""
        for name, expression in task["vars"].items():
            variables[name] = render(expression, **variables)
        return True, render(task["ansible.builtin.debug"]["msg"], **variables)

    def test_the_release_line_names_content_and_exceptions(self):
        shown, text = self.line("Say which STIG release and content the scan measured")
        self.assertTrue(shown)
        self.assertEqual(text, "lab-rhel: " + self.SUMMARY["content"]["line"] + "; no exceptions file. Compare the release "
                               "with the one DISA lists for this system before you report results.")
        _shown, text = self.line("Say which STIG release and content the scan measured", stig_tailored=True,
                                 stig_tailoring={"left_out_count": 3}, stig_tailoring_source="/opt/lab/content/rhel/9/tailoring.xml")
        self.assertIn("; with exceptions file tailoring.xml, which leaves out 3 rule(s) or group(s). Compare", text)
        # What the file changed and added, and without the ID that matched no rule.
        effect = {"left_out_unknown": ["rule_x"], "rules_added": ["service_sshd_disabled"],
                  "values_changed": ["var_accounts_passwords_pam_faillock_deny is 100 instead of 3"]}
        _shown, text = self.line("Say which STIG release and content the scan measured", dict(self.SUMMARY, tailoring=effect),
                                 stig_tailored=True, stig_tailoring={"left_out_count": 3}, stig_tailoring_source="/x/tailoring.xml")
        self.assertIn("which leaves out 2 rule(s) or group(s), changes 1 value(s): var_accounts_passwords_pam_faillock_deny is "
                      "100 instead of 3, adds 1 rule(s) to the profile: service_sshd_disabled. Compare", text)
        _shown, text = self.line("Say which STIG release and content the scan measured", stig_local_content=True,
                                 stig_content_source="/opt/lab/content/rhel/9/U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml")
        self.assertIn("1.3.14, copied from U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml; no exceptions file.", text)

    def test_the_failing_rules_line_counts_categories_and_names_cat_i(self):
        shown, text = self.line("List the failing rules by severity category")
        self.assertTrue(shown)
        counts = ("CAT I (high) 2, CAT II (medium) 9, CAT III (low) 3, without a category 1. CAT I: RHEL-09-212010, "
                  "RHEL-09-671010. CAT I the scan did not decide: RHEL-09-231190. Every failing, unchecked or errored rule is in "
                  "/srv/u/stig-reports/rhel/9/S/lab-rhel/audit-findings.csv.")
        # The vendor's severity is not DISA's category, and the line says where that one is.
        self.assertEqual(text, "lab-rhel: failing rules by the vendor's rating: " + counts + " DISA rates some rules "
                               "differently. For a report, take the categories from DISA: from a scan with its SCAP file, where "
                               "it publishes one for this system, or from the STIG itself.")
        disa = dict(self.SUMMARY, content=dict(self.SUMMARY["content"], from_disa=True))
        self.assertEqual(self.line("List the failing rules by severity category", disa)[1],
                         "lab-rhel: failing rules by DISA category: " + counts)
        # An earlier summarizer says neither whose rating it is nor what the scan did not decide.
        earlier = {key: value for key, value in self.SUMMARY.items() if key != "undecided_cat_i_ids"}
        earlier["content"] = {"line": self.SUMMARY["content"]["line"]}
        self.assertIn("by the vendor's rating: CAT I (high) 2, CAT II (medium) 9, CAT III (low) 3, without a category 1. CAT I: "
                      "RHEL-09-212010, RHEL-09-671010. Every", self.line("List the failing rules by severity category", earlier)[1])
        clean = dict(self.SUMMARY, failed_by_category={"CAT I": 0, "CAT II": 0, "CAT III": 0, "unrated": 0},
                     failed_cat_i=[], failed_cat_i_ids=[], undecided_cat_i_ids=[])
        self.assertIn("without a category 0. Every failing", self.line("List the failing rules by severity category", clean)[1])

    def test_a_summary_without_the_new_keys_shows_neither_line(self):
        # A summary that lacks the release and the categories still reports its counts, without the two lines.
        earlier = {"outcome_instances": {"pass": 1}, "has_scanner_errors_or_unknowns": False}
        for prefix in ("Say which STIG release and content the scan measured", "List the failing rules by severity category"):
            with self.subTest(task=prefix):
                self.assertFalse(self.line(prefix, earlier)[0])
        unavailable = kept({"rc": 1, "stdout": "", "stderr": "Cannot summarize assessment"})
        task = scan_task("List the failing rules by severity category")
        self.assertFalse(render("{{ " + task["when"] + " }}", stig_report=unavailable))


class PerSystemPlaybookTests(unittest.TestCase):
    """playbooks/stig/<system>/<version>/ hold thin wrappers around the shared STIG playbooks."""

    SAMPLE_FACTS = {"RedHat-9": ("RedHat", "9.8", "9"), "AlmaLinux-9": ("AlmaLinux", "9.8", "9"),
                    "Rocky-9": ("Rocky", "9.6", "9"), "OracleLinux-9": ("OracleLinux", "9.8", "9"), "Ubuntu-24.04": ("Ubuntu", "24.04", "24")}

    def os_key(self, playbook, facts):
        play = tasks(playbook)[0]
        task = named(play["pre_tasks"], "Name this host's system")
        distribution, version, major = facts
        return native(task["ansible.builtin.set_fact"]["stig_os_key"], ansible_facts={
            "distribution": distribution, "distribution_version": version,
            "distribution_major_version": major}).strip()

    def test_each_seeded_system_has_an_audit_and_an_apply_wrapper(self):
        systems = load("seed-semaphore").STIG_SYSTEMS
        found = sorted(str(p.relative_to(ROOT / "playbooks" / "stig")) for p in (ROOT / "playbooks/stig").rglob("*")
                       if p.is_file())
        # The two shared playbooks, and one pair of thin ones per system and version.
        self.assertEqual(found, sorted(["apply.yml", "audit.yml"] + [f"{folder}/{kind}.yml" for _l, folder, _g, _f in systems
                                                                    for kind in ("apply", "audit")]))
        scopes = set()
        for _label, folder, _group, _file in systems:
            for kind, shared in (("audit", "audit.yml"), ("apply", "apply.yml")):
                with self.subTest(playbook=f"{folder}/{kind}.yml"):
                    (entry,) = tasks(f"playbooks/stig/{folder}/{kind}.yml")
                    self.assertEqual(entry["ansible.builtin.import_playbook"], f"../../{shared}")
                    self.assertEqual(entry["vars"]["stig_report_folder"], folder)
                    scopes.add(entry["vars"]["stig_os_scope"])
        self.assertEqual(scopes, set(self.SAMPLE_FACTS))

    def test_the_shared_playbooks_name_each_system_as_its_wrapper_does(self):
        for playbook in STIG_PLAYBOOKS:
            play = tasks(playbook)[0]
            self.assertEqual(play["vars"]["stig_os_scope"], "")
            names = [t["name"] for t in play["pre_tasks"]]
            self.assertLess(names.index("Check scope and supported operating system"),
                            names.index("Name this host's system the way the per-system playbooks do"))
            for scope, facts in self.SAMPLE_FACTS.items():
                with self.subTest(playbook=playbook, scope=scope):
                    self.assertEqual(self.os_key(playbook, facts), scope)

    def test_a_run_over_every_system_uses_each_hosts_own_folder(self):
        # The folder holds a host's reports and its exceptions file, so a general run and a per-system run agree.
        # The key comes from the host's facts, but only a folder of the reviewed list can come out of it.
        systems = yaml.safe_load((ROOT / "playbooks/vars/stig_systems.yml").read_text())["stig_systems"]
        for playbook in STIG_PLAYBOOKS:
            folder = tasks(playbook)[0]["vars"]["stig_report_folder"]
            for scope, facts in self.SAMPLE_FACTS.items():
                with self.subTest(playbook=playbook, scope=scope):
                    chosen = native(folder, stig_systems=systems, stig_os_key=self.os_key(playbook, facts))
                    wrapper = tasks(f"playbooks/stig/{chosen}/audit.yml")[0]["vars"]
                    self.assertEqual((wrapper["stig_os_scope"], wrapper["stig_report_folder"]), (scope, chosen))
            for crafted in (("../../inventories", "9", "9"), ("Ubuntu", "24.04/../../../x", "24"), ("RedHat", "8.10", "8")):
                with self.subTest(playbook=playbook, crafted=crafted):
                    with self.assertRaises(jinja2.UndefinedError):
                        native(folder, stig_systems=systems, stig_os_key=self.os_key(playbook, crafted))

    def test_the_system_names_in_messages_match_the_seeded_templates(self):
        systems = yaml.safe_load((ROOT / "playbooks/vars/stig_systems.yml").read_text())["stig_systems"]
        seeded = load("seed-semaphore").STIG_SYSTEMS
        wrappers = {tasks(f"playbooks/stig/{folder}/audit.yml")[0]["vars"]["stig_os_scope"]: (label, folder)
                    for label, folder, _group, _file in seeded}
        self.assertEqual({key: (value["label"], value["folder"]) for key, value in systems.items()}, wrappers)
        for playbook in STIG_PLAYBOOKS:
            self.assertEqual(tasks(playbook)[0]["vars_files"], ["../vars/stig_systems.yml"])

    def test_an_audit_with_no_host_of_its_system_stops_with_an_explanation(self):
        audit = tasks("playbooks/stig/audit.yml")[0]["pre_tasks"]
        stop = named(audit, "Stop when no host in the run has the system this playbook audits")
        self.assertIn("select('equalto', stig_os_scope)", " ".join(stop["when"]))
        names = [t["name"] for t in audit]
        self.assertLess(names.index(stop["name"]), next(i for i, t in enumerate(audit)
                                                        if t.get("ansible.builtin.meta") == "end_host"))

    def test_audit_skips_and_apply_refuses_another_system(self):
        audit = tasks("playbooks/stig/audit.yml")[0]["pre_tasks"]
        end = next(t for t in audit if t.get("ansible.builtin.meta") == "end_host")
        self.assertEqual(end["when"], "stig_os_scope | length > 0 and stig_os_key != stig_os_scope")
        apply = tasks("playbooks/stig/apply.yml")[0]["pre_tasks"]
        refusal = named(apply, "Refuse a host that another system's playbook covers")
        condition = refusal["ansible.builtin.assert"]["that"][0]
        for scope, key, accepted in (("", "Rocky-9", True), ("RedHat-9", "RedHat-9", True),
                                     ("RedHat-9", "AlmaLinux-9", False)):
            with self.subTest(scope=scope, key=key):
                self.assertIs(native("{{ " + condition + " }}", stig_os_scope=scope, stig_os_key=key), accepted)
        names = [t["name"] for t in apply]
        self.assertLess(names.index(refusal["name"]), next(i for i, t in enumerate(apply)
                                                           if "stig_confirm" in json.dumps(t)))

    def test_reports_of_a_per_system_run_land_in_its_folder(self):
        for playbook in STIG_PLAYBOOKS:
            expression = tasks(playbook)[0]["vars"]["stig_fetch_dir"]
            with self.subTest(playbook=playbook):
                rendered = jinja2.Environment().from_string(expression).render(
                    lookup=lambda _kind, _name: "/srv/u", stig_report_folder="rhel/9", stig_stamp="S")
                self.assertEqual(rendered.strip(), "/srv/u/stig-reports/rhel/9/S")

    def test_every_host_of_one_run_shares_its_report_folder(self):
        def now(utc=False, fmt=None):
            self.assertIs(utc, True)
            return datetime.datetime(2026, 10, 19, 14, 25, 30).strftime(fmt)

        for playbook in STIG_PLAYBOOKS:
            play = tasks(playbook)[0]
            with self.subTest(playbook=playbook):
                # A play variable is templated for each host from its own facts and clock.
                self.assertNotIn("stig_stamp", play["vars"])
                self.assertIn("{{ stig_stamp }}", play["vars"]["stig_remote_dir"])
                stamp = named(play["pre_tasks"], "Use one report folder for the whole run")
                # run_once sets the fact on every host of the batch, and tags keep it in tagged runs.
                self.assertIs(stamp["run_once"], True)
                self.assertIn("always", stamp["tags"])
                # It must not run before the preflight gathers facts; see FactCacheTests.
                names = [t["name"] for t in play["pre_tasks"]]
                preflight = names.index("Check scope and supported operating system")
                self.assertGreater(names.index(stamp["name"]), preflight)
                expression = stamp["ansible.builtin.set_fact"]["stig_stamp"]
                rendered = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(expression).render(now=now)
                self.assertEqual(rendered, "20261019T142530Z")


class FactCacheTests(unittest.TestCase):
    """In ansible-core 2.21 a run_once task, even a debug, stores one shared object as the fact
    cache of every host that has none yet. Those hosts then share the facts the preflight
    gathers, and each sees the system of whichever host gathered last."""

    def test_no_run_once_task_runs_before_the_hosts_have_facts(self):
        checked = 0
        for playbook in FEATURE_PLAYBOOKS:
            for play in yaml.safe_load(playbook.read_text()):
                gathered = play.get("gather_facts", True)
                for task in walk(play.get("pre_tasks", []) + play.get("tasks", [])):
                    if task.get("run_once"):
                        checked += 1
                        with self.subTest(playbook=playbook.name, task=task["name"]):
                            self.assertTrue(gathered, "this run_once task runs before fact gathering")
                    gathered = gathered or "ansible.builtin.setup" in task
        self.assertGreaterEqual(checked, len(STIG_PLAYBOOKS))


class PrivilegeTests(unittest.TestCase):
    """Only the preflight's two reads, and tasks on the controller, run without sudo."""

    PROBES = ("Gather operating-system facts", "Verify the operating system's package bindings are ready")
    SUDO_PLAYBOOKS = ("playbooks/baseline/baseline.yml", "playbooks/examples/users.yml", "playbooks/examples/webserver.yml",
                      "playbooks/patching/patch.yml", "playbooks/operations/reboot.yml") + STIG_PLAYBOOKS
    # Actions that run on the controller without opening a connection to the host.
    CONTROLLER_ACTIONS = {"assert", "debug", "fail", "include_vars", "meta", "set_fact"}

    def test_the_preflight_reads_run_without_sudo(self):
        preflight = tasks("playbooks/tasks/preflight.yml")
        for name in self.PROBES:
            with self.subTest(task=name):
                self.assertIs(named(preflight, name)["become"], False)

    def test_stig_runs_use_no_sudo_before_choosing_their_hosts(self):
        # A host of another system is skipped or refused at the decision, before any sudo password
        # reaches it; a wrong one counts toward faillock on a STIG-hardened host.
        for playbook, decision in (("playbooks/stig/audit.yml", "Leave hosts of other systems to their own playbook"),
                                   ("playbooks/stig/apply.yml", "Refuse a host that another system's playbook covers")):
            play = tasks(playbook)[0]
            self.assertIs(play["gather_facts"], False)
            names = [t["name"] for t in play["pre_tasks"]]
            for task in walk(play["pre_tasks"][:names.index(decision)]):
                action = next(key for key in task if key.startswith("ansible.builtin."))
                with self.subTest(playbook=playbook, task=task["name"]):
                    self.assertTrue(action.removeprefix("ansible.builtin.") in self.CONTROLLER_ACTIONS
                                    or task.get("become") is False)

    def test_every_other_task_on_a_target_keeps_the_plays_sudo(self):
        for playbook in self.SUDO_PLAYBOOKS:
            play = tasks(playbook)[0]
            self.assertIs(play["become"], True)
            for task in walk(play.get("pre_tasks", []) + play.get("tasks", []) + play.get("handlers", [])):
                if task.get("become") is False:
                    with self.subTest(playbook=playbook, task=task["name"]):
                        self.assertTrue(task["name"] in self.PROBES or task.get("delegate_to") == "localhost")


    def test_no_option_is_split_by_a_comma_in_a_bracketed_list(self):
        # YAML reads [df, --output=size,used] as three items. Every option that takes a
        # comma-separated value must therefore arrive whole, and no item may be a bare word
        # that only makes sense as the rest of such a value.
        for name in ("report.yml", "reboot.yml", "password.yml"):
            for play in tasks(f"playbooks/operations/{name}"):
                for task in play.get("pre_tasks", []) + play.get("tasks", []) + play.get("post_tasks", []):
                    command = task.get("ansible.builtin.command")
                    if not isinstance(command, dict) or "argv" not in command:
                        continue
                    with self.subTest(playbook=name, task=task["name"]):
                        self.assertTrue(all(isinstance(item, str) for item in command["argv"]), command["argv"])
                        if command["argv"][0] == "df":
                            # No path: df ends in error for one that is missing, and a list of paths forgets a file system.
                            # Network shares and what is always full, such as Azure's disc for a new VM (udf), stay out.
                            self.assertEqual(command["argv"], ["df", "--local", "--output=size,used,avail,pcent,target", "--block-size=1M"]
                                             + [f"--exclude-type={kind}" for kind in ("tmpfs", "devtmpfs", "efivarfs", "squashfs",
                                                                                      "overlay", "iso9660", "udf")])

    def test_the_health_report_never_asks_for_sudo(self):
        # It runs right after Ping, before Semaphore holds a sudo password.
        play = tasks("playbooks/operations/report.yml")[0]
        self.assertIs(play["become"], False)
        for task in walk(play["pre_tasks"] + play["tasks"]):
            with self.subTest(task=task["name"]):
                self.assertNotEqual(task.get("become"), True)
                self.assertNotIn("become_user", task)


try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar, trust_as_template
except ImportError:  # CI and the gate install ansible-core; without it these tests are skipped.
    Templar = None


def trusted(value):
    """Mark playbook text as a template, as Ansible does for what it reads from a playbook."""
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, list):
        return [trusted(item) for item in value]
    if isinstance(value, dict):
        return {key: trusted(item) for key, item in value.items()}
    return value


def rendered(play, variables, value):
    """value as ansible-core renders it, with the play's variables worked out lazily from these.

    Ansible keeps the backslashes of a string literal in an expression, where plain Jinja
    would read escapes, so regular expressions are checked with its own templating.
    """
    # Registered results and extra variables take precedence over play variables, as in Ansible.
    templar = Templar(loader=DataLoader(), variables=dict(trusted(play["vars"]), **variables))
    return templar.template(trusted(value))


def encoded(text):
    return {"content": base64.b64encode(text.encode()).decode(), "encoding": "base64"}


def command(rc, *lines):
    return {"rc": rc, "stdout": "\n".join(lines), "stdout_lines": list(lines), "changed": False}


SKIPPED = {"changed": False, "skipped": True, "skip_reason": "Conditional result was False"}


@unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
class ReadOnlyOperationsTests(unittest.TestCase):
    """report.yml only reads, in check mode too, and reports instead of failing."""

    READS = {"ansible.builtin.slurp", "ansible.builtin.stat", "ansible.builtin.command", "ansible.builtin.setup",
             "ansible.builtin.find"}
    CONTROLLER = {f"ansible.builtin.{action}" for action in PrivilegeTests.CONTROLLER_ACTIONS}

    def test_every_task_only_reads_and_reports_no_change_even_in_check_mode(self):
        play = tasks("playbooks/operations/report.yml")[0]
        probes_that_may_fail = set()
        for task in walk(play["pre_tasks"] + play["tasks"]):
            module = next(key for key in task if key.startswith("ansible.builtin."))
            with self.subTest(task=task["name"]):
                self.assertIn(module, self.READS | self.CONTROLLER)
                if module == "ansible.builtin.command":
                    self.assertIs(task["changed_when"], False)
                    # Commands are skipped in check mode unless told otherwise.
                    self.assertIs(task["check_mode"], False)
                    if task.get("failed_when") is False:
                        probes_that_may_fail.add(task["name"])
                self.assertNotIn("ignore_errors", task)
        # Only reading the file systems may fail the host; every other probe reports unknown.
        commands = {t["name"] for t in walk(play["tasks"]) if "ansible.builtin.command" in t}
        self.assertEqual(commands - probes_that_may_fail, {"Measure every local file system"})

    def report(self, facts, **registered):
        play = tasks("playbooks/operations/report.yml")[0]
        variables = dict(inventory_hostname=facts.pop("host"), ansible_facts=facts, **registered)
        summary = named(play["tasks"], "Summarize each host")["ansible.builtin.debug"]["msg"]
        verdict = named(play["tasks"], "Say whether each host needs attention")["ansible.builtin.debug"]["msg"]
        self.assertIsInstance(rendered(play, variables, "{{ report_attention }}"), list)
        return ([" ".join(line.split()) for line in rendered(play, variables, summary)],
                rendered(play, variables, verdict))

    # 2026-12-25 08:00:00 UTC on the host's own clock, which the ages below are counted from.
    NOW = 1798185600
    LOGIN = {"user_id": "svc_ansible", "date_time": {"epoch": str(NOW), "date": "2026-12-25"}}
    UBUNTU = {"host": "lab-ubuntu", "distribution": "Ubuntu", "distribution_version": "24.04",
              "os_family": "Debian", "kernel": "6.8.0-88-generic", **LOGIN}
    ALMA = {"host": "lab-alma", "distribution": "AlmaLinux", "distribution_version": "9.6",
            "os_family": "RedHat", "kernel": "5.14.0-503.el9.x86_64", **LOGIN}

    @classmethod
    def sources(cls, *hours_ago):
        """What the find module returns when the servers of Ubuntu's package sources last answered at these times."""
        return {"changed": False, "files": [{"path": f"/var/lib/apt/lists/{number}_InRelease", "ctime": cls.NOW - hours * 3600}
                                            for number, hours in enumerate(hours_ago)]}

    @staticmethod
    def dnf(*updates, checked="5:30:12"):
        """What dnf 4.14 prints: the updates and, on standard error, when it last checked the enabled repositories."""
        line = f"Last metadata expiration check: {checked} ago on Fri Dec 25 02:29:48 2026."
        return dict(command(0, *updates), stderr=line if checked else "")

    @staticmethod
    def password(expires):
        return command(0, "Last password change\t\t\t\t\t: 2026-10-11", f"Password expires\t\t\t\t\t: {expires}",
                       "Password inactive\t\t\t\t\t: never", "Account expires\t\t\t\t\t\t: never")

    @staticmethod
    def disks(*rows):
        """What df --output=size,used,avail,pcent,target prints for the local file systems."""
        return command(0, "1M-blocks  Used Avail Use% Mounted on", *(f"    {numbers} {mount}" for numbers, mount in rows))

    def healthy(self, **changes):
        return dict({
            "report_uptime": encoded("93784.55 180000.10\n"),
            "report_meminfo": encoded("MemTotal:        4028000 kB\nMemFree:  100 kB\nMemAvailable:    3021000 kB\n"),
            "report_disk_fs": self.disks(("19940  4567 14340  25%", "/"), ("1014   203   811  20%", "/boot")),
            "report_failed": command(0),
            "report_reboot_marker": {"changed": False, "stat": {"exists": False}},
            "report_kernels": SKIPPED,
            "report_clock": command(0, "NTP=yes", "NTPSynchronized=yes"),
            "report_apt": command(0, "NOTE: This is only a simulation!", "0 upgraded, 0 newly installed."),
            "report_dnf": SKIPPED,
            "report_sources": self.sources(5.5, 5.4),
            "report_chage": self.password("never"),
        }, **changes)

    def test_a_healthy_host_is_ok(self):
        summary, verdict = self.report(dict(self.UBUNTU), **self.healthy())
        self.assertEqual(summary, [
            "lab-ubuntu: Ubuntu 24.04, kernel 6.8.0-88-generic, up 1 d 2 h 3 min",
            "File system /: 25% used, 14340 MiB free of 19940 MiB. Memory: 25% used, 2950 MiB available of 3933 MiB.",
            "Failed systemd units: 0",
            "Reboot pending: no",
            "Time: synchronized",
            "Pending package updates: none (package data 0 d 5 h old)",
            "Password of svc_ansible: never expires"])
        self.assertEqual(verdict, "lab-ubuntu: OK")

    def test_everything_that_needs_attention_is_listed_on_one_line(self):
        units = ["● nfs.mount loaded failed failed NFS", "-.mount loaded failed failed Root"] + [
            f"unit{n}.service loaded failed failed Unit {n}" for n in range(5)]
        summary, verdict = self.report(dict(self.ALMA), **self.healthy(
            report_meminfo=encoded("MemTotal: 2048000 kB\nMemAvailable: 102400 kB\n"),
            report_disk_fs=self.disks(("19940 18943   997  95%", "/")),
            report_failed=command(0, *units),
            report_reboot_marker=SKIPPED,
            report_kernels=command(0, "1730000000 5.14.0-570.el9.x86_64", "1727000000 5.14.0-503.el9.x86_64"),
            report_clock=command(0, "NTP=no", "NTPSynchronized=no"),
            report_apt=SKIPPED,
            # A notice that a plugin prints before dnf reads its options is no package, as on RHEL.
            report_dnf=self.dnf("Not root, Subscription Management repositories not updated",
                                "bash.x86_64", "kernel-core.x86_64", "bash.x86_64")))
        self.assertIn("Failed systemd units: 7: nfs.mount, -.mount, unit0.service, unit1.service, unit2.service, ...",
                      summary)
        self.assertIn("Reboot pending: yes (running 5.14.0-503.el9.x86_64, newest installed 5.14.0-570.el9.x86_64)",
                      summary)
        self.assertIn("Pending package updates: 2 (package data 0 d 5 h old)", summary)
        self.assertEqual(verdict, "lab-alma: needs attention: file system / 95% full; memory 95% used; "
                                  "7 failed systemd unit(s); reboot pending; clock not synchronized, time service "
                                  "inactive; 2 package update(s) pending")

    def test_the_fullest_file_system_counts(self):
        # RHEL's image in Azure: / has 2 GB and hardly fills, /var is a volume of its own. The STIG asks for one of
        # their own for /var/log/audit too, and a hardened machine stops when that one is full.
        for mount, disk, line, verdict in (
                ("/var", "10230  9923   307  97%", "File system /var: 97% used, 307 MiB free of 10230 MiB.",
                 "lab-ubuntu: needs attention: file system /var 97% full"),
                ("/var/log/audit", "10230 10230     0 100%", "File system /var/log/audit: 100% used, 0 MiB free of 10230 MiB.",
                 "lab-ubuntu: needs attention: file system /var/log/audit 100% full"),
                ("/data", "10230   307  9923   3%", "File system /home: 11% used, 1814 MiB free of 2038 MiB.", "lab-ubuntu: OK")):
            with self.subTest(mount=mount):
                summary, said = self.report(dict(self.UBUNTU), **self.healthy(report_disk_fs=self.disks(
                    ("2038   174  1864   9%", "/"), (disk, mount), ("2038   224  1814  11%", "/home"))))
                self.assertTrue(summary[1].startswith(line), summary[1])
                self.assertEqual(said, verdict)

    def test_a_file_system_that_does_not_answer_does_not_hide_the_others(self):
        measure = named(tasks("playbooks/operations/report.yml")[0]["tasks"], "Measure every local file system")
        play = tasks("playbooks/operations/report.yml")[0]
        # df ends with 1 as soon as one of them fails. Only a machine on which it lists none cannot be read.
        for answer, failed in ((dict(self.disks(("19940  4567 14340  25%", "/")), rc=1), False), (command(1), True),
                               ({"rc": 2, "msg": "[Errno 2] No such file or directory: b'df'"}, True)):
            with self.subTest(answer=answer):
                self.assertIs(rendered(play, {"report_disk_fs": answer}, "{{ " + measure["failed_when"] + " }}"), failed)

    def test_pending_updates_ask_for_attention_from_their_limit_on(self):
        # Machines that are patched every week have new updates a day later. 0 leaves them to that job.
        for limit, updates, asks in ((1, 0, False), (1, 3, True), (50, 49, False), (50, 50, True), (0, 0, False), (0, 87, False),
                                     # A value that a survey or the table of a variable group hands over as text.
                                     ("0", 87, False), ("50", 87, True)):
            with self.subTest(limit=limit, updates=updates):
                lines = [f"Inst package{number} [1] (2 Ubuntu:24.04/noble-updates [amd64])" for number in range(updates)]
                summary, said = self.report(dict(self.UBUNTU), report_update_limit=limit,
                                            **self.healthy(report_apt=command(0, *lines)))
                self.assertIn(f"Pending package updates: {updates or 'none'} (package data 0 d 5 h old)", summary)
                self.assertEqual(said, "lab-ubuntu: " + (f"needs attention: {updates} package update(s) pending" if asks else "OK"))
        # Old package data still asks: nobody knows then what is pending.
        _summary, said = self.report(dict(self.UBUNTU), report_update_limit=0, **self.healthy(report_sources=self.sources(72)))
        self.assertEqual(said, "lab-ubuntu: needs attention: package data 3 d 0 h old, run Patch preview")

    def test_probes_that_cannot_read_are_reported_not_failed(self):
        summary, verdict = self.report(dict(self.ALMA), **self.healthy(
            report_failed=command(1), report_reboot_marker=SKIPPED, report_kernels=command(1),
            report_clock=command(1), report_apt=SKIPPED, report_dnf=command(1)))
        self.assertIn("Failed systemd units: unknown, systemctl could not list them", summary)
        self.assertIn("Reboot pending: unknown", summary)
        self.assertIn("Time: unknown", summary)
        self.assertIn("Pending package updates: not checked; the local package data could not be read without sudo",
                      summary)
        # Nobody looked, so this is no OK either.
        self.assertEqual(verdict, "lab-alma: needs attention: failed systemd units could not be listed; reboot need "
                                  "unknown; time synchronization unknown; package updates not checked, run Patch preview")

    def test_old_package_data_is_never_an_all_clear(self):
        # Seen on 25 December 2026: "none" and "OK" on a machine with 60 updates and lists 12 days old.
        # One source that answered an hour ago does not make the others new.
        summary, verdict = self.report(dict(self.UBUNTU), **self.healthy(report_sources=self.sources(1, 291.5)))
        self.assertIn("Pending package updates: unknown (package data 12 d 3 h old)", summary)
        self.assertEqual(verdict, "lab-ubuntu: needs attention: package data 12 d 3 h old, run Patch preview")
        alma = dict(report_reboot_marker=SKIPPED, report_apt=SKIPPED, report_kernels=command(0, "1 5.14.0-503.el9.x86_64"))
        summary, verdict = self.report(dict(self.ALMA), **self.healthy(
            **alma, report_dnf=self.dnf("bash.x86_64", checked="2 days, 0:00:12")))
        self.assertIn("Pending package updates: at least 1 (package data 2 d 0 h old)", summary)
        self.assertEqual(verdict, "lab-alma: needs attention: 1 package update(s) pending; package data 2 d 0 h old, "
                                  "run Patch preview")
        # Just under the two days, and a server that answered in the second after the facts were read.
        for age, ubuntu, checked in (("1 d 23 h", 47.9, "1 day, 23:59:59"), ("0 d 0 h", -0.001, "0:00:03")):
            for name, host in (("lab-ubuntu", dict(self.UBUNTU)), ("lab-alma", dict(self.ALMA))):
                with self.subTest(age=age, host=name):
                    data = dict(report_sources=self.sources(ubuntu)) if name == "lab-ubuntu" else dict(
                        alma, report_dnf=self.dnf(checked=checked))
                    summary, verdict = self.report(host, **self.healthy(**data))
                    self.assertIn(f"Pending package updates: none (package data {age} old)", summary)
                    self.assertEqual(verdict, f"{name}: OK")

    def test_no_package_data_is_never_an_all_clear(self):
        # apt counts no updates without its lists, and dnf none without an enabled repository, as on a
        # RHEL machine whose registration has lapsed. Neither says so.
        for host, data in ((self.UBUNTU, {"report_sources": self.sources()}),
                           (self.ALMA, {"report_reboot_marker": SKIPPED, "report_apt": SKIPPED,
                                        "report_kernels": command(0, "1 5.14.0-503.el9.x86_64"), "report_dnf": self.dnf(checked=None)})):
            with self.subTest(host=host["host"]):
                summary, verdict = self.report(dict(host), **self.healthy(**data))
                self.assertIn("Pending package updates: unknown (no package data)", summary)
                self.assertEqual(verdict, f"{host['host']}: needs attention: no package data, run Patch preview")

    def test_the_age_of_the_package_data_comes_from_apts_sources_and_from_dnf_itself(self):
        play = tasks("playbooks/operations/report.yml")[0]
        # Each source has one InRelease or Release file, whose change time apt sets at every answer.
        sources = named(play["tasks"], "Read when each Ubuntu package source last answered")
        self.assertEqual(sources["ansible.builtin.find"], {"paths": "/var/lib/apt/lists", "patterns": "*Release"})
        self.assertEqual((sources["register"], sources["when"]), ("report_sources", "ansible_facts['os_family'] == 'Debian'"))
        # With --quiet dnf keeps the time of its last check to itself, and in another language it has other words.
        count = named(play["tasks"], "Count pending Enterprise Linux updates")
        self.assertNotIn("--quiet", count["ansible.builtin.command"]["argv"])
        # Microsoft's repository signs its metadata, and an account without sudo cannot accept the key for its own use.
        self.assertLessEqual({"--cacheonly", "--setopt=*.repo_gpgcheck=0"}, set(count["ansible.builtin.command"]["argv"]))
        self.assertEqual(count["environment"], {"LC_ALL": "C"})

    def test_a_password_that_ends_soon_is_named_while_the_account_can_still_log_in(self):
        job, by_hand = ", run Set the sudo password", ", set it again as docs/runbooks.md shows"
        self.assertIn(job.removeprefix(", run "), load("seed-semaphore").LESSON_OF)
        cases = (
            ("2026-12-25", "expires on 2026-12-25, in 0 day(s)", job),
            ("2027-01-08", "expires on 2027-01-08, in 14 day(s)", job),
            ("2027-01-09", "expires on 2027-01-09, in 15 day(s)", None),
            # Seen over a connection that was still open: the next login would be refused, and with it any job.
            ("2026-12-10", "expired on 2026-12-10", by_hand),
            ("password must be changed", "must be changed at the next login", by_hand),
        )
        for expires, text, remedy in cases:
            with self.subTest(expires=expires):
                summary, verdict = self.report(dict(self.UBUNTU), **self.healthy(report_chage=self.password(expires)))
                self.assertIn(f"Password of svc_ansible: {text}", summary)
                self.assertEqual(verdict, f"lab-ubuntu: needs attention: password of svc_ansible {text}{remedy}" if remedy
                                 else "lab-ubuntu: OK")
        # Without chage, or where it may not answer, the report goes on.
        summary, verdict = self.report(dict(self.UBUNTU), **self.healthy(report_chage={"rc": 2, "msg": "No such file"}))
        self.assertIn("Password of svc_ansible: expiry unknown, chage could not read it", summary)
        self.assertEqual(verdict, "lab-ubuntu: OK")

    def test_the_running_newest_kernel_needs_no_reboot(self):
        summary, verdict = self.report(dict(self.ALMA, kernel="5.14.0-570.el9.x86_64"), **self.healthy(
            report_reboot_marker=SKIPPED, report_apt=SKIPPED,
            report_kernels=command(0, "1727000000 5.14.0-503.el9.x86_64", "1730000000 5.14.0-570.el9.x86_64"),
            report_dnf=self.dnf()))
        self.assertIn("Reboot pending: no", summary)
        self.assertEqual(verdict, "lab-alma: OK")

    def test_an_oracle_linux_kernel_is_compared_with_its_own_kind(self):
        play = tasks("playbooks/operations/report.yml")[0]
        query = named(play["tasks"], "List the installed Enterprise Linux kernels")["ansible.builtin.command"]["argv"]
        uek = "6.12.0-204.92.4.el9uek.x86_64"
        for kernel, package in ((uek, "kernel-uek-core"), ("5.14.0-687.61.1.el9_8.x86_64", "kernel-core")):
            with self.subTest(kernel=kernel):
                self.assertEqual(rendered(play, {"ansible_facts": {"kernel": kernel}}, query)[-1], package)
        oracle = dict(self.ALMA, host="lab-oracle", distribution="OracleLinux", distribution_version="9.8", kernel=uek)
        for newest, answer in ((uek, "no"), ("6.12.0-205.1.1.el9uek.x86_64", "yes")):
            with self.subTest(newest=newest):
                summary, _verdict = self.report(dict(oracle), **self.healthy(
                    report_reboot_marker=SKIPPED, report_apt=SKIPPED, report_dnf=self.dnf(),
                    report_kernels=command(0, f"1700000000 {uek}", f"1798000000 {newest}")))
                self.assertTrue(any(line.startswith(f"Reboot pending: {answer}") for line in summary), summary)

    def test_the_ubuntu_reboot_marker_counts(self):
        _summary, verdict = self.report(dict(self.UBUNTU), **self.healthy(
            report_reboot_marker={"changed": False, "stat": {"exists": True}},
            report_apt=command(0, "Inst libc6 [2.39-0ubuntu8.5] (2.39-0ubuntu8.6 Ubuntu:24.04/noble-updates [amd64])",
                               "Conf libc6 (2.39-0ubuntu8.6 Ubuntu:24.04/noble-updates [amd64])")))
        self.assertEqual(verdict, "lab-ubuntu: needs attention: reboot pending; 1 package update(s) pending")


class RebootTests(unittest.TestCase):
    """reboot.yml reboots exactly one acknowledged host, and only outside check mode."""

    def play(self):
        return tasks("playbooks/operations/reboot.yml")[0]

    def test_the_seeded_answer_is_the_one_the_playbook_accepts(self):
        expression = self.play()["vars"]["reboot_confirm"]
        prompt = load("seed-semaphore").REBOOT_PROMPT[0]
        for choice in prompt["values"]:
            self.assertIs(native(expression, **{prompt["name"]: choice["value"]}), True)
        self.assertIs(native(expression), False)
        for answer in ("", "reboot now", prompt["values"][0]["name"]):
            with self.subTest(answer=answer):
                self.assertIs(native(expression, **{prompt["name"]: answer}), False)

    def test_one_host_and_the_acknowledgement_are_checked_before_any_connection(self):
        pre = self.play()["pre_tasks"]
        names = [t["name"] for t in pre]
        preflight = names.index("Check scope and supported operating system")
        one = named(pre, "Reboot exactly one target per run")
        ack = named(pre, "Require an explicit acknowledgement")
        self.assertEqual(one["ansible.builtin.assert"]["that"], ["ansible_play_hosts_all | length == 1"])
        for task in (one, ack):
            self.assertLess(names.index(task["name"]), preflight)
            self.assertIn("always", task["tags"])
        that = ack["ansible.builtin.assert"]["that"]
        for confirm, check_mode, passes in ((True, False, True), (False, False, False), (False, True, True)):
            with self.subTest(confirm=confirm, check_mode=check_mode):
                self.assertIs(all(native("{{ " + c + " }}", reboot_confirm=confirm, ansible_check_mode=check_mode)
                                  for c in that), passes)
        # A key=value string is refused, as for the STIG approval.
        self.assertIs(native("{{ " + that[0] + " }}", reboot_confirm="true"), False)

    def test_the_controller_itself_is_refused_before_the_reboot(self):
        play = self.play()
        names = [task["name"] for task in play["tasks"]]
        guard = named(play["tasks"], "Refuse to reboot the controller this run comes from")
        # After the read it compares, and before the reboot.
        self.assertLess(names.index("Read the boot ID before the reboot"), names.index(guard["name"]))
        self.assertLess(names.index(guard["name"]), names.index("Reboot and wait for the target to answer again"))
        self.assertNotIn("when", guard)
        [that] = guard["ansible.builtin.assert"]["that"]
        self.assertEqual(that, "reboot_id_before != lookup('ansible.builtin.file', "
                               "'/proc/sys/kernel/random/boot_id') | trim")
        self.assertIn("Nothing was changed.", guard["ansible.builtin.assert"]["fail_msg"])

    @unittest.skipUnless(Templar and Path("/proc/sys/kernel/random/boot_id").exists(),
                         "needs ansible-core, as CI installs it, and Linux")
    def test_the_guard_compares_with_the_boot_id_of_the_machine_ansible_runs_on(self):
        play = self.play()
        [that] = named(play["tasks"], "Refuse to reboot the controller")["ansible.builtin.assert"]["that"]
        here = Path("/proc/sys/kernel/random/boot_id").read_text()
        # ansible-playbook loads the plugin lists at its start; a bare Templar does not.
        from ansible.plugins.loader import init_plugin_loader
        try:
            init_plugin_loader([])
        except RuntimeError:  # set up already by an earlier test
            pass
        for content, allowed in ((here, False), ("1111-aaaa\n", True)):
            with self.subTest(content=content):
                variables = self.registered(reboot_boot_id_before=encoded(content))
                self.assertIs(rendered(play, variables, "{{ " + that + " }}"), allowed)

    def test_check_mode_reads_and_reboots_nothing(self):
        play = self.play()
        reboots = [t for t in walk(play["tasks"]) if "ansible.builtin.reboot" in t]
        self.assertEqual(len(reboots), 1)
        self.assertEqual(reboots[0]["when"], "not ansible_check_mode")
        self.assertGreaterEqual(reboots[0]["ansible.builtin.reboot"]["reboot_timeout"], 600)
        after = named(play["tasks"], "Read the target after the reboot")
        self.assertEqual(after["when"], "not ansible_check_mode")
        preview = named(play["tasks"], "Say what a real run would do")
        self.assertEqual(preview["when"], "ansible_check_mode")
        for task in walk(play["tasks"]):
            if "ansible.builtin.command" in task:
                with self.subTest(task=task["name"]):
                    self.assertIs(task["changed_when"], False)
                    # The reads before the reboot also run in check mode, for its preview.
                    if task["name"] not in {t["name"] for t in after["block"]}:
                        self.assertIs(task["check_mode"], False)

    def registered(self, **changes):
        return dict({
            "inventory_hostname": "lab-alma", "reboot_target_ack": "REBOOT NOW", "ansible_check_mode": False,
            "reboot_boot_id_before": encoded("1111-aaaa\n"), "reboot_uptime_before": encoded("200000.5 1.0\n"),
            "reboot_failed_before": command(0, "unit.service loaded failed failed Unit"),
            "reboot_system_state": command(0, "running"),
            "reboot_boot_id_after": encoded("2222-bbbb\n"), "reboot_uptime_after": encoded("41.9 3.0\n"),
            "reboot_failed_after": command(0),
        }, **changes)

    def messages(self, **changes):
        play = self.play()
        variables = self.registered(**changes)
        report = named(play["tasks"], "Read the target after the reboot")["block"][-1]["ansible.builtin.debug"]["msg"]
        preview = named(play["tasks"], "Say what a real run would do")["ansible.builtin.debug"]["msg"]
        return ([" ".join(line.split()) for line in rendered(play, variables, report)],
                " ".join(rendered(play, variables, preview).split()))

    @unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
    def test_the_report_compares_the_boot_before_and_after(self):
        report, preview = self.messages()
        self.assertEqual(report, [
            "lab-alma rebooted and answers again.",
            "Boot ID: 1111-aaaa before, 2222-bbbb now (changed).",
            "Uptime: 2 d 7 h 33 min before, 41 s now.",
            "System state: running.",
            "Failed systemd units now: 0 (before the reboot: 1)."])
        self.assertEqual(preview, "CHECK MODE: a real run reboots lab-alma now and waits up to 15 minutes for it to "
                                  "answer again. Boot ID 1111-aaaa, up 2 d 7 h 33 min, 1 failed systemd unit(s). The "
                                  "acknowledgement was given. Nothing was changed.")
        report, preview = self.messages(reboot_system_state=command(124), reboot_target_ack="",
                                        reboot_failed_after=command(1, "Failed to connect to bus"))
        self.assertIn("System state: still starting after 5 minutes, or unknown.", report)
        self.assertIn("Failed systemd units now: unknown, systemctl could not list them (before the reboot: 1).",
                      report)
        report, _preview = self.messages(reboot_failed_after=command(0, "● nfs.mount loaded failed failed NFS"))
        self.assertIn("Failed systemd units now: 1: nfs.mount (before the reboot: 1).", report)
        self.assertIn("A real run also needs the acknowledgement, REBOOT NOW.", preview)


class PatchControllerTests(unittest.TestCase):
    """A patch run that reaches the controller it comes from never reboots it."""

    def block(self):
        [play] = yaml.safe_load((ROOT / "playbooks" / "patching" / "patch.yml").read_text())
        return play, named(play["tasks"], "Detect and optionally handle a reboot after real patching")["block"]

    def test_the_reboot_is_skipped_for_the_controller_itself(self):
        play, block = self.block()
        [reboot] = [task for task in block if "ansible.builtin.reboot" in task]
        self.assertEqual(reboot["when"], "lab_reboot_needed and allow_reboot and not lab_is_controller")
        read = named(play["tasks"], "Read the boot ID")
        self.assertEqual(read["ansible.builtin.slurp"]["src"], "/proc/sys/kernel/random/boot_id")
        # The controller is recognized before the first package changes, which already need to know it.
        names = [task["name"] for task in play["tasks"]]
        self.assertEqual(names[:4], [read["name"], "Recognize the controller this run comes from",
                                     "Refresh the Ubuntu package lists, in a preview too",
                                     "Upgrade Ubuntu packages without removals"])
        # The reboot handling runs only after real patching.
        guarded = named(play["tasks"], "Detect and optionally handle a reboot after real patching")
        self.assertEqual(guarded["when"], "not ansible_check_mode")

    @unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
    def test_needrestart_is_suspended_only_on_the_controller_itself(self):
        # After a library update Ubuntu's needrestart restarts Semaphore, which would end the run halfway.
        for playbook, task_name, fact in (("patching/patch.yml", "Upgrade Ubuntu packages without removals", "lab_is_controller"),
                                          ("stig/apply.yml", "Apply the vendor remediation on Ubuntu", "stig_is_controller")):
            with self.subTest(playbook=playbook):
                [play] = yaml.safe_load((ROOT / "playbooks" / playbook).read_text())
                task = named(play["tasks"], task_name)
                self.assertEqual(task["when"], "ansible_facts['os_family'] == 'Debian'")
                self.assertEqual(rendered(play, {fact: True}, task["environment"]), {"NEEDRESTART_SUSPEND": "1"})
                self.assertEqual(rendered(play, {fact: False}, task["environment"]), {})
                names = [entry["name"] for entry in in_order(play)]
                self.assertLess(names.index("Recognize the controller this run comes from"), names.index(task_name))

    @unittest.skipUnless(Templar and Path("/proc/sys/kernel/random/boot_id").exists(),
                         "needs ansible-core, as CI installs it, and Linux")
    def test_the_controller_is_told_apart_by_its_boot_id_and_reported(self):
        play, block = self.block()
        from ansible.plugins.loader import init_plugin_loader
        try:
            init_plugin_loader([])
        except RuntimeError:  # set up already by an earlier test
            pass
        here = Path("/proc/sys/kernel/random/boot_id").read_text()
        fact = named(play["tasks"], "Recognize the controller")["ansible.builtin.set_fact"]["lab_is_controller"]
        report = named(block, "Report the completed patch result")
        services = ("Services were not restarted on this controller, so that the run could finish: run sudo "
                    "needrestart from its own terminal when no task is running, or reboot it.")
        cases = ((here, True, True, "required and left alone: lab-alma is the controller this run comes from, and "
                                    "its reboot would stop the run. Restart it from its own terminal when no task "
                                    "is running, with sudo systemctl reboot"),
                 ("1111-aaaa\n", True, True, "completed and connection restored"),
                 (here, True, False, "required; left for the operator"),
                 (here, False, True, "not requested by the operating system"))
        for content, needed, allowed, expected in cases:
            with self.subTest(controller=content == here, needed=needed, allowed=allowed):
                variables = {"inventory_hostname": "lab-alma", "lab_boot_id": encoded(content),
                             "lab_reboot_needed": needed, "allow_reboot": allowed,
                             "ansible_facts": {"os_family": "RedHat"}}
                is_controller = rendered(play, variables, fact)
                self.assertIs(is_controller, content == here)
                variables.update(lab_is_controller=is_controller,
                                 lab_controller_note=trusted(report["vars"]["lab_controller_note"]),
                                 lab_services_note=trusted(report["vars"]["lab_services_note"]))
                reboots = rendered(play, variables, "{{ lab_reboot_needed and allow_reboot and not lab_is_controller }}")
                self.assertIs(reboots, needed and allowed and content != here)
                variables.update(lab_services_suffix=rendered(play, variables, report["vars"]["lab_services_suffix"]))
                message = " ".join(rendered(play, variables, report["ansible.builtin.debug"]["msg"]).split())
                self.assertEqual(message, f"lab-alma: updates completed. Reboot {expected}.")
                # Only an Ubuntu controller is told that its services still wait for a restart.
                variables["ansible_facts"] = {"os_family": "Debian"}
                variables.update(lab_services_suffix=rendered(play, variables, report["vars"]["lab_services_suffix"]))
                raw = rendered(play, variables, report["ansible.builtin.debug"]["msg"])
                self.assertEqual(" ".join(raw.split()), f"lab-alma: updates completed. Reboot {expected}."
                                                        + (f" {services}" if content == here else ""))
                # The sentence about the services follows on the same line of the log.
                self.assertNotIn(".\n", raw)


class PatchPreviewTests(unittest.TestCase):
    """A preview reads fresh package data, so that it shows what the apply installs."""

    @unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
    def test_a_preview_refreshes_the_ubuntu_lists_and_changes_no_package(self):
        # The apt module refreshes nothing in check mode. With lists 12 days old, a preview
        # showed changed=0 on a machine where the apply then installed 60 updates.
        [play] = yaml.safe_load((ROOT / "playbooks" / "patching" / "patch.yml").read_text())
        refresh = named(play["tasks"], "Refresh the Ubuntu package lists")
        self.assertIs(refresh["check_mode"], False)
        self.assertIs(refresh["changed_when"], False)
        self.assertEqual(refresh["when"], "ansible_facts['os_family'] == 'Debian'")
        # The preview always asks the servers. An apply within the hour works from the same lists.
        for check_mode, valid in ((True, 0), (False, 3600)):
            self.assertEqual(rendered(play, {"ansible_check_mode": check_mode}, refresh["ansible.builtin.apt"]),
                             {"update_cache": True, "cache_valid_time": valid, "lock_timeout": 600,
                              "auto_install_module_deps": False})
        # Nothing else that changes a machine runs for real in a preview, and the upgrade works from those lists.
        self.assertEqual([task["name"] for task in walk(play["tasks"]) if task.get("check_mode") is False],
                         [refresh["name"], "List the enabled Enterprise Linux repositories",
                          "Keep the Enterprise Linux package metadata readable, in a preview too"])
        upgrade = named(play["tasks"], "Upgrade Ubuntu packages without removals")["ansible.builtin.apt"]
        self.assertEqual((upgrade["upgrade"], upgrade.get("update_cache")), ("dist", None))
        # dnf refreshes its metadata in check mode too.
        self.assertIs(named(play["tasks"], "Upgrade Enterprise Linux packages")["ansible.builtin.dnf"]["update_cache"], True)

    @unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
    def test_an_enterprise_linux_preview_names_the_packages(self):
        # Seen on 25 December 2026: a preview said "changed" for 200 updates and named none of them.
        [play] = yaml.safe_load((ROOT / "playbooks" / "patching" / "patch.yml").read_text())
        names = [task["name"] for task in play["tasks"]]
        upgrade = named(play["tasks"], "Upgrade Enterprise Linux packages")
        show = named(play["tasks"], "Name the Enterprise Linux packages")
        self.assertEqual(names.index(show["name"]), names.index(upgrade["name"]) + 1)
        self.assertEqual((upgrade["register"], show["when"]), ("patch_dnf", "patch_dnf_packages | length > 0"))
        # On Ubuntu the dnf task is skipped, and an up-to-date machine gets no list.
        for nothing in (SKIPPED, {"changed": False, "results": [], "msg": "Nothing to do"}):
            self.assertEqual(rendered(play, {"patch_dnf": nothing}, show["vars"]["patch_dnf_packages"]), [])
        # What the dnf module of ansible-core returns, in check mode as well: the new version and the one it replaces.
        returned = {"changed": True, "results": ["Installed: sudo-1.9.5p2-14.el9_9.x86_64", "Installed: bash-5.1.8-9.el9.x86_64",
                                                 "Removed: sudo-1.9.5p2-13.el9.x86_64"]}
        for check_mode, verb in ((True, "would be installed"), (False, "installed")):
            variables = {"inventory_hostname": "lab-alma", "ansible_check_mode": check_mode, "patch_dnf": returned}
            variables["patch_dnf_packages"] = rendered(play, variables, show["vars"]["patch_dnf_packages"])
            self.assertEqual(rendered(play, variables, show["ansible.builtin.debug"]["msg"]),
                             f"lab-alma: 2 package(s) {verb}: bash-5.1.8-9.el9.x86_64 sudo-1.9.5p2-14.el9_9.x86_64")


    @unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
    def test_a_machine_without_repositories_does_not_look_up_to_date(self):
        # Seen on 25 December 2026: a RHEL machine whose registration had lapsed. dnf has "Nothing to do" there.
        [play] = yaml.safe_load((ROOT / "playbooks" / "patching" / "patch.yml").read_text())
        names = [task["name"] for task in play["tasks"]]
        listed = named(play["tasks"], "List the enabled Enterprise Linux repositories")
        self.assertEqual(listed["ansible.builtin.command"]["argv"], ["dnf", "--quiet", "repolist", "--enabled"])
        required = named(play["tasks"], "Require an enabled Enterprise Linux repository")
        self.assertEqual((names.index(listed["name"]) + 1, names.index(required["name"]) + 1),
                         (names.index(required["name"]), names.index("Install the EL reboot-check plugin")))
        condition = "{{ " + required["ansible.builtin.assert"]["that"] + " }}"
        for answer, enabled in ((command(0), False), (command(0, "repo id      repo name", "baseos       AlmaLinux 9 - BaseOS"), True)):
            self.assertIs(rendered(play, {listed["register"]: answer}, condition), enabled)
        self.assertIn("lab-rhel, so it gets no updates.", rendered(play, {"inventory_hostname": "lab-rhel"},
                                                                  required["ansible.builtin.assert"]["fail_msg"]))

    @unittest.skipUnless(Templar, "needs ansible-core, as CI installs it")
    def test_the_metadata_of_dnf_stays_readable_on_a_hardened_machine(self):
        # Seen on 25 December 2026 on a STIG-hardened machine: after Patch, which stored the metadata under
        # umask 077, the Health report could not read it without sudo.
        [play] = yaml.safe_load((ROOT / "playbooks" / "patching" / "patch.yml").read_text())
        names = [task["name"] for task in play["tasks"]]
        keep = named(play["tasks"], "Keep the Enterprise Linux package metadata readable")
        self.assertGreater(names.index(keep["name"]), names.index("Upgrade Enterprise Linux packages"))
        self.assertEqual((keep.pop("when"), keep["ansible.builtin.file"]["path"]),
                         ("ansible_facts['os_family'] == 'RedHat'", "/var/cache/dnf"))
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder, "dnf")
            (cache / "baseos-0123456789abcdef" / "repodata").mkdir(parents=True)
            (cache / "baseos-0123456789abcdef" / "repodata" / "1a2b-primary.xml.gz").touch()
            (cache / "baseos.solv").touch()
            for path in [cache, *cache.rglob("*")]:
                path.chmod(0o700 if path.is_dir() else 0o600)
            keep["ansible.builtin.file"]["path"] = str(cache)
            Path(folder, "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": [keep]}]))
            run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", "--check", "play.yml"], cwd=folder,
                                 env=dict(os.environ, HOME=folder), capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual({path.stat().st_mode & 0o777 for path in [cache, *cache.rglob("*")] if path.is_dir()}, {0o755})
            self.assertEqual({path.stat().st_mode & 0o777 for path in cache.rglob("*") if path.is_file()}, {0o644})


class StigApplyControllerTests(unittest.TestCase):
    """A STIG apply whose one target is the controller it comes from never reboots it."""

    def tasks(self):
        [play] = yaml.safe_load((ROOT / "playbooks" / "stig" / "apply.yml").read_text())
        return play, in_order(play)

    def test_the_reboot_is_skipped_for_the_controller_itself(self):
        _play, tasks = self.tasks()
        names = [task["name"] for task in tasks]
        [reboot] = [task for task in tasks if "ansible.builtin.reboot" in task]
        self.assertEqual(reboot["when"], "allow_reboot and not stig_is_controller")
        read = named(tasks, "Read the boot ID")
        self.assertEqual(read["ansible.builtin.slurp"]["src"], "/proc/sys/kernel/random/boot_id")
        # Recognized before the fixes, which install packages, and so before the reboot as well.
        order = [read["name"], "Recognize the controller this run comes from", "Apply the vendor remediation on Ubuntu",
                 reboot["name"], "Record the posture after remediation", "Explain what to verify next"]
        self.assertEqual([name for name in names if name in order], order)

    @unittest.skipUnless(Templar and Path("/proc/sys/kernel/random/boot_id").exists(),
                         "needs ansible-core, as CI installs it, and Linux")
    def test_the_controller_is_told_apart_by_its_boot_id_and_told_to_restart_itself(self):
        play, tasks = self.tasks()
        from ansible.plugins.loader import init_plugin_loader
        try:
            init_plugin_loader([])
        except RuntimeError:  # set up already by an earlier test
            pass
        here = Path("/proc/sys/kernel/random/boot_id").read_text()
        fact = named(tasks, "Recognize the controller")["ansible.builtin.set_fact"]["stig_is_controller"]
        report = named(tasks, "Explain what to verify next")
        cases = ((here, True, "without the reboot you approved: lab-rhel is the controller this run comes from, and "
                              "its reboot would stop the run. Restart it from its own terminal when no task is "
                              "running, with sudo systemctl reboot, then run the audit; many STIG rules only take "
                              "effect after a reboot"),
                 ("1111-aaaa\n", True, "and rebooted"),
                 (here, False, "without a reboot; many STIG rules only take effect after one"),
                 ("1111-aaaa\n", False, "without a reboot; many STIG rules only take effect after one"))
        for content, allowed, expected in cases:
            with self.subTest(controller=content == here, allowed=allowed):
                variables = {"inventory_hostname": "lab-rhel", "stig_boot_id": encoded(content), "allow_reboot": allowed,
                             "ansible_facts": {"os_family": "RedHat"}, "stig_password_dates": command(0), "stig_renew_password": "",
                             "stig_report": {}, **{name: trusted(value) for name, value in report["vars"].items()}}
                is_controller = rendered(play, variables, fact)
                self.assertIs(is_controller, content == here)
                variables.update(stig_is_controller=is_controller)
                reboots = rendered(play, variables, "{{ allow_reboot and not stig_is_controller }}")
                self.assertIs(reboots, allowed and content != here)
                lines = rendered(play, variables, report["ansible.builtin.debug"]["msg"])
                self.assertTrue(lines[0].startswith(f"lab-rhel: vendor remediation applied {expected}. "), lines)
                self.assertTrue(all("\n" not in line and "  " not in line for line in lines), lines)
                self.assertIn("What each fix did is in remediate.html", lines[-1])
                variables["ansible_facts"] = {"os_family": "Debian"}
                self.assertIn("What each fix did is in remediate.log", rendered(play, variables, report["ansible.builtin.debug"]["msg"])[-1])


class PackageLockTests(unittest.TestCase):
    """A fresh VM can hold the package lock for minutes while it installs the image's own updates.

    Only the apt tasks use lock_timeout. ansible-core's dnf module accepts it and never
    reads it, and dnf itself waits until the lock is free; the dnf tasks carry the same
    value only so that every package task reads alike.
    """

    def test_apt_tasks_wait_for_the_lock_as_long_as_onboarding(self):
        onboarding = set()
        for path in ("onboard/new-vm/cloud-init.yaml", "onboard/existing/onboard-linux.sh"):
            text = (ROOT / path).read_text()
            onboarding |= {int(seconds) for seconds in re.findall(r"DPkg::Lock::Timeout=(\d+)", text)}
        (timeout,) = onboarding
        modules, files = set(), set()
        # The lessons, and the examples, such as the bootstrap playbook that onboards a VM.
        for path in sorted(path for folder in ("playbooks", "examples", "onboard", "platforms")
                           for path in (ROOT / folder).rglob("*.yml")):
            for task in package_tasks(yaml.safe_load(path.read_text())):
                module = next(key for key in task if key in ("ansible.builtin.apt", "ansible.builtin.dnf"))
                modules.add(module)
                files.add(str(path.relative_to(ROOT)))
                with self.subTest(path=str(path.relative_to(ROOT)), task=task["name"]):
                    self.assertEqual(task[module].get("lock_timeout"), timeout)
        self.assertEqual(modules, {"ansible.builtin.apt", "ansible.builtin.dnf"})
        self.assertIn("onboard/existing/bootstrap-existing-vm.yml", files)


class PreflightPathTests(unittest.TestCase):
    """The preflight loads a vars file on the controller. A target reports its own facts, so they
    may choose between the reviewed files and never name one."""

    SYSTEMS = (("Ubuntu", "24.04", "24", "Debian"), ("AlmaLinux", "9.8", "9", "RedHat"),
               ("Rocky", "9.6", "9", "RedHat"), ("RedHat", "9.8", "9", "RedHat"), ("OracleLinux", "9.8", "9", "RedHat"))
    # What a taken-over target could report to load another host's variables, such as its sudo password.
    CRAFTED = "../../inventories/host_vars/lab-alma"

    def facts(self, distribution, version, major, family):
        return {"distribution": distribution, "distribution_version": version,
                "distribution_major_version": major, "os_family": family}

    def accepted(self, facts):
        task = named(tasks("playbooks/tasks/preflight.yml"), "Reject operating systems outside this lesson")
        return native("{{ " + task["ansible.builtin.assert"]["that"][0] + " }}", ansible_facts=facts)

    def loaded(self, facts):
        task = named(tasks("playbooks/tasks/preflight.yml"), "Load the reviewed names for this OS family")
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        environment.filters["dirname"] = os.path.dirname
        template = environment.from_string(task["ansible.builtin.include_vars"]["file"])
        # The first folder Ansible searches is the task file's own, whatever folder the playbook is in.
        return template.render(ansible_search_path=["/lab/playbooks/tasks", "/lab/playbooks/baseline"], ansible_facts=facts)

    def test_each_supported_system_loads_its_own_family_file(self):
        for system in self.SYSTEMS:
            with self.subTest(system=system[0]):
                self.assertIs(self.accepted(self.facts(*system)), True)
                self.assertEqual(self.loaded(self.facts(*system)), f"/lab/playbooks/vars/{system[3]}.yml")
                self.assertTrue((ROOT / "playbooks" / "vars" / f"{system[3]}.yml").is_file())

    def test_a_family_that_does_not_match_the_distribution_is_refused(self):
        for distribution, version, major, family in self.SYSTEMS:
            for other in sorted({"Debian", "RedHat", "debian", self.CRAFTED} - {family}):
                with self.subTest(distribution=distribution, family=other):
                    self.assertIs(self.accepted(self.facts(distribution, version, major, other)), False)

    def test_no_string_the_target_reports_becomes_part_of_the_path(self):
        task = named(tasks("playbooks/tasks/preflight.yml"), "Load the reviewed names for this OS family")
        self.assertNotIn("os_family", task["ansible.builtin.include_vars"]["file"])
        for distribution in ("Ubuntu", "AlmaLinux", self.CRAFTED, ""):
            with self.subTest(distribution=distribution):
                path = self.loaded(self.facts(distribution, self.CRAFTED, self.CRAFTED, self.CRAFTED))
                self.assertIn(path, {"/lab/playbooks/vars/Debian.yml", "/lab/playbooks/vars/RedHat.yml"})


# Runs in place of a target's interpreter: it runs each module with the test's Python, then
# reports the facts in the file it is given instead of the module's own.
REPORT_FACTS = """import json
import sys

text = sys.stdin.read()
try:
    result = json.loads(text)
except ValueError:
    result = None
if isinstance(result, dict) and "ansible_os_family" in result.get("ansible_facts", {}):
    with open(sys.argv[1]) as stream:
        result["ansible_facts"].update(json.load(stream))
    text = json.dumps(result)
sys.stdout.write(text)
"""


@unittest.skipUnless(shutil.which("ansible-playbook") and os.access("/usr/bin/python3", os.X_OK),
                     "needs ansible-playbook, as CI installs it, and /usr/bin/python3")
class ReportedFactsTests(unittest.TestCase):
    """ping.yml and its preflight, run by ansible-playbook against a stand-in target.

    The target reports the facts each test gives it, as one whose root or svc_ansible account
    was taken over could, and its package-binding check finds stand-in apt and dnf modules.
    Nothing contacts a host.
    """

    UBUNTU = {"ansible_distribution": "Ubuntu", "ansible_distribution_version": "24.04",
              "ansible_distribution_major_version": "24", "ansible_os_family": "Debian",
              "ansible_service_mgr": "systemd"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        (self.work / "stubs").mkdir()
        for module in ("apt", "dnf"):
            (self.work / "stubs" / f"{module}.py").write_text("")
        (self.work / "report.py").write_text(REPORT_FACTS)
        python, report, facts = (shlex.quote(str(path)) for path in
                                 (sys.executable, self.work / "report.py", self.work / "facts.json"))
        interpreter = self.work / "python"
        interpreter.write_text(f"#!/bin/bash\nset -o pipefail\nPYTHONPATH={shlex.quote(str(self.work / 'stubs'))}"
                               f' {python} "$@" | {python} -I {report} {facts}\n')
        interpreter.chmod(0o755)
        (self.work / "inventory.ini").write_text(
            f"[ubuntu]\nlab-ubuntu ansible_host=ubuntu.example.test ansible_connection=local"
            f" ansible_python_interpreter={interpreter}\n\n[lab:children]\nubuntu\n")
        # Another host's variables, which only the inventory may give to lab-alma.
        (self.work / "host_vars").mkdir()
        (self.work / "host_vars" / "lab-alma.yml").write_text("ansible_host: alma.example.test\n")
        (self.work / "collections").mkdir()

    def ping(self, playbook=None, limit="lab-ubuntu", **facts):
        (self.work / "facts.json").write_text(json.dumps(dict(self.UBUNTU, **facts)))
        environment = dict(os.environ, ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
                           ANSIBLE_COLLECTIONS_PATH=str(self.work / "collections"),
                           ANSIBLE_COLLECTIONS_SCAN_SYS_PATH="False")
        return subprocess.run(["ansible-playbook", "-i", str(self.work / "inventory.ini"),
                               str(playbook or ROOT / "playbooks" / "baseline" / "ping.yml"), "--limit", limit],
                              capture_output=True, text=True, timeout=180, cwd=self.work, env=environment)

    def test_a_target_that_reports_its_system_passes(self):
        result = self.ping()
        self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-2000:])
        self.assertIn("lab-ubuntu (ubuntu.example.test) runs Ubuntu 24.04.", result.stdout)

    def test_ping_keeps_reporting_when_one_of_the_selected_hosts_fails(self):
        inventory = self.work / "inventory.ini"
        inventory.write_text("[ubuntu]\nbroken ansible_connection=local ansible_python_interpreter=/bin/false\n"
                             + inventory.read_text() + "\n[other]\noutside ansible_connection=local\n")
        result = self.ping(limit="lab")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Ping selected 2 of 2 lab hosts. 1 outside lab.", result.stdout)
        self.assertIn("lab-ubuntu (ubuntu.example.test) runs Ubuntu 24.04.", result.stdout)
        self.assertRegex(result.stdout, r"broken +: .*failed=1")
        self.assertNotIn("[outside]", result.stdout)
        limited = self.ping()
        self.assertEqual(limited.returncode, 0, limited.stdout + limited.stderr)
        self.assertIn("Ping selected 1 of 2 lab hosts", limited.stdout)
        self.assertIn("Check the template Limit", limited.stdout)
        self.assertNotIn("[broken]", limited.stdout)

    def test_a_bad_inventory_tail_cannot_run_a_partial_play(self):
        inventory = self.work / "inventory.ini"
        inventory.write_text(inventory.read_text() + "\n[other:children]\nmissing_group\n")
        result = self.ping(limit="lab")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failed to parse inventory", result.stderr.lower())
        self.assertNotIn("PLAY [", result.stdout)

    def test_the_shared_checks_find_their_files_from_a_playbook_in_any_folder(self):
        # The thin file at the earlier path, and playbooks of a reader's own: directly in playbooks/, as
        # releases before v1.12.0 had theirs, in playbooks/site/, and one folder deeper.
        tree = self.work / "lab" / "playbooks"
        shutil.copytree(ROOT / "playbooks", tree)
        own = (ROOT / "playbooks" / "baseline" / "ping.yml").read_text()
        (tree / "my-flat.yml").write_text(own.replace("../tasks/preflight.yml", "tasks/preflight.yml"))
        (tree / "site" / "mine.yml").write_text(own)
        (tree / "site" / "deeper").mkdir()
        (tree / "site" / "deeper" / "mine.yml").write_text(own.replace("../tasks/preflight.yml", "../../tasks/preflight.yml"))
        for playbook in ("ping.yml", "baseline/ping.yml", "my-flat.yml", "site/mine.yml", "site/deeper/mine.yml"):
            with self.subTest(playbook=playbook):
                result = self.ping(playbook=tree / playbook)
                self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-2000:])
                self.assertIn("TASK [Load the reviewed names for this OS family]", result.stdout)
                self.assertIn("lab-ubuntu (ubuntu.example.test) runs Ubuntu 24.04.", result.stdout)

    def test_a_crafted_os_family_stops_before_any_file_is_loaded(self):
        crafted = os.path.relpath(self.work / "host_vars" / "lab-alma", ROOT / "playbooks" / "vars")
        result = self.ping(ansible_os_family=crafted)
        self.assertNotEqual(result.returncode, 0, result.stdout[-3000:])
        self.assertIn("TASK [Reject operating systems outside this lesson]", result.stdout)
        self.assertIn(f"Found Ubuntu 24.04 of the {crafted} family using systemd.", result.stdout)
        self.assertNotIn("TASK [Load the reviewed names for this OS family]", result.stdout)
        self.assertNotIn("alma.example.test", result.stdout)


class ControllerPathTests(unittest.TestCase):
    """No file on the controller is named by what a target reports: its facts, or the output of
    a task that ran on it.

    The values the controller acts on are those of tasks delegated to it, include_vars, the
    sources of copy and template, fetch destinations, vars_files and lookups, each with the
    play variables, set_fact values and task variables it names. The playbooks read facts
    only through ansible_facts. The preflight's include_vars, where a fact chooses between two
    reviewed files, is the one exception; PreflightPathTests renders it. A fact may also pick one
    of the folders in vars/stig_systems.yml, which cannot name another one; PerSystemPlaybookTests
    renders that.
    """

    TARGET = re.compile(r"\bansible_facts\b|\bhostvars\b")
    REVIEWED_FOLDER = "stig_systems[stig_os_key].folder"

    def values(self, play):
        """Yield each value the controller acts on, and each definition of a variable it names, by task."""
        lookups = re.compile(r"(?:lookup|query)\([^)]*\)")
        definitions = {name: [json.dumps(value)] for name, value in play.get("vars", {}).items()}
        found = [("vars_files", json.dumps(play.get("vars_files", [])))]
        found += [("play vars", call) for call in lookups.findall(json.dumps(play.get("vars")))]
        for task in walk(play.get("pre_tasks", []) + play.get("tasks", []) + play.get("handlers", [])):
            module = next((key for key in task if key.startswith("ansible.builtin.")), None)
            arguments = task.get(module) if isinstance(task.get(module), dict) else {}
            assigned = dict(task.get("vars", {}))
            if module == "ansible.builtin.set_fact":
                assigned.update(arguments)
            for name, value in assigned.items():
                definitions.setdefault(name, []).append(json.dumps(value))
            on_controller = task.get("delegate_to") == "localhost"
            if "register" in task:
                # The output of a task that ran on a target is the target's word.
                definitions.setdefault(task["register"], []).append(
                    json.dumps([task.get(module), task.get("args")]) if on_controller else "ansible_facts")
            if on_controller:
                found.append((task["name"], json.dumps([task.get(module), task.get("args"), task.get("loop")])))
            elif module == "ansible.builtin.include_vars":
                found.append((task["name"], json.dumps(task[module])))
            elif module in ("ansible.builtin.copy", "ansible.builtin.template") and not arguments.get("remote_src"):
                found.append((task["name"], json.dumps(arguments.get("src"))))
            elif module == "ansible.builtin.fetch":
                found.append((task["name"], json.dumps(arguments["dest"])))
            found += [(task["name"], call) for call in lookups.findall(json.dumps(task))]
        for name, text in found:
            seen, pending = set(), [text]
            while pending:
                current = pending.pop().replace(self.REVIEWED_FOLDER, "")
                yield name, current
                for word in set(re.findall(r"\b[a-z_]\w*", current)) - seen:
                    seen.add(word)
                    pending += definitions.get(word, [])

    def test_only_the_preflight_lets_a_fact_choose_a_file(self):
        named_by_target, checked = set(), set()
        # The per-system STIG playbooks only import the shared ones.
        for pattern in ("playbooks/*/*.yml", "onboard/existing/*.yml", "examples/semaphore/*.yml"):
            for path in sorted(path for path in ROOT.glob(pattern) if path.parent.name not in ("tasks", "vars")):
                for play in yaml.safe_load(path.read_text()):
                    # A play on the controller itself has no target.
                    if play["hosts"] == "localhost":
                        continue
                    for name, text in self.values(play):
                        checked.add(name)
                        if self.TARGET.search(text):
                            named_by_target.add(name)
        self.assertEqual(named_by_target, {"Load the reviewed names for this OS family"})
        # Among them the STIG evidence the controller fetches and reads, and the keys it measures.
        for name in ("Fetch the results and report to the controller for phase {{ stig_phase }}",
                     "Summarize the fetched XCCDF result on the controller",
                     "Look for the local content file on the controller", "Measure each listed key on the controller",
                     "vars_files", "play vars"):
            self.assertIn(name, checked)


class LabFolderTests(unittest.TestCase):
    def test_seeded_lab_folder_contains_every_script_the_playbooks_call(self):
        # Join continued lines so a wrapped install command still counts as one.
        installer = (ROOT / "controller" / "controller-common.sh").read_text().replace("\\\n", " ")
        for name in ("install-controller.sh", "install-controller-el9.sh"):
            with self.subTest(installer=name):
                source = (ROOT / "controller" / name).read_text()
                self.assertIn('source "$script_dir/controller-common.sh"', source)
                self.assertRegex(source, r"(?m)^controller_seed_lab$")
        called = set()
        for playbook in (ROOT / "playbooks").rglob("*.yml"):
            called |= set(re.findall(r"/scripts/([\w.-]+\.py)", playbook.read_text()))
        self.assertIn("summarize_xccdf.py", called)
        for script in called:
            with self.subTest(script=script):
                self.assertTrue((ROOT / "scripts" / script).is_file())
                copies = [line for line in installer.splitlines()
                          if f'"$repo_dir/scripts/{script}"' in line and '"$lab_dir/scripts/' in line]
                self.assertTrue(copies, f"controller-common.sh does not copy {script} into the lab folder")


if __name__ == "__main__":
    unittest.main()
