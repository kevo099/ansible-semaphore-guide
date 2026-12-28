"""What the summarizer says about each open rule, a scan that skipped most rules, passwords and exceptions.

The results are small stand-ins for the files that oscap 1.3.16 and usg wrote on December's machines. The
messages, platform conditions and value choices are quoted from those files.
"""

import ast
import csv
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "summarize_xccdf.py"
spec = importlib.util.spec_from_file_location("summarize_xccdf", SCRIPT)
xccdf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(xccdf)

VENDOR = "xccdf_org.ssgproject.content_"
FIX = '<fix system="urn:xccdf:fix:script:sh">true</fix>'
# A rule with a fix for other tools only is one that oscap cannot fix.
OTHER_FIX = '<fix system="urn:redhat:osbuild:blueprint">x</fix>'
NO_CHECK = "No candidate or applicable check found."
# From an Enterprise Linux 9 machine whose PAM files the Entra ID login package had changed.
REFUSED = ("System was not configured with authselect.\n\nauthselect integrity check failed. Remediation aborted!\n"
           "This remediation could not be applied because an authselect profile was not selected or the selected "
           "profile is not intact.\nIn cases where the default authselect profile does not cover a specific demand, "
           "a custom authselect profile is recommended.\n")
REFUSED_TO_SELECT = ("No existing configuration detected.\n[error] File [/etc/pam.d/system-auth] exists but it needs to be "
                     "overwritten!\nauthselect is not used but files from the 'pam' package have been altered, so the "
                     "authselect configuration won't be forced.\n")


def ran(code, printed=""):
    """What oscap records for a fix that ran and did not make its rule pass."""
    return [f"Fix execution completed and returned: {code}", printed, "Failed to verify applied fix: Checking engine returns: fail"]


def results(rules, held=("cpe:/o:almalinux:almalinux:9",), platforms=("cpe:/o:almalinux:almalinux:9",), values=(),
            benchmark=VENDOR + "benchmark_ALMALINUX-9", profile="profile_stig", chosen="", extra=""):
    """A results file: rules are (name, severity, outcome, fix, platform conditions, messages), values (name, text)."""
    prefix = VENDOR if benchmark.startswith(VENDOR) else "xccdf_mil.disa.stig_"

    def conditions(names):
        return "".join(f'<platform idref="{name}"/>' for name in names)

    rule_xml = "".join(
        # The vendors' content puts a condition on a rule's group as often as on the rule.
        f'<Group id="{prefix}group_{name}">{conditions(needs)}<Rule id="{prefix}rule_{name}" severity="{severity}">'
        f"<title>Title of {name}</title>{fix}</Rule></Group>" for name, severity, _outcome, fix, needs, _messages in rules)
    result_xml = "".join(
        f'<rule-result idref="{prefix}rule_{name}" severity="{severity}"><result>{outcome}</result>'
        + "".join(f'<message severity="info">{escape(message)}</message>' for message in messages if message) + "</rule-result>"
        for name, severity, outcome, _fix, _needs, messages in rules)
    return ET.fromstring(
        f'<Benchmark xmlns="http://checklists.nist.gov/xccdf/1.2" id="{benchmark}"><title>Guide</title>'
        f'{conditions(platforms)}<version>0.1.82</version><Profile id="{prefix}profile_stig"><version>V2R9</version>'
        f'<title>STIG</title>{chosen}</Profile>{extra}{rule_xml}'
        f'<TestResult id="r"><benchmark href="ds.xml" id="{benchmark}"/><profile idref="{prefix}{profile}"/>'
        + "".join(f'<set-value idref="{prefix}value_{name}">{text}</set-value>' for name, text in values)
        + f'{conditions(held)}{result_xml}</TestResult></Benchmark>')


def rule(name, outcome="fail", fix=FIX, needs=(), messages=(), severity="medium"):
    return (name, severity, outcome, fix, needs, messages)


