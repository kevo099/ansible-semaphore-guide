#!/usr/bin/env python3
"""Summarize one XCCDF TestResult without inventing a compliance percentage.

summarize_xccdf.py RESULTS.xml [--result-id ID] [--findings FILE.csv] [--summary FILE.json]
                   [--tailoring TAILORING.xml] [--before BEFORE.xml] [--fixes REMEDIATE.xml]...
  prints the outcome counts, the content and STIG release the scan measured, the
  failing rules by the severity that content gives them, and what each open rule
  needs next. --findings also writes every rule that still needs a reader (fail,
  error, unknown, notchecked) to a CSV file with its category, STIG ID, rule ID
  and next step, and --summary what is printed to a JSON file. --tailoring names
  the exceptions file the scan used, so that the profile it extends and what it
  changes can be described. For a scan after fixes, --before names the scan before
  them and --fixes what oscap recorded in between, once for each pass. Without
  --before the findings of the newest earlier scan of the same machine, in the
  report folder beside this one, say what opened and closed since.
summarize_xccdf.py --tailoring TAILORING.xml
  describes an XCCDF tailoring file alone: its profile, the profile it extends
  and the rules it leaves out.
"""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET


NAMESPACES = {"http://checklists.nist.gov/xccdf/1.1", "http://checklists.nist.gov/xccdf/1.2"}
OUTCOMES = (
    "pass", "fail", "notapplicable", "notchecked", "notselected",
    "error", "unknown", "informational", "fixed",
)
# The categories of the XCCDF severities; any other severity has none. They are DISA's own
# only in DISA's own content: a vendor rates some rules differently.
CATEGORIES = {"high": "CAT I", "medium": "CAT II", "low": "CAT III"}
UNRATED = "unrated"
# The outcomes a reader still has to fix or assess by hand.
OPEN_OUTCOMES = ("fail", "error", "unknown", "notchecked")
# A STIG ID as DISA writes it, such as RHEL-09-211010 or UBTU-24-100010.
STIG_ID = re.compile(r"[A-Z][A-Z0-9]{1,7}-\d{2}-\d{6}")
# DISA numbers a benchmark 002.010 for Version 2, Release 10.
DISA_BENCHMARK = re.compile(r"0*(\d+)\.0*(\d+)")
# The only kind of fix that oscap --remediate and usg run.
SHELL_FIX = "urn:xccdf:fix:script:sh"
# What oscap adds around a fix's own output, and what it says when a check's file was not fetched.
OSCAP_LINES = ("Fix execution completed and returned:", "Failed to verify applied fix:")
NOT_FETCHED = "None of the check-content-ref elements was resolvable."
# What the vendors' fixes print when they leave PAM files alone that authselect does not manage.
AUTHSELECT_REFUSED = re.compile(r"authselect (?:integrity check failed|configuration won't be forced)")
# The fix that gives every password already set a maximum age, and the value it takes.
PASSWORD_AGE_RULE = "accounts_password_set_max_life_existing"
PASSWORD_AGE_VALUE = "var_accounts_maximum_age_login_defs"
# What the vendors' fixes do that a reader has to prepare for, and the rules whose fixes do it: start firewalld,
# which then lets in SSH only, and fapolicyd, which stops programs that no package installed; switch off sudo
# rules without a password; write a line into /etc/fstab for a disk that is mounted without one; take Ed25519
# keys and logins of root from SSH; stop the machine when the audit log has no room; set up authselect; switch
# on FIPS mode.
WOULD = {"firewalld": {"package_firewalld_installed", "service_firewalld_enabled", "firewalld_sshd_port_enabled"},
         "fapolicyd": {"package_fapolicyd_installed", "service_fapolicyd_enabled"},
         "sudo": {"sudo_remove_nopasswd", "sudo_remove_no_authenticate", "sudo_require_authentication"},
         "fstab": {"mount_option_nodev_nonroot_local_partitions"},
         "crypto": {"configure_crypto_policy"},
         "root": {"sshd_disable_root_login"},
         "audit": {"auditd_data_retention_admin_space_left_action"},
         "authselect": {"enable_authselect"},
         "fips": {"enable_fips_mode"}}