class NextStepTests(unittest.TestCase):
    # One rule for each way a rule can stay open, with what the scan before the fixes and oscap said about it.
    AFTER = [rule("no_empty_passwords", severity="high"), rule("enable_authselect"), rule("aide_scan_notification"),
             rule("require_singleuser_auth"), rule("banner_text"), rule("grub2_password", fix=OTHER_FIX, severity="high"),
             rule("encrypt_partitions", "notchecked", "", messages=[NO_CHECK], severity="high"),
             rule("security_patches_up_to_date", "notchecked", "",
                  messages=["None of the check-content-ref elements was resolvable."]),
             rule("odd_rule", "error"), rule("package_aide_installed", "pass"), rule("usb_storage", "notselected")]
    BEFORE = [rule("no_empty_passwords"), rule("enable_authselect"), rule("aide_scan_notification", "notapplicable"),
              rule("require_singleuser_auth"), rule("banner_text"), rule("grub2_password"), rule("package_aide_installed")]
    FIXES = [rule("no_empty_passwords", "error", messages=ran(1, REFUSED)),
             # This fix ends with 0 and says it did nothing.
             rule("enable_authselect", "error", messages=ran(0, REFUSED_TO_SELECT)),
             rule("aide_scan_notification", "notapplicable"),
             rule("require_singleuser_auth", "error", messages=ran(1, "Reloading\nJob for rescue.service failed.\n")),
             rule("banner_text", "fixed", messages=["Fix execution completed and returned: 0"]),
             rule("grub2_password", "fail", messages=["No suitable fix found."]),
             rule("package_aide_installed", "fixed", messages=["Fix execution completed and returned: 0"])]

    def recorded(self, rules):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work, "results.xml")
            path.write_bytes(ET.tostring(results(rules)))
            return xccdf.recorded(path)

    def steps(self, after=None, before=None, fixes=None, **content):
        rows = xccdf.open_findings(results(after or self.AFTER, **content), None, self.recorded(before) if before else None,
                                   self.recorded(fixes) if fixes else None)
        return {xccdf.short_rule(row["rule_id"]): row["next"] for row in rows}

    def test_after_an_apply_each_open_rule_has_the_step_its_records_support(self):
        found = self.steps(before=self.BEFORE, fixes=self.FIXES)
        self.assertEqual({name: step for name, (step, _text) in found.items()}, {
            "no_empty_passwords": "authselect", "enable_authselect": "authselect", "aide_scan_notification": "again",
            # The second one passed right after its fix and fails again now.
            "require_singleuser_auth": "failed", "banner_text": "failed", "grub2_password": "by_hand",
            "encrypt_partitions": "assess", "security_patches_up_to_date": "feed", "odd_rule": "read"})
        # A refused fix gives the reason and the section that helps, and another failed fix its last line.
        self.assertIn("authselect does not manage this machine's PAM files", found["no_empty_passwords"][1])
        self.assertTrue(found["require_singleuser_auth"][1].endswith(
            "or record an exception. Its last line: Job for rescue.service failed."), found["require_singleuser_auth"][1])
        self.assertNotIn("Its last line", found["banner_text"][1])

    def test_the_section_a_refused_fix_points_to_exists_in_chapter_9(self):
        title = xccdf.NEXT_STEPS["authselect"].split("'")[-2]
        self.assertEqual(title, "Machines whose PAM files another product changed")
        self.assertIn(f"## {title}", (ROOT / "docs" / "09-security-benchmarks.md").read_text().splitlines())

    def test_a_rule_that_passed_at_its_fixs_turn_is_not_called_inapplicable(self):
        # The first passed before the fixes. The second failed, another rule's fix closed it, and it fails again now.
        passed, reopened = rule("sudo_timeout"), rule("banner_text")
        found = self.steps([passed, reopened], before=[rule("sudo_timeout", "pass"), reopened],
                           fixes=[rule("sudo_timeout", "pass"), rule("banner_text", "pass")])
        self.assertEqual([step for step, _text in found.values()], ["again", "again"])
        for _step, text in found.values():
            self.assertEqual(text, "its fix may not have run, because the rule did not apply or did not fail at that time; run "
                                   "STIG apply once more")

    def test_a_second_run_is_not_promised_for_sssd_which_needs_a_domain(self):
        # Ubuntu Pro 24.04: not applicable before the fixes installed SSSD, and open after every run since.
        found = self.steps([rule("service_sssd_enabled")], before=[rule("service_sssd_enabled", "notapplicable")])
        self.assertEqual(found["service_sssd_enabled"][0], "failed")

    def test_without_a_record_of_the_fixes_the_scan_before_them_decides(self):
        # usg leaves no record: it ran the fix of every rule that applied.
        found = self.steps(before=self.BEFORE)
        self.assertEqual({name: found[name][0] for name in ("no_empty_passwords", "aide_scan_notification", "grub2_password")},
                         {"no_empty_passwords": "failed", "aide_scan_notification": "again", "grub2_password": "by_hand"})

    def test_an_audit_says_which_rules_stig_apply_can_fix(self):
        found = self.steps()
        self.assertEqual({found[name][0] for name in ("no_empty_passwords", "aide_scan_notification")}, {"apply"})
        # Another rule's fix can close this one all the same, so it is no work before STIG apply.
        self.assertIn("if it stays open after STIG apply", found["grub2_password"][1])

    def test_disas_own_file_has_no_fixes_and_no_rule_is_called_unfixable_for_it(self):
        found = self.steps([rule("SV-1r1_rule"), rule("SV-2r1_rule", "notchecked", messages=[NO_CHECK])],
                           benchmark="xccdf_mil.disa.stig_benchmark_RHEL_9_STIG")
        self.assertEqual([step for step, _text in found.values()], ["vendor", "assess"])

    def test_the_log_gets_one_line_for_each_step_and_names_what_a_reader_has_to_do(self):
        report = xccdf.summarize(results(self.AFTER), None, None, self.recorded(self.BEFORE), self.recorded(self.FIXES))
        lines = report["next_steps"]
        self.assertEqual([line.split(" ", 1)[0] for line in lines], ["2", "1", "2", "1", "1", "1", "1"])
        self.assertTrue(lines[0].startswith("2 x the fix refused, because authselect does not manage"), lines[0])
        self.assertTrue(lines[0].endswith("in chapter 9: no_empty_passwords, enable_authselect"), lines[0])
        # Before the fixes, most rules are of one kind: a count is enough, and the names are in the findings file.
        many = xccdf.summarize(results([rule(f"r{number:02}") for number in range(60)]))["next_steps"]
        self.assertEqual(many, ["60 x the content has a fix, which STIG apply runs"])
        self.assertEqual(report["next_counts"], {"authselect": 2, "again": 1, "failed": 2, "by_hand": 1, "assess": 1, "feed": 1, "read": 1})
        self.assertEqual(report["failed_before"], 6)
        by_hand = xccdf.summarize(results([rule(f"r{number:02}", fix="") for number in range(60)]))["next_steps"]
        self.assertTrue(by_hand[0].endswith("r38, r39, and 20 more"), by_hand)

    def test_a_requirement_that_several_rules_check_is_named_once(self):
        rows = [{"stig_ids": [name], "rule_id": f"rule_{number}", "next": ("by_hand", "")}
                for number, name in enumerate(("UBTU-24-102000", "UBTU-24-102000", "UBTU-24-600030"))]
        line, = xccdf.next_steps(rows)
        self.assertTrue(line.startswith("3 x the content has no automatic fix"), line)
        self.assertTrue(line.endswith(": UBTU-24-102000 (2), UBTU-24-600030"), line)

    def test_it_runs_with_the_python_of_enterprise_linux_9(self):
        # The jobs start it with the controller's own /usr/bin/python3, which is 3.9 there.
        tree = ast.parse(SCRIPT.read_text(), feature_version=(3, 9))
        used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        self.assertFalse(used & {"total", "pairwise", "batched", "bit_count"}, "newer than Python 3.9")
        self.assertFalse([node for node in ast.walk(tree) if isinstance(node, ast.Match)])

    def test_an_open_high_rule_without_a_verdict_is_named_beside_the_failing_ones(self):
        report = xccdf.summarize(results(self.AFTER))
        self.assertEqual((report["failed_cat_i_ids"], report["undecided_cat_i_ids"]),
                         (["grub2_password", "no_empty_passwords"], ["encrypt_partitions"]))


class SkippedRulesTests(unittest.TestCase):
    """Rules that do not apply are normal; more than half of them, for a reason of the machine itself, is not."""

    def condition(self, rules, **content):
        return xccdf.summarize(results(rules, **content))["mostly_skipped_for"]

    def test_oracles_content_without_the_kernel_package_it_asks_for_is_no_result(self):
        skipped = [rule(f"k{number}", "notapplicable", needs=["#system_with_kernel"]) for number in range(7)]
        rules = skipped + [rule("banner", "pass"), rule("tmp"), rule("home"), rule("x", "notselected"), rule("y", "notselected")]
        self.assertEqual(self.condition(rules), "system_with_kernel")
        # Exactly half is not more than half, and the rules of another profile do not count.
        self.assertIsNone(self.condition(skipped[:3] + rules[7:]))

    def test_rules_that_wait_for_a_package_do_not_count(self):
        # Ubuntu 24.04 before its first fixes: STIG apply installs auditd, and the rules about it then apply.
        waiting = [rule(f"audit{number}", "notapplicable", needs=["#package_audit"]) for number in range(8)]
        self.assertIsNone(self.condition(waiting + [rule("a"), rule("b")]))
        # When every condition the content names holds, the results do not say why the rules were skipped.
        unnamed = [rule(f"r{number}", "notapplicable") for number in range(8)]
        self.assertEqual(self.condition(unnamed + [rule("a"), rule("b")]), "(not named in the results)")
        # A condition that did hold is not the reason.
        kernel = [rule(f"k{number}", "notapplicable", needs=["#system_with_kernel"]) for number in range(8)]
        self.assertEqual(self.condition(kernel + [rule("a"), rule("b")], held=["cpe:/o:almalinux:almalinux:9", "#package_audit"]),
                         "system_with_kernel")

    def test_a_benchmark_for_another_system_is_no_result(self):
        # DISA's RHEL 9 file on AlmaLinux: the condition is on the whole benchmark.
        rules = [rule(f"SV-{number}r1_rule", "notapplicable") for number in range(5)]
        self.assertEqual(self.condition(rules, benchmark="xccdf_mil.disa.stig_benchmark_RHEL_9_STIG",
                                        platforms=["cpe:/o:redhat:enterprise_linux:9"], held=[]),
                         "cpe:/o:redhat:enterprise_linux:9")
        # Rocky Linux's content is for two systems, and one of them is enough.
        self.assertIsNone(self.condition([rule("a"), rule("b", "notapplicable", needs=["#package_gdm"])],
                                         platforms=["cpe:/o:rocky:rocky:9", "cpe:/o:redhat:enterprise_linux:9"],
                                         held=["cpe:/o:rocky:rocky:9"]))