# Ubuntu's fixes install SSSD and enable it, and it starts only with a domain of the reader's own.
NEVER_AGAIN = {"service_sssd_enabled"}
# What an open rule needs next, worked out from the scan files alone: what the content has for
# the rule, what the scan before the fixes said and what oscap recorded while it ran them.
NEXT_STEPS = {
    "authselect": "the fix refused, because authselect does not manage this machine's PAM files; see "
                  "'Machines whose PAM files another product changed' in chapter 9",
    # Mostly a rule about something that a later fix installed; now and then one that passed at first.
    "again": "its fix may not have run, because the rule did not apply or did not fail at that time; run STIG apply "
             "once more",
    "failed": "the fix ran and the rule still fails; read what it said in remediate.html or remediate-again.html, "
              "on Ubuntu in remediate.log, then change it by hand or record an exception",
    "apply": "the content has a fix, which STIG apply runs",
    # Another rule's fix can close it all the same, as the crypto policy does for sshd's ciphers.
    "by_hand": "the content has no automatic fix; if it stays open after STIG apply, change it by hand as the HTML "
               "report describes, or record an exception",
    "vendor": "DISA's file has no fixes; look the STIG ID up in the findings of the vendor's audit",
    "feed": "not checked, because its check is in a vendor feed that was not fetched; set "
            "stig_fetch_remote_resources or assess it by hand",
    "assess": "not checked, because the content has no check that the scanner could run; assess it by hand as the "
              "HTML report describes",
    "read": "the scanner could not decide; read it in the HTML report",
}
# The next steps whose rules the task log only counts: before the fixes they are most of the profile.
COUNTED_ONLY = ("apply", "vendor")


def local(node):
    return node.tag.rsplit("}", 1)[-1]


def child_text(node, name):
    """The text of the first child with this local name, on one line."""
    for child in node:
        if local(child) == name:
            return " ".join("".join(child.itertext()).split())
    return ""


def select_result(root, result_id=None):
    results = [node for node in root.iter() if node.tag in {f"{{{ns}}}TestResult" for ns in NAMESPACES}]
    if result_id is not None:
        results = [node for node in results if node.get("id") == result_id]
    if len(results) != 1:
        raise ValueError("Expected one TestResult; select an exact --result-id if the XML contains several")
    return results[0], results[0].tag.split("}", 1)[0] + "}"


def rule_index(root, ns):
    """Title, severity and STIG IDs of each rule the results file carries, and whether it has a fix.

    The vendors' content names a STIG ID in a rule's references; DISA's own
    benchmarks name it in the rule's version. Content without either, such as
    Rocky Linux's, yields no STIG ID, and the rule ID then identifies the rule.
    """
    index = {}
    for rule in root.iter(ns + "Rule"):
        stig_ids = set()
        for child in rule:
            if local(child) in ("version", "reference"):
                value = (child.text or "").strip()
                if STIG_ID.fullmatch(value):
                    stig_ids.add(value)
        index[rule.get("id")] = {"title": child_text(rule, "title"), "severity": rule.get("severity"),
                                 "stig_ids": sorted(stig_ids),
                                 "has_fix": any(fix.get("system") == SHELL_FIX for fix in rule.findall(ns + "fix"))}
    return index


def short_rule(rule_id):
    """The part of a rule ID after the benchmark's prefix."""
    return rule_id.split("_rule_", 1)[-1]


def once(names):
    """Names in their order, each once: several rules can check one requirement of the STIG."""
    return list(dict.fromkeys(names))


def rule_name(row):
    """An open rule's STIG ID, or its rule name where the content has none. Several IDs are joined with a slash."""
    return "/".join(row["stig_ids"]) or short_rule(row["rule_id"])


def describe_content(root, result, ns, tailoring=None):
    """Which benchmark, profile and STIG release the scan measured, as the content states them."""
    benchmark = root if local(root) == "Benchmark" else next(iter(root.iter(ns + "Benchmark")), None)
    source = result.find(ns + "benchmark")
    profile_ref = result.find(ns + "profile")
    profile_id = profile_ref.get("idref") if profile_ref is not None else None
    # A tailored scan reports the tailoring's profile; the release is that of the profile it extends.
    base_id = tailoring["extends"] if tailoring and tailoring["profile_id"] == profile_id else profile_id
    benchmark_id = benchmark.get("id") if benchmark is not None else (source.get("id") if source is not None else None)
    content = {
        "benchmark_id": benchmark_id,
        "benchmark_title": child_text(benchmark, "title") if benchmark is not None else "",
        "benchmark_version": child_text(benchmark, "version") if benchmark is not None else "",
        "release_info": "",
        "file": source.get("href") if source is not None else None,
        "profile_id": base_id,
        "profile_title": "",
        "profile_version": "",
        "scanner": result.get("test-system"),
        "stig_release": None,
        "from_disa": (benchmark_id or "").startswith("xccdf_mil.disa.stig_benchmark"),
    }
    if benchmark is not None:
        for child in benchmark:
            if local(child) == "plain-text" and child.get("id") == "release-info":
                content["release_info"] = " ".join((child.text or "").split())
        for profile in benchmark.iter(ns + "Profile"):
            if profile.get("id") == base_id:
                content["profile_title"] = child_text(profile, "title")
                content["profile_version"] = child_text(profile, "version")
    disa = DISA_BENCHMARK.fullmatch(content["benchmark_version"])
    if re.fullmatch(r"V\d+R\d+", content["profile_version"]):
        content["stig_release"] = content["profile_version"]
    elif disa and content["from_disa"]:
        content["stig_release"] = f"V{disa.group(1)}R{disa.group(2)}"
    release = f"STIG release {content['stig_release']}" if content["stig_release"] else "STIG release not stated by the content"
    if content["release_info"]:
        release += f" ({content['release_info']})"
    profile = f"profile '{content['profile_title'] or base_id}'"
    origin = f"in '{content['benchmark_title']}' {content['benchmark_version']}".rstrip() if content["benchmark_title"] else ""
    scanner = f"scanner {content['scanner']}" if content["scanner"] else ""
    content["line"] = f"{release}: " + ", ".join(part for part in (
        " ".join(part for part in (profile, origin) if part),
        f"file {content['file']}" if content["file"] else "", scanner) if part)
    return content


def recorded(path):
    """Each rule's outcome in another results file of the same run, and the lines its fix printed there."""
    result, ns = select_result(ET.parse(path).getroot())
    found = {}
    for rule in result.findall(ns + "rule-result"):
        lines = [line.strip() for message in rule.findall(ns + "message") for line in (message.text or "").splitlines()]
        found[rule.get("idref")] = ((rule.findtext(ns + "result") or "").strip(),
                                    [line for line in lines if line and not line.startswith(OSCAP_LINES)])
    return found


def recorded_passes(paths):
    """What several passes of the fixes recorded: a rule keeps its first record unless a later pass had to do with it."""
    found = {}
    for path in paths:
        for rule_id, record in recorded(path).items():
            if rule_id not in found or record[0] in ("fixed", "error", "fail"):
                found[rule_id] = record
    return found


def last_findings(xml, from_disa):
    """The findings of the newest earlier scan of this machine, from the report folder beside this one's."""
    host, run = xml.resolve().parent.name, xml.resolve().parent.parent
    for earlier in sorted((folder for folder in run.parent.glob("2*Z") if folder.name < run.name), reverse=True):
        for path in (earlier / host / "after-findings.csv", earlier / host / "audit-findings.csv"):
            if path.is_file():
                with open(path, newline="", encoding="utf-8") as handle:
                    # A full disk or a stopped job can leave the last line cut off.
                    rows = list(csv.DictReader(handle, restval=""))
                # A scan with DISA's file has other rule IDs than one with the vendor's content. The headers
                # do not tell them apart: before v1.17.0 they were the same.
                if rows and rows[0].get("rule_id", "").startswith("xccdf_mil.disa.") == from_disa:
                    return earlier.name, {row["rule_id"]: row for row in rows}
    return None, {}


def compare(rows, earlier, assessed):
    """What opened and closed since that scan. A rule that its STIG apply left open keeps what that run said about it."""
    for row in rows:
        said = earlier.get(row["rule_id"], {}).get("next_step", "")
        step = next((step for step, text in NEXT_STEPS.items() if said.startswith(text)), None)
        # Only an apply finds these out. What an audit said about a rule can have changed since.
        if row["next"][0] == "apply" and step in ("authselect", "again", "failed"):
            row["next"] = (step, said)
    # A rule that an exceptions file leaves out, alone or with its group, is not scanned any more. That closes nothing.
    closed = assessed - {row["rule_id"] for row in rows}
    return {"opened": once(rule_name(row) for row in rows if row["rule_id"] not in earlier),
            "closed": once(row["stig_id"].replace(" ", "/") or short_rule(rule) for rule, row in earlier.items() if rule in closed)}