class FixesWouldTests(unittest.TestCase):
    """What the fixes would do that a reader has to prepare for."""

    def would(self, *rules):
        return xccdf.summarize(results([rule("banner"), *rules]))["fixes_would"]

    def test_only_a_failing_rule_with_a_fix_does_something(self):
        self.assertEqual(self.would(), [])
        for name, rules in xccdf.WOULD.items():
            for rule_id in rules:
                self.assertEqual(self.would(rule(rule_id)), [name])
                for outcome in ("pass", "notselected", "notapplicable", "notchecked"):
                    self.assertEqual(self.would(rule(rule_id, outcome)), [], (rule_id, outcome))
        # RHEL 9's content checks FIPS mode and has no fix for it; Oracle Linux's switches it on.
        self.assertEqual(self.would(rule("enable_fips_mode", fix="")), [])

    def test_the_packages_they_remove_are_named(self):
        # Oracle's cloud image has all of these but the last. nfs-utils mounts NFS shares.
        report = xccdf.summarize(results([rule("package_nfs-utils_removed"), rule("package_gssproxy_removed"), rule("package_tuned_removed"),
                                          rule("package_vsftpd_removed", "pass"), rule("package_aide_installed"),
                                          rule("package_telnet_removed", fix="")]))
        self.assertEqual(report["fixes_remove"], ["gssproxy", "nfs-utils", "tuned"])

    def test_what_the_scans_of_two_cloud_images_said(self):
        # AlmaLinux's brings neither firewalld nor fapolicyd.
        self.assertEqual(self.would(rule("package_firewalld_installed"), rule("service_firewalld_enabled", "notapplicable"),
                                    rule("package_fapolicyd_installed"), rule("service_fapolicyd_enabled")),
                         ["fapolicyd", "firewalld"])
        # Oracle's runs firewalld already.
        self.assertEqual(self.would(rule("service_firewalld_enabled", "pass"), rule("sudo_remove_nopasswd")), ["sudo"])


class PasswordAgeTests(unittest.TestCase):
    def age(self, rules=(rule("accounts_password_set_max_life_existing"),), values=(("var_accounts_maximum_age_login_defs", "60"),)):
        return xccdf.summarize(results([rule("banner"), *rules], values=values))["password_max_age"]

    def test_the_limit_comes_from_the_scan(self):
        self.assertEqual(self.age(), {"set_by_fixes": True, "days": 60})
        # Rocky Linux's content 0.1.83 allows 180 days, and an exceptions file can set another number.
        self.assertEqual(self.age(values=[("var_accounts_minimum_age_login_defs", "1"),
                                          ("var_accounts_maximum_age_login_defs", "180")])["days"], 180)
        self.assertEqual(self.age(values=()), {"set_by_fixes": True, "days": None})

    def test_a_profile_without_the_rule_leaves_passwords_alone(self):
        left_out = rule("accounts_password_set_max_life_existing", "notselected")
        self.assertIs(self.age(rules=[left_out])["set_by_fixes"], False)
        # Content that has no rule of this name could have it under another one, so the careful answer is yes.
        self.assertIs(self.age(rules=[])["set_by_fixes"], True)


class ExceptionsEffectTests(unittest.TestCase):
    """What an exceptions file did, compared with the profile it extends."""

    VALUES = "".join(f'<Value id="{VENDOR}value_{name}"><title>{name}</title><value>{default}</value>'
                     f'<value selector="stig">{stig}</value></Value>'
                     for name, default, stig in (("var_faillock_deny", "5", "3"), ("var_minlen", "8", "15"), ("var_tmout", "300", "600")))
    CHOSEN = (f'<select idref="{VENDOR}rule_usb-storage" selected="true"/><select idref="{VENDOR}rule_tmp" selected="true"/>'
              f'<select idref="{VENDOR}rule_sshd_disabled" selected="false"/>'
              f'<refine-value idref="{VENDOR}value_var_faillock_deny" selector="stig"/>'
              f'<refine-value idref="{VENDOR}value_var_minlen" selector="stig"/>'
              f'<set-value idref="{VENDOR}value_var_tmout">900</set-value>')

    def effect(self, body, **values):
        used = dict({"var_faillock_deny": "3", "var_minlen": "15", "var_tmout": "900"}, **values)
        file = xccdf.describe_tailoring(ET.fromstring(
            f'<Tailoring xmlns="http://checklists.nist.gov/xccdf/1.2" id="t"><benchmark href="x"/>'
            f'<Profile id="{VENDOR}profile_stig_site" extends="{VENDOR}profile_stig">{body}</Profile></Tailoring>'))
        scan = results([rule("usb-storage"), rule("tmp", "notselected"), rule("sshd_disabled")], values=used.items(),
                       profile="profile_stig_site", chosen=self.CHOSEN, extra=self.VALUES)
        report = xccdf.summarize(scan, None, dict(file, sha256="0" * 64))["tailoring"]
        return {name: report[name] for name in ("left_out_unknown", "values_changed", "rules_added")}

    def test_a_misspelled_rule_is_named_and_a_right_one_is_not(self):
        # The vendor writes usb-storage.
        body = "".join(f'<select idref="{VENDOR}{item}" selected="false"/>' for item in ("rule_usb_storage", "rule_tmp", "group_tmp"))
        self.assertEqual(self.effect(body), {"left_out_unknown": [f"{VENDOR}rule_usb_storage"], "values_changed": [],
                                             "rules_added": []})

    def test_only_what_differs_from_the_profile_is_named(self):
        # usg writes every rule and value of the profile, changed or not.
        body = "".join(f'<select idref="{VENDOR}rule_{name}" selected="true"/>' for name in ("usb-storage", "tmp", "sshd_disabled"))
        body += "".join(f'<set-value idref="{VENDOR}value_{name}">{text}</set-value>'
                        for name, text in (("var_faillock_deny", "100"), ("var_minlen", "15"), ("var_tmout", "900")))
        self.assertEqual(self.effect(body, var_faillock_deny="100"),
                         {"left_out_unknown": [], "values_changed": ["var_faillock_deny is 100 instead of 3"],
                          "rules_added": ["sshd_disabled"]})
        # The list of allowed local accounts is hundreds of characters long, too much for one line of the log.
        accounts = f"^({'|'.join(f'account{number}' for number in range(40))})$"
        listed = f'<set-value idref="{VENDOR}value_var_minlen">{accounts}</set-value>'
        self.assertEqual(self.effect(listed, var_minlen=accounts)["values_changed"], ["var_minlen differs from the profile"])