def next_step(row, has_fix, from_disa, messages, before, fixes):
    """Which of NEXT_STEPS an open rule needs, and its text with the last line the fix printed."""
    during, printed = (fixes or {}).get(row["rule_id"], ("", []))
    if row["result"] in ("error", "unknown"):
        step = "read"
    elif row["result"] == "notchecked":
        step = "feed" if NOT_FETCHED in messages else "assess"
    elif from_disa:
        step = "vendor"
    elif during == "error" and any(AUTHSELECT_REFUSED.search(line) for line in printed):
        step = "authselect"
    # oscap records fail during the fixes for a rule it found no suitable fix for.
    elif not has_fix or during == "fail":
        step = "by_hand"
    elif not before:
        step = "apply"
    # usg leaves no such record; it runs the fix of every rule that applies.
    elif (during in ("error", "fixed") or (not fixes and before.get(row["rule_id"], ("",))[0] == "fail")
          or short_rule(row["rule_id"]) in NEVER_AGAIN):
        step = "failed"
    else:
        step = "again"
    said = f". Its last line: {printed[-1][:200]}" if step == "failed" and during == "error" and printed else ""
    return step, NEXT_STEPS[step] + said


def next_steps(rows):
    """One line for each kind of next step, with the rules that need it, for the task log."""
    lines = []
    for step, text in NEXT_STEPS.items():
        found = Counter(rule_name(row) for row in rows if row["next"][0] == step)
        if found:
            # Several rules can check one requirement of the STIG.
            names = [name if times == 1 else f"{name} ({times})" for name, times in found.items()]
            more = f", and {len(names) - 40} more" if len(names) > 40 else ""
            lines.append(f"{sum(found.values())} x {text}" + ("" if step in COUNTED_ONLY else f": {', '.join(names[:40])}{more}"))
    return lines


def open_findings(root, result_id=None, before=None, fixes=None):
    """Every assessed rule that still needs a reader, most severe first."""
    result, ns = select_result(root, result_id)
    rules = rule_index(root, ns)
    from_disa = describe_content(root, result, ns)["from_disa"]
    rows = {}
    for rule in result.findall(ns + "rule-result"):
        outcome = (rule.findtext(ns + "result") or "").strip()
        if outcome not in OPEN_OUTCOMES:
            continue
        rule_id = rule.get("idref")
        known = rules.get(rule_id, {})
        severity = (rule.get("severity") or known.get("severity") or "unknown").lower()
        row = {
            "category": CATEGORIES.get(severity, UNRATED), "severity": severity, "result": outcome,
            "stig_ids": known.get("stig_ids", []), "rule_id": rule_id, "title": known.get("title", ""),
        }
        messages = " ".join(message.text or "" for message in rule.findall(ns + "message"))
        row["next"] = next_step(row, known.get("has_fix"), from_disa, messages, before, fixes)
        rows[(rule_id, outcome)] = row
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(rows.values(), key=lambda row: (order.get(row["severity"], 3), OPEN_OUTCOMES.index(row["result"]),
                                                  row["stig_ids"], row["rule_id"]))


def platform_index(node, ns, above=()):
    """The platform conditions on each rule, the benchmark's and its groups' first. One of each list has to hold."""
    own = [platform.get("idref") for platform in node.findall(ns + "platform")]
    levels = above + ((own,) if own else ())
    if node.tag == ns + "Rule":
        return {node.get("id"): levels}
    found = {}
    for child in node:
        if child.tag in (ns + "Group", ns + "Rule"):
            found.update(platform_index(child, ns, levels))
    return found


def mostly_skipped_for(root, result, ns, not_applicable, selected_count):
    """The condition that made the content skip more than half of the selected rules, or None.

    A package that is not installed does not count: before its first fixes an Ubuntu 24.04 machine skips
    80 of 230 rules because auditd is missing, and STIG apply installs it. A condition on the machine
    itself, such as its release or its kernel, keeps the fixes away from those rules as well.
    """
    held = {node.get("idref") for node in result.findall(ns + "platform")}
    benchmark = root if local(root) == "Benchmark" else next(iter(root.iter(ns + "Benchmark")), root)
    conditions, reasons = platform_index(benchmark, ns), Counter()
    for rule_id in sorted(not_applicable):
        unmet = next((names for names in conditions.get(rule_id, ()) if not held.intersection(names)),
                     ["(not named in the results)"])
        if not all(name.startswith("#package_") for name in unmet):
            reasons[" or ".join(name.lstrip("#") for name in unmet)] += 1
    return reasons.most_common(1)[0][0] if 2 * sum(reasons.values()) > selected_count else None