class CommandTests(unittest.TestCase):
    def test_the_command_reads_both_earlier_files_and_passes_over_a_missing_record(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for name, rules in (("before", NextStepTests.BEFORE), ("remediate", NextStepTests.FIXES), ("after", NextStepTests.AFTER)):
                (folder / f"{name}.xml").write_bytes(ET.tostring(results(rules)))

            def run(fixes):
                done = subprocess.run(["/usr/bin/python3", "-I", str(SCRIPT), str(folder / "after.xml"), "--findings",
                                       str(folder / "after-findings.csv"), "--before", str(folder / "before.xml"),
                                       "--fixes", str(folder / fixes)], capture_output=True, text=True, check=False)
                # 2 says that one rule ended with an error, not that the command failed.
                self.assertEqual((done.returncode, done.stderr), (2, ""))
                with open(folder / "after-findings.csv", newline="", encoding="utf-8") as handle:
                    return json.loads(done.stdout)["next_steps"], list(csv.DictReader(handle))

            lines, rows = run("remediate.xml")
            self.assertEqual(len(lines), 7)
            self.assertEqual((rows[1]["vendor_category"], rows[1]["rule_id"]), ("CAT I", f"{VENDOR}rule_no_empty_passwords"))
            self.assertTrue(rows[1]["next_step"].startswith("the fix refused, because authselect"), rows[1])
            # On Ubuntu there is no such file.
            lines, _rows = run("nothing.xml")
            self.assertFalse([line for line in lines if "authselect does not manage" in line])

    def test_a_second_pass_of_the_fixes_has_the_last_word_only_where_it_did_something(self):
        with tempfile.TemporaryDirectory() as work:
            for name, rules in (("first", [rule("closed", "fixed"), rule("late", "notapplicable"), rule("stubborn", "error", messages=ran(1, "no")),
                                           rule("fine", "pass")]),
                                ("second", [rule("closed", "pass"), rule("late", "fixed"), rule("stubborn", "error", messages=ran(1, "still no")),
                                            rule("fine", "pass")])):
                Path(work, f"{name}.xml").write_bytes(ET.tostring(results(rules)))
            found = xccdf.recorded_passes([Path(work, "first.xml"), Path(work, "second.xml")])
        self.assertEqual({rule_id.split("_rule_")[-1]: record for rule_id, record in found.items()},
                         {"closed": ("fixed", []), "late": ("fixed", []), "stubborn": ("error", ["still no"]), "fine": ("pass", [])})

    def test_an_audit_keeps_what_the_last_apply_said_and_names_what_changed_since(self):
        with tempfile.TemporaryDirectory() as work:
            def scan(stamp, name, rules, *options, **content):
                folder = Path(work, stamp, "app01")
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"{name}.xml").write_bytes(ET.tostring(results(rules, **content)))
                done = subprocess.run(["/usr/bin/python3", "-I", str(SCRIPT), str(folder / f"{name}.xml"), "--findings",
                                       str(folder / f"{name}-findings.csv"), *options], capture_output=True, text=True, check=False)
                self.assertIn(done.returncode, (0, 2), done.stderr)
                return json.loads(done.stdout)

            self.assertNotIn("since", scan("20261226T100000Z", "audit", [rule("a"), rule("b"), rule("c")]))
            for name, rules in (("before", [rule("a"), rule("b"), rule("c")]),
                                ("fixes", [rule("a", "error", messages=ran(1, REFUSED)), rule("b", "fixed"), rule("c", "fixed")])):
                Path(work, f"{name}.xml").write_bytes(ET.tostring(results(rules)))
            applied = scan("20261227T100000Z", "after", [rule("a"), rule("b", "pass"), rule("c", "pass")], "--before", f"{work}/before.xml",
                           "--fixes", f"{work}/fixes.xml", "--fixes", f"{work}/none.xml")
            self.assertEqual((applied["next_counts"], "since" in applied), ({"authselect": 1}, False))
            # A scan with DISA's file in between has other rules and is passed over.
            scan("20261228T100000Z", "audit", [rule("SV-1r1_rule")], benchmark="xccdf_mil.disa.stig_benchmark_RHEL_9_STIG")
            for stamp in ("20261229T100000Z", "20261230T100000Z"):
                later = scan(stamp, "audit", [rule("a"), rule("b", "pass"), rule("c")])
                # The fix of a cannot help, as the apply found out; c has opened again.
                self.assertEqual(later["next_counts"], {"authselect": 1, "apply": 1})
                self.assertTrue(later["next_steps"][0].startswith("1 x the fix refused, because authselect"), later["next_steps"])
            self.assertEqual(later["since"], {"opened": [], "closed": [], "scan": "20261229T100000Z"})
            first = json.loads(subprocess.run(["/usr/bin/python3", "-I", str(SCRIPT), f"{work}/20261229T100000Z/app01/audit.xml"],
                                              capture_output=True, text=True, check=True).stdout)
            self.assertEqual(first["since"], {"opened": ["c"], "closed": [], "scan": "20261227T100000Z"})

    def test_only_what_an_apply_found_out_is_kept(self):
        def after(said):
            row, = rows = xccdf.open_findings(results([rule("a")]))
            earlier = {row["rule_id"]: {"rule_id": row["rule_id"], "stig_id": "", "next_step": said}}
            self.assertEqual(xccdf.compare(rows, earlier, set(earlier)), {"opened": [], "closed": []})
            return row["next"][0]

        for step in ("authselect", "again", "failed"):
            self.assertEqual(after(xccdf.NEXT_STEPS[step] + ". Its fix printed: no"), step)
        # A rule that nobody could check the last time fails now, and the content has a fix for it by now.
        for step in ("feed", "assess", "read", "by_hand", "vendor", "apply"):
            self.assertEqual(after(xccdf.NEXT_STEPS[step]), "apply")

    def test_a_rule_that_is_not_scanned_any_more_is_not_called_closed(self):
        """An exceptions file leaves out a rule or its whole group, and the scan then says notselected."""
        with tempfile.TemporaryDirectory() as work:
            def scan(stamp, rules, code=(0, 2)):
                folder = Path(work, stamp, "app01")
                folder.mkdir(parents=True)
                (folder / "audit.xml").write_bytes(ET.tostring(results(rules)))
                done = subprocess.run(["/usr/bin/python3", "-I", str(SCRIPT), str(folder / "audit.xml"), "--findings",
                                       str(folder / "audit-findings.csv")], capture_output=True, text=True, check=False)
                self.assertIn(done.returncode, code, done.stderr)
                return json.loads(done.stdout), (folder / "audit-findings.csv").exists()

            scan("20261226T100000Z", [rule("a"), rule("b"), rule("c")])
            self.assertEqual(scan("20261227T100000Z", [rule("a"), rule("b", "notselected"), rule("c", "pass")])[0]["since"],
                             {"opened": [], "closed": ["c"], "scan": "20261226T100000Z"})

    def test_earlier_findings_files_are_told_apart_and_one_that_was_cut_off_is_read(self):
        with tempfile.TemporaryDirectory() as work:
            def kept(stamp, text):
                Path(work, stamp, "app01").mkdir(parents=True)
                Path(work, stamp, "app01/audit-findings.csv").write_text(text)
            now = Path(work, "20270101T100000Z/app01/audit.xml")
            # Before v1.17.0 both kinds of scan had the same header.
            kept("20261116T100000Z", f"category,severity,result,stig_id,rule_id,title\nCAT I,high,fail,RHEL-09-1,{VENDOR}rule_a,A\n")
            kept("20261117T100000Z", "category,severity,result,stig_id,rule_id,title\nCAT I,high,fail,RHEL-09-1,xccdf_mil.disa.stig_rule_SV-1r1_rule,A\n")
            self.assertEqual(xccdf.last_findings(now, False)[0], "20261116T100000Z")
            self.assertEqual(xccdf.last_findings(now, True)[0], "20261117T100000Z")
            # A full disk can end the file in the middle of a line.
            kept("20261118T100000Z", "vendor_category,severity,result,stig_id,rule_id,title,next_step\n"
                                     f"CAT I,high,fail,RHEL-09-1,{VENDOR}rule_a,A,x\nCAT II,med")
            stamp, earlier = xccdf.last_findings(now, False)
            self.assertEqual(stamp, "20261118T100000Z")
            self.assertEqual(xccdf.compare(xccdf.open_findings(results([rule("a")])), earlier, set())["opened"], [])

    def test_disas_findings_file_says_that_the_categories_are_disas(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work, "audit.xml")
            path.write_bytes(ET.tostring(results([rule("SV-1r1_rule")], benchmark="xccdf_mil.disa.stig_benchmark_RHEL_9_STIG")))
            subprocess.run(["/usr/bin/python3", "-I", str(SCRIPT), str(path), "--findings", str(Path(work, "f.csv"))],
                           capture_output=True, check=True)
            self.assertTrue(Path(work, "f.csv").read_text().startswith("category,severity,"))


if __name__ == "__main__":
    unittest.main()