def summarize(root, result_id=None, tailoring=None, before=None, fixes=None):
    selected, ns = select_result(root, result_id)
    counts = Counter({value: 0 for value in OUTCOMES})
    by_outcome = defaultdict(set)
    instances_by_rule = Counter()
    for rule in selected.findall(ns + "rule-result"):
        rule_id = rule.get("idref")
        outcomes = rule.findall(ns + "result")
        if not rule_id or len(outcomes) != 1:
            raise ValueError("A rule-result is missing its ID or single outcome")
        value = (outcomes[0].text or "").strip()
        if value not in OUTCOMES:
            raise ValueError("Unrecognized rule outcome; inspect the original XML")
        counts[value] += 1
        by_outcome[value].add(rule_id)
        instances_by_rule[rule_id] += 1
    if not instances_by_rule:
        raise ValueError("No assessed rule-result instances; this is not a completed assessment")
    # OpenSCAP lists every rule in the benchmark and marks those the profile left out
    # notselected, so only the other outcomes come from rules the profile assessed.
    selected_rules = set().union(*(by_outcome[value] for value in OUTCOMES if value != "notselected"))
    if not selected_rules:
        raise ValueError("Every rule-result is notselected, so the profile assessed nothing; "
                         "check the profile ID and any tailoring")
    profile = selected.find(ns + "profile")
    rows = open_findings(root, result_id, before, fixes)
    failed = [row for row in rows if row["result"] == "fail"]
    known = rule_index(root, ns)
    fixable = {short_rule(row["rule_id"]) for row in failed if known.get(row["rule_id"], {}).get("has_fix")}
    values = {node.get("idref"): (node.text or "").strip() for node in selected.findall(ns + "set-value")}
    password_age = next((value for name, value in values.items() if name.endswith("_" + PASSWORD_AGE_VALUE)), "")
    by_category = Counter({name: 0 for name in list(CATEGORIES.values()) + [UNRATED]})
    by_category.update(row["category"] for row in failed)
    report = {
        "result_id": selected.get("id"),
        "profile": profile.get("idref") if profile is not None else None,
        "result_instances": sum(counts.values()),
        "unique_rule_ids": len(instances_by_rule),
        "selected_result_instances": sum(counts.values()) - counts["notselected"],
        "selected_rule_ids": len(selected_rules),
        "rules_with_repeated_instances": sum(value > 1 for value in instances_by_rule.values()),
        "outcome_instances": dict(counts),
        "distinct_rule_ids_per_outcome": {value: len(by_outcome[value]) for value in OUTCOMES},
        "has_scanner_errors_or_unknowns": bool(counts["error"] or counts["unknown"]),
        "content": describe_content(root, selected, ns, tailoring),
        "failed_by_category": dict(by_category),
        # One line per failing CAT I rule: its STIG ID where the content has one, its rule and title.
        "failed_cat_i": [" ".join(row["stig_ids"] + [f"({short_rule(row['rule_id'])}):", row["title"]]).strip()
                         for row in failed if row["category"] == "CAT I"],
        "failed_cat_i_ids": once(rule_name(row) for row in failed if row["category"] == "CAT I"),
        # An open CAT I rule without a verdict is as much of a finding until someone has assessed it.
        "undecided_cat_i_ids": once(rule_name(row) for row in rows if row["category"] == "CAT I" and row["result"] != "fail"),
        "next_steps": next_steps(rows),
        "next_counts": dict(Counter(row["next"][0] for row in rows)),
        "failed_before": sum(outcome == "fail" for outcome, _printed in before.values()) if before else None,
        # When this is set, the counts describe the few rules that were left, not the machine.
        "mostly_skipped_for": mostly_skipped_for(root, selected, ns, by_outcome["notapplicable"], len(selected_rules)),
        # What the fixes do to the passwords already set. The profile may leave that rule out, as Ubuntu's
        # does; days is null when the content does not state the maximum age.
        "password_max_age": {
            "set_by_fixes": not any(short_rule(name) == PASSWORD_AGE_RULE for name in by_outcome["notselected"]),
            "days": int(password_age) if password_age.isdigit() else None},
        # Which of these the fixes would do on this machine, because one of its rules has a fix and fails now.
        "fixes_would": sorted(name for name, rules in WOULD.items() if rules & fixable),
        # The packages they take off it.
        "fixes_remove": sorted(name[8:-8] for name in fixable if re.fullmatch(r"package_.+_removed", name)),
        "note": "Distinct rule IDs can overlap between outcome categories. result_instances and unique_rule_ids "
                "include notselected rules, which the profile did not assess; the selected_ totals leave them out. "
                "No compliance percentage is calculated.",
    }
    if tailoring:
        report["tailoring"] = {key: tailoring[key] for key in ("tailoring_id", "profile_id", "extends", "left_out_count",
                                                               "values_set", "rules_refined_count", "sha256")
                               if key in tailoring}
        report["tailoring"].update(tailoring_effect(root, ns, tailoring, values))
    return report


def profile_value(profile, value, ns):
    """The text a profile gives a value: its own, the choice it selects, or the value's default."""
    for node in profile.findall(ns + "set-value"):
        if node.get("idref") == value.get("id"):
            return (node.text or "").strip()
    selector = next((node.get("selector") for node in profile.findall(ns + "refine-value")
                     if node.get("idref") == value.get("id")), None)
    choices = {node.get("selector") or "": (node.text or "").strip() for node in value.findall(ns + "value")}
    return choices.get(selector or "", choices.get(""))


def tailoring_effect(root, ns, tailoring, values):
    """What an exceptions file changed in this scan, compared with the profile it extends.

    An ID that is not in the content, misspelled or renamed by a newer release, leaves nothing out.
    usg's own files list every value and rule of the profile, so only the differences say anything.
    """
    items = {node.get("id"): node for node in root.iter() if local(node) in ("Profile", "Group", "Rule", "Value")}
    profile = items.get(tailoring["extends"])
    if profile is None:
        return {}
    chosen = {node.get("idref"): node.get("selected") for node in profile.findall(ns + "select")}
    changed = []
    for value_id in tailoring["values"]:
        published = profile_value(profile, items[value_id], ns) if value_id in items else None
        if value_id in values and values[value_id] != published:
            text = f"is {values[value_id]} instead of {published}"
            # The list of allowed local accounts has hundreds of characters; the file itself shows it.
            changed.append(f"{value_id.split('_value_', 1)[-1]} {text if len(text) < 120 else 'differs from the profile'}")
    return {
        "left_out_unknown": [item for item in tailoring["left_out"] if item not in items],
        "values_changed": changed,
        "rules_added": [short_rule(item) for item in tailoring["selected"] if item in items and local(items[item]) == "Rule"
                        and chosen.get(item, items[item].get("selected", "true")) not in ("true", "1")],
    }


def describe_tailoring(root):
    """The profile an XCCDF tailoring file defines, the profile it extends and what it leaves out."""
    namespace = root.tag.split("}", 1)[0].lstrip("{") if root.tag.startswith("{") else ""
    if local(root) != "Tailoring" or namespace != "http://checklists.nist.gov/xccdf/1.2":
        raise ValueError("Not an XCCDF 1.2 tailoring file: its root element is not Tailoring")
    ns = "{" + namespace + "}"
    profiles = root.findall(ns + "Profile")
    if len(profiles) != 1:
        raise ValueError(f"Expected one Profile in the tailoring file, found {len(profiles)}")
    profile = profiles[0]
    if not profile.get("id") or not profile.get("extends"):
        raise ValueError("The tailoring file's Profile needs an id and the profile it extends")
    # selected is an XML boolean: 0 and 1 mean the same as false and true.
    selections = profile.findall(ns + "select")
    left_out = sorted({node.get("idref") for node in selections
                       if (node.get("selected") or "").strip() in ("false", "0") and node.get("idref")})
    selected = sorted({node.get("idref") for node in selections
                       if (node.get("selected") or "").strip() in ("true", "1") and node.get("idref")})
    values = [node.get("idref") for name in ("set-value", "refine-value") for node in profile.findall(ns + name)]
    # refine-rule changes a rule's role, severity or weight; role "unchecked" stops its check.
    refined = sorted({node.get("idref") for node in profile.findall(ns + "refine-rule") if node.get("idref")})
    benchmark = root.find(ns + "benchmark")
    return {
        "tailoring_id": root.get("id"),
        "benchmark": benchmark.get("href") if benchmark is not None else None,
        "profile_id": profile.get("id"),
        "extends": profile.get("extends"),
        "title": child_text(profile, "title"),
        "left_out": left_out,
        "left_out_count": len(left_out),
        "selected": selected,
        "selected_count": len(selected),
        "values": values,
        "values_set": len(values),
        "rules_refined": refined,
        "rules_refined_count": len(refined),
    }


def write_findings(path, rows, from_disa=False):
    """One CSV row per open rule. A leading quote keeps a spreadsheet from running a cell as a formula.

    The first column says whose rating it holds, DISA's or the vendor's. Every cell comes
    from the scanned machine's results, so every cell is guarded: one that starts with
    =, +, - or @, also behind white space, or with a tab or a carriage return.
    """
    def cell(value):
        value = "" if value is None else str(value)
        risky = value[:1] in ("\t", "\r") or value.lstrip()[:1] in ("=", "+", "-", "@")
        return "'" + value if risky else value

    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["category" if from_disa else "vendor_category", "severity", "result", "stig_id", "rule_id",
                         "title", "next_step"])
        for row in rows:
            writer.writerow([cell(value) for value in (row["category"], row["severity"], row["result"],
                                                       " ".join(row["stig_ids"]), row["rule_id"], row["title"],
                                                       row["next"][1])])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("xml", type=Path, nargs="?")
    parser.add_argument("--result-id")
    parser.add_argument("--findings", type=Path, help="write every rule that still needs a reader to this CSV file")
    parser.add_argument("--summary", type=Path, help="write what is printed to this JSON file as well")
    parser.add_argument("--tailoring", type=Path, help="the XCCDF tailoring (exceptions) file the scan used")
    parser.add_argument("--before", type=Path, help="the results of the scan before the fixes")
    parser.add_argument("--fixes", type=Path, action="append", default=[],
                        help="the results oscap wrote while it ran the fixes, if it did; once for each pass")
    args = parser.parse_args()
    if args.xml is None and args.tailoring is None:
        parser.error("name a results file, a --tailoring file, or both")
    tailoring = None
    try:
        if args.tailoring is not None:
            tailoring_data = args.tailoring.read_bytes()
            tailoring = describe_tailoring(ET.fromstring(tailoring_data))
            tailoring["sha256"] = hashlib.sha256(tailoring_data).hexdigest()
    except (OSError, ET.ParseError, ValueError, LookupError) as error:
        parser.exit(1, f"Cannot read the tailoring file: {error}\n")
    if args.xml is None:
        # A file from usg names every rule and value of the profile; the counts say as much.
        print(json.dumps({key: value for key, value in tailoring.items() if key not in ("selected", "values")}, indent=2))
        return
    try:
        # First, so that two of these large files are never in memory together.
        before = recorded(args.before) if args.before else None
        fixes = recorded_passes(path for path in args.fixes if path.exists()) or None
        data = args.xml.read_bytes()
        root = ET.fromstring(data)
        report = summarize(root, args.result_id, tailoring, before, fixes)
        rows = open_findings(root, args.result_id, before, fixes)
        # A scan that skipped most of its rules is no result, so nothing is compared with it, now or later.
        whole = not report["mostly_skipped_for"]
        stamp, earlier = last_findings(args.xml, report["content"]["from_disa"]) if whole and not before else (None, {})
        if earlier:
            result, ns = select_result(root, args.result_id)
            assessed = {rule.get("idref") for rule in result.findall(ns + "rule-result")
                        if (rule.findtext(ns + "result") or "").strip() != "notselected"}
            report["since"] = dict(compare(rows, earlier, assessed), scan=stamp)
            report["next_steps"] = next_steps(rows)
            report["next_counts"] = dict(Counter(row["next"][0] for row in rows))
        if args.findings is not None and whole:
            write_findings(args.findings, rows, report["content"]["from_disa"])
            report["findings_file"] = str(args.findings)
            report["findings_listed"] = len(rows)
    except (OSError, ET.ParseError, ValueError, LookupError) as error:
        parser.exit(1, f"Cannot summarize assessment: {error}\n")
    report["source_sha256"] = hashlib.sha256(data).hexdigest()
    if args.summary is not None:
        args.summary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    # Zero means valid parsing without error/unknown outcomes, not compliance.
    raise SystemExit(2 if report["has_scanner_errors_or_unknowns"] else 0)


if __name__ == "__main__":
    main()
