#!/usr/bin/env python3
"""Seed a fresh Semaphore controller with the guide's project, or update one.

Runs on the controller as root. Without --update, the installer runs it once: it
logs in with the locally generated admin password, creates one project and its
dependent objects through the HTTP API on loopback, including the vendor STIG
lessons, and prints only names and numeric identifiers. It refuses to run twice.

With --update, controller/update-controller.sh runs it on a controller that is
already seeded: it adds the variable groups, template tabs and templates this
release seeds that the project lacks, puts untabbed seeded templates on their
tab, and adds this release's Limit prompt to seeded templates whose Ansible
options you have not changed. Seeded objects that this release replaces are
reported and kept; --remove-replaced deletes them, except a template that a
schedule or integration still runs. It changes nothing else. --plan shows what
an update would do.
"""

import argparse
import copy
import getpass
import http.client
import http.cookiejar
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "http://127.0.0.1:3000/api"
MARKER = Path("/etc/semaphore/.guide-project-seeded")
# The marker's name in releases before v1.12.0. An update renames the file.
FORMER_MARKERS = (Path("/etc/semaphore/.practice-project-seeded"),)
PASSWORD_FILE = Path("/etc/semaphore/initial-admin-password")
# Root-only template backups and records of unconfirmed edits, kept by updates.
BACKUP_DIR = Path("/root/ansible-lab-update")
# Semaphore's project permission to change templates, tabs and variable groups
# (CanManageProjectResources): owners and managers have it; administrators need none.
CAN_MANAGE_PROJECT_RESOURCES = 4
# The permission to change the project itself, its name included; a manager lacks it.
CAN_UPDATE_PROJECT = 2

RECOVERY_PROMPT = [{
    "name": "recovery_snapshot_ack",
    "title": "Selected target recovery point",
    "description": "Snapshot or back up this exact target first. Vendor STIG remediation changes SSH, sudo, kernel and login policy.",
    "type": "enum",
    "required": True,
    "values": [{"name": "SNAPSHOT READY - apply the vendor STIG fixes to this target", "value": "SNAPSHOT READY"}],
}]

# playbooks/operations/reboot.yml reboots only with this answer; check mode needs none.
REBOOT_PROMPT = [{
    "name": "reboot_target_ack",
    "title": "Reboot the target in Limit now",
    "description": "Its services stop and anyone using it is disconnected for a few minutes.",
    "type": "enum",
    "required": True,
    "values": [{"name": "REBOOT NOW - restart this one target", "value": "REBOOT NOW"}],
}]

# playbooks/operations/password.yml reads both answers from its environment. An extra variable,
# a secret one too, would be in the process list, where every account on the controller can
# read it, and Ansible would evaluate it as a template.
SUDO_PASSWORD_PROMPT = [{
    "name": "NEW_SUDO_PASSWORD",
    "title": "New sudo password of svc_ansible",
    "description": "15 characters or more, the same on every machine. The present one is allowed, and starts its days anew.",
    "type": "secret",
    "target": "env",
    "required": True,
}, {
    "name": "NEW_SUDO_PASSWORD_AGAIN",
    "title": "The same password again",
    "description": "Nothing is changed when the two differ.",
    "type": "secret",
    "target": "env",
    "required": True,
}]

# What the guide calls the things it seeds. Releases before v1.12.0 gave them the
# names listed in FORMER_NAMES. An update gives an object that still has an earlier
# name its name of today, and leaves an object you renamed yourself as it is.
PROJECT_NAME = "Ansible Automation"
REPOSITORY_NAME = "Local playbooks"
INVENTORY_NAME = "Inventory file"
SSH_KEY_NAME = "Target SSH key"
SUDO_KEY_NAME = "Target sudo password"
DEFAULTS = "Defaults"
ADMIN_LOGIN = "admin"
ADMIN_NAME = "Ansible Admin"
BASELINE_TAB = "Baseline"
EXAMPLES_TAB = "Examples"
FORMER_NAMES = {
    PROJECT_NAME: ("Ansible Practice",),
    REPOSITORY_NAME: ("Local lab folder",),
    INVENTORY_NAME: ("Lab inventory file",),
    SSH_KEY_NAME: ("Practice target SSH",),
    SUDO_KEY_NAME: ("Lab sudo",),
    DEFAULTS: ("Practice defaults",),
    ADMIN_NAME: ("Lab Administrator",),
    BASELINE_TAB: ("Lessons",),
}

# Release v1.12.0 moved each playbook into the folder of its feature. For one release
# a thin playbook at the earlier path imports the moved one, so a template or command
# that names the earlier path keeps working; an update points the seeded templates
# at the new paths.
MOVED_PLAYBOOKS = {
    "playbooks/ping.yml": "playbooks/baseline/ping.yml",
    "playbooks/baseline.yml": "playbooks/baseline/baseline.yml",
    "playbooks/users.yml": "playbooks/examples/users.yml",
    "playbooks/webserver.yml": "playbooks/examples/webserver.yml",
    "playbooks/patch.yml": "playbooks/patching/patch.yml",
    "playbooks/report.yml": "playbooks/operations/report.yml",
    "playbooks/reboot.yml": "playbooks/operations/reboot.yml",
    "playbooks/stig-audit.yml": "playbooks/stig/audit.yml",
    "playbooks/stig-apply.yml": "playbooks/stig/apply.yml",
}

# Ansible options for each template. The playbooks' preflight requires an explicit
# limit; this release passes the template's Limit option to ansible-playbook as --limit.
ALL_LAB_TARGETS = {"limit": ["lab"]}
# Every job for all machines but Ping starts with the whole group and takes a smaller Limit
# in its Run dialog, such as lab,!lab-alma while that machine is off; an apply still needs a
# preview of exactly the same machines.
LAB_OR_FEWER = {"limit": ["lab"], "allow_override_limit": True}
# STIG apply changes one approved target per run, so its Run dialog asks for the host. So do
# the two examples: Webserver replaces the whole nginx configuration of its machine.
ONE_TARGET_PER_RUN = {"limit": [], "allow_override_limit": True}

# One STIG tab per operating system and version, matching the playbook folders
# playbooks/stig/<system>/<version>/. Each audit runs on the system's inventory
# group, and the playbook skips hosts there that run another system. DISA
# publishes SCAP benchmarks for RHEL 9, Oracle Linux 9 and Ubuntu 24.04. Their prefilled
# path is the system's folder under the lab folder's content/ folder: the playbook scans
# with the one *_Benchmark.xml file there, so a newer release needs no edit.
DISA_PROFILE = "xccdf_mil.disa.stig_profile_MAC-1_Classified"
STIG_SYSTEMS = [
    # label, playbook folder, inventory group, the folder for DISA's SCAP benchmark in the lab folder
    ("RHEL 9", "rhel/9", "enterprise_linux", "content/rhel/9"),
    ("AlmaLinux 9", "almalinux/9", "enterprise_linux", None),
    ("Rocky Linux 9", "rocky/9", "enterprise_linux", None),
    ("Oracle Linux 9", "oracle/9", "enterprise_linux", "content/oracle/9"),
    ("Ubuntu 24.04", "ubuntu/24.04", "ubuntu", "content/ubuntu/24.04"),
]


def stig_tab(label):
    return f"STIG · {label}"


def disa_group(label):
    return f"DISA SCAP file · {label}"


def stig_lessons(label, folder, group, disa_file):
    audit, apply = (str(Path("playbooks/stig", folder, name)) for name in ("audit.yml", "apply.yml"))
    # An audit starts with the whole group and takes fewer, such as the one machine just prepared.
    all_or_fewer = {"limit": [group], "allow_override_limit": True}
    lessons = [
        (f"{label} · STIG audit", audit, [], DEFAULTS, [], all_or_fewer),
        (f"{label} · STIG apply (approval required)", apply, [], DEFAULTS,
         RECOVERY_PROMPT, ONE_TARGET_PER_RUN),
        (f"{label} · STIG apply, allow required reboot", apply, [], "Allow required reboot",
         RECOVERY_PROMPT, ONE_TARGET_PER_RUN),
    ]
    if disa_file:
        lessons.append((f"{label} · STIG audit, DISA SCAP file", audit, [], disa_group(label), [], all_or_fewer))
    return lessons


LESSONS = [
    # name, playbook, extra arguments, variable group, run prompt, Ansible options
    ("Ping", "playbooks/baseline/ping.yml", [], DEFAULTS, [], ALL_LAB_TARGETS),
    ("Baseline preview", "playbooks/baseline/baseline.yml", ["--check", "--diff"], DEFAULTS, [], LAB_OR_FEWER),
    ("Baseline apply", "playbooks/baseline/baseline.yml", ["--diff"], DEFAULTS, [], LAB_OR_FEWER),
    ("Users", "playbooks/examples/users.yml", [], DEFAULTS, [], ONE_TARGET_PER_RUN),
    ("Webserver", "playbooks/examples/webserver.yml", [], DEFAULTS, [], ONE_TARGET_PER_RUN),
    ("Patch preview", "playbooks/patching/patch.yml", ["--check", "--diff"], DEFAULTS, [], LAB_OR_FEWER),
    ("Patch, no reboot", "playbooks/patching/patch.yml", [], DEFAULTS, [], LAB_OR_FEWER),
    ("Patch, allow required reboot", "playbooks/patching/patch.yml", [], "Allow required reboot", [], LAB_OR_FEWER),
] + [lesson for system in STIG_SYSTEMS for lesson in stig_lessons(*system)] + [
    # Day-to-day jobs. The health report reads without sudo, so it works right after Ping.
    ("Health report", "playbooks/operations/report.yml", [], DEFAULTS, [], LAB_OR_FEWER),
    ("Reboot one target", "playbooks/operations/reboot.yml", [], DEFAULTS, REBOOT_PROMPT, ONE_TARGET_PER_RUN),
    ("Set the sudo password", "playbooks/operations/password.yml", [], DEFAULTS, SUDO_PASSWORD_PROMPT, LAB_OR_FEWER),
]
LESSON_OF = {lesson[0]: lesson for lesson in LESSONS}

# What releases before v1.17.0 gave these templates: no Limit in the Run dialog, where
# Semaphore ignores one that is sent anyway. An update gives a template today's options
# while it still has exactly these.
FORMER_OPTIONS = {**dict.fromkeys(("Baseline preview", "Baseline apply", "Patch preview", "Patch, no reboot",
                                   "Patch, allow required reboot", "Users", "Webserver", "Health report"),
                                  ALL_LAB_TARGETS),
                  **{name: {"limit": options["limit"]} for name, playbook, _, _, _, options in LESSONS
                     if playbook.endswith("/audit.yml")}}

# The same reviewed playbooks for the machines moved to Prod, on one tab of their own. An
# update adds them once the project has the File inventory inventories/prod.ini. That file
# has no Lab machine and lab.ini no Prod machine, so neither kind of job reaches the other's.
# The STIG templates cover every system at once: the shared playbooks give each host its own
# vendor's content, exceptions file and report folder.
PROD_INVENTORY = "inventories/prod.ini"
# Ansible fills in the folder of each host's own system.
PROD_CONTENT = "content/{{ stig_systems[stig_os_key].folder }}"
PROD_LESSONS = [(f"Prod · {name}", playbook, extra_args, group, prompt,
                 dict(options, limit=["prod"] if options["limit"] else []))
                for name, playbook, extra_args, group, prompt, options in LESSONS
                if not playbook.startswith(("playbooks/stig/", "playbooks/examples/"))]
PROD_LESSONS += stig_lessons("Prod", "", "prod", PROD_CONTENT)
PROD_VIEWS = [("Prod", [lesson[0] for lesson in PROD_LESSONS])]


VARIABLE_GROUPS = {
    DEFAULTS: {},
    "Allow required reboot": {"allow_reboot": True},
    # Copy DISA's benchmark into this folder of the lab folder; the playbook stops
    # with an explanation while the folder holds none, or more than one.
    **{disa_group(label): {"stig_content_file": disa_file, "stig_content_profile": DISA_PROFILE}
       for label, _folder, _group, disa_file in STIG_SYSTEMS if disa_file},
}
# Added with the Prod tab.
PROD_VARIABLE_GROUPS = {disa_group("Prod"): {"stig_content_file": PROD_CONTENT, "stig_content_profile": DISA_PROFILE}}


# Templates have exactly one view besides All. Put routine checks first and
# keep the explicit restart separate from both diagnostics and patching. The sudo
# password is a setting that every machine shares, so its job is on the Baseline tab.
PATCH_TAB = ("Patching", ["Patch preview", "Patch, no reboot", "Patch, allow required reboot"])
STIG_TABS = [(stig_tab(system[0]), [lesson[0] for lesson in stig_lessons(*system)]) for system in STIG_SYSTEMS]
EXAMPLE_TAB = (EXAMPLES_TAB, ["Users", "Webserver"])
VIEWS = [
    ("Checks", ["Ping", "Health report"]),
    (BASELINE_TAB, ["Baseline preview", "Baseline apply", "Set the sudo password"]),
    PATCH_TAB,
    ("Reboot", ["Reboot one target"]),
    *STIG_TABS,
    EXAMPLE_TAB,
]
# A normal controller update preserves the previous layout. Changing the menus
# on an existing project is a separate, reviewable action in organize-tabs.py.
# A template that a release adds needs its tab here as well.
PREVIOUS_VIEWS = [
    (BASELINE_TAB, ["Ping", "Baseline preview", "Baseline apply", "Set the sudo password"]),
    PATCH_TAB,
    *STIG_TABS,
    ("Operations", ["Health report", "Reboot one target"]),
    EXAMPLE_TAB,
]


def assignments(views):
    return {name: title for title, names in views for name in names}


VIEW_OF = assignments(VIEWS)


def update_views(views):
    titles = {view["title"] for view in views}
    if titles & {"Baseline", "Lessons", "Operations"} and not titles & {"Checks", "Reboot"}:
        return PREVIOUS_VIEWS
    return VIEWS


# The tab that releases before v1.12.0 put these templates on. An update moves one that
# is still there to its tab of today, and leaves one you moved elsewhere where it is.
FORMER_TAB_OF = {"Users": BASELINE_TAB, "Webserver": BASELINE_TAB}

# What releases before 1.7.0 seeded and the per-system STIG tabs replace, with the
# name that each system's replacement has after "<system> · ". Updates report
# these and keep them; --remove-replaced deletes them, which also deletes the
# templates' task history. Semaphore would delete a template's schedules and
# integrations with it too, so a template that any of them runs is kept. The old
# templates still run the shared playbooks.
REPLACED_BY = {"STIG audit (vendor scan only)": "STIG audit",
               "STIG apply (vendor fixes, approval required)": "STIG apply (approval required)",
               "STIG apply, allow required reboot": "STIG apply, allow required reboot",
               "STIG audit, local SCAP content": "STIG audit, DISA SCAP file"}
REPLACED_TEMPLATES = list(REPLACED_BY)
REPLACED_VIEWS = ["STIG"]
# A replaced variable group is removed only while it still holds what was seeded;
# one you filled in keeps your values until you delete it yourself.
REPLACED_ENVIRONMENTS = {"Local SCAP content": {"stig_content_file": "content/REPLACE_WITH_BENCHMARK.xml",
                                                "stig_content_profile": "REPLACE_WITH_PROFILE_ID"}}


def seeded_marker():
    """The file that marks a seeded controller, under its name of today or an earlier one."""
    return next((path for path in (MARKER, *FORMER_MARKERS) if path.exists()), None)


def lab_dir_path(value):
    """The repository URL must be an absolute directory so Semaphore treats it as local."""
    path = Path(value)
    if not path.is_absolute() or str(path) == "/":
        raise ValueError("The lab folder must be an absolute path below /")
    return str(path)


def seeded_description(options):
    limit = ", ".join(options["limit"])
    if not limit:
        rule = "Enter exactly one host in the Limit prompt."
    elif limit in ("lab", "prod"):
        fewer = f", or fewer in the Limit prompt, such as {limit},!NAME" if options.get("allow_override_limit") else ""
        rule = f"Limit: every host in the {limit} group{fewer}."
    else:
        fewer = ", or fewer in the Limit prompt, such as NAME" if options.get("allow_override_limit") else ""
        rule = f"Limit: the {limit} group{fewer}; hosts there that run another system are skipped."
    return f"Seeded by the guide; runs from the local lab folder. {rule}"


def template_payload(project_id, ids, lesson, vaults=(), view_of=VIEW_OF):
    name, playbook, extra_args, group, prompt, options = lesson
    return {
        "project_id": project_id,
        "name": name,
        "app": "ansible",
        "playbook": playbook,
        "inventory_id": ids["inventory"],
        "repository_id": ids["repository"],
        # environment_id is deprecated since Semaphore 2.18; a list replaces it.
        "environment_ids": [ids["environments"][group]],
        "arguments": json.dumps(extra_args),
        "task_params": copy.deepcopy(options),
        "description": seeded_description(options),
        "allow_override_args_in_task": False,
        "suppress_success_alerts": False,
        "survey_vars": prompt,
        # Without a tab, Semaphore lists the template only under All.
        "view_id": ids.get("views", {}).get(view_of.get(name)),
        "vaults": [dict(vault) for vault in vaults],
    }


def repository_payload(project_id, ids, lab_dir):
    return {"project_id": project_id, "name": REPOSITORY_NAME, "git_url": lab_dir,
            "git_branch": "main", "ssh_key_id": ids["none_key"]}


def inventory_payload(project_id, ids):
    return {"project_id": project_id, "name": INVENTORY_NAME, "type": "file",
            "inventory": "inventories/lab.ini", "repository_id": ids["repository"],
            "ssh_key_id": ids["ssh_key"]}


def view_payloads(project_id, first_position=1):
    # Semaphore's own All tab has position 0. A seeded tab there would share its place,
    # and which of the two comes first would then depend on which was saved last.
    return {title: {"project_id": project_id, "title": title, "position": first_position + index}
            for index, (title, _names) in enumerate(VIEWS)}


def environment_payloads(project_id, groups=VARIABLE_GROUPS):
    return {name: {"project_id": project_id, "name": name, "json": json.dumps(values), "env": "{}"}
            for name, values in groups.items()}


def seed_plan(project_id, ids, lab_dir, ssh_login):
    """Pure description of every object to create, in dependency order."""
    return {
        "key": {"project_id": project_id, "name": SSH_KEY_NAME, "type": "ssh",
                "ssh": {"login": ssh_login, "passphrase": "", "private_key": "<read from key file>"}},
        "repository": repository_payload(project_id, ids, lab_dir),
        "inventory": inventory_payload(project_id, ids),
        "environments": environment_payloads(project_id),
        "views": view_payloads(project_id),
        "templates": [template_payload(project_id, ids, lesson) for lesson in LESSONS],
    }


def update_plan(existing, repository_id, inventory_id):
    """Pure description of what an update adds, given the project's current objects.

    existing holds lists as the API returns them: "environments", "views" (id,
    title, position) and "templates", and "triggers", what triggers_of() found
    for the replaced templates. Only templates bound to the lab folder's
    repository and inventory count as seeded; a template of yours with a seeded
    name elsewhere is never touched. Existing objects are never changed, except
    that a seeded template without a tab is put on its tab, and that "limits"
    lists the seeded templates whose Ansible options are still an earlier
    release's, which get those of today. Duplicate names that the update would
    have to choose between are reported and stop an apply.

    Release v1.12.0 gave the seeded objects the names of their features, a tab
    per feature and a folder per feature. "renames" lists the objects that still
    have an earlier release's name, "taken" a new name that something else has,
    "moves" the seeded templates still on their earlier tab, "repoint" the
    seeded templates that still name a playbook's earlier path, and
    "earlier_paths" templates of yours that do, which are only reported.
    existing may also hold "project", "projects", "repository", "inventory",
    "keys" and "users" for the renames; what is missing is not renamed.

    Seeded objects this release replaces are listed under "replaced": the old
    templates, and the old tab and variable group when nothing else uses them.
    A replaced template that a schedule or integration runs, or whose schedules
    and integrations could not be read, is listed under "in_use" instead, and
    kept. A replaced variable group you filled in is listed under "edited"
    instead, and kept. Only remove_replaced() deletes anything.
    """
    renames, taken, several, notes = planned_renames(existing)
    # Everything below reads the names as they are once the renames are done.
    new_name = {(rename["what"], rename["id"]): rename["to"] for rename in renames}
    env_names = [new_name.get(("variable group", env.get("id")), env["name"]) for env in existing["environments"]]
    view_titles = [new_name.get(("tab", view.get("id")), view["title"]) for view in existing["views"]]
    title_of = {view.get("id"): title for view, title in zip(existing["views"], view_titles)}
    # Releases before v1.12.0 put their first tab at Semaphore's own All tab's position.
    # While two tabs share a position, the one saved last comes first: renaming a tab
    # would move it in front of All. So every other tab moves one place up, once.
    # A tab before All keeps its place.
    all_tab = {view.get("position") or 0 for view in existing["views"] if view.get("type") == "all"}
    tied = any((view.get("position") or 0) in all_tab for view in existing["views"] if view.get("type") != "all")
    positions = [{"id": view.get("id"), "title": title_of[view.get("id")], "from": view.get("position") or 0,
                  "to": (view.get("position") or 0) + 1}
                 for view in existing["views"]
                 if view.get("type") != "all" and (view.get("position") or 0) >= min(all_tab)] if tied else []
    layout = update_views(existing["views"])
    view_of = assignments(layout)
    seeded = lab_templates(existing["templates"], view_of, repository_id, inventory_id)
    seeded_names = [t["name"] for t in seeded]
    duplicated = sorted({name for name in seeded_names if seeded_names.count(name) > 1})
    missing_templates = [lesson[0] for lesson in LESSONS if lesson[0] not in seeded_names]
    prod = [i for i in existing.get("inventories") or [] if reads(i, PROD_INVENTORY, repository_id)]
    groups = VARIABLE_GROUPS
    if prod:
        prod_of = assignments(PROD_VIEWS)
        present = {t["name"] for inventory in prod for t in
                   lab_templates(existing["templates"], prod_of, repository_id, inventory["id"])}
        missing_templates += [name for name in prod_of if name not in present]
        layout, view_of, groups = layout + PROD_VIEWS, {**view_of, **prod_of}, {**groups, **PROD_VARIABLE_GROUPS}
        # With per-target passwords in Vault neither inventory has a sudo credential.
        # Of several inventories, the one counts that the jobs with sudo read.
        used = next((i for i in prod if lab_templates(existing["templates"], ["Prod · Baseline apply"], repository_id,
                                                      i["id"])), prod[0])
        if (existing.get("inventory") or {}).get("become_key_id") and not used.get("become_key_id"):
            notes.append(f"The inventory {used['name']!r} has no Sudo Credentials, so on Prod only Ping and Health "
                         "report will work. Choose the key that holds the sudo password of those machines under "
                         f"Inventory -> {used['name']} -> Sudo Credentials.")
    limits = [{"id": t["id"], "name": t["name"], "to": LESSON_OF[t["name"]][5]} for t in seeded
              if t["name"] not in duplicated and has_former_options(t)]
    tabs = [{"id": t["id"], "name": t["name"]} for t in seeded
            if not t.get("view_id") and t["name"] not in duplicated]
    # A template moves only with the update that brings the names of today: while its tab
    # still has the earlier title, or while that update was begun and not finished. Later,
    # a template on Baseline is there because you put it there.
    earlier_title = {view.get("id") for view in existing["views"]
                     if view["title"] in FORMER_NAMES.get(title_of[view.get("id")], ())}
    moves = [{"id": t["id"], "name": t["name"], "view_id": t["view_id"], "to": view_of[t["name"]]} for t in seeded
             if t.get("view_id") and t["name"] not in duplicated and t["name"] in FORMER_TAB_OF
             and title_of.get(t["view_id"]) == FORMER_TAB_OF[t["name"]] != view_of[t["name"]]
             and (t["view_id"] in earlier_title or existing.get("unfinished"))]
    needed_views = ({view_of[name] for name in missing_templates} | {view_of[t["name"]] for t in tabs}
                    | {move["to"] for move in moves})
    earlier = [t for t in existing["templates"]
               if t.get("repository_id") == repository_id and t.get("playbook") in MOVED_PLAYBOOKS]
    guide_names = set(view_of) | set(REPLACED_TEMPLATES)
    repoint = [t for t in earlier if t["name"] in guide_names and t.get("inventory_id") == inventory_id]
    needed_envs = {lesson[3] for lesson in LESSONS + PROD_LESSONS if lesson[0] in missing_templates}
    # Which of them the jobs should use is a question only while one of the jobs is missing.
    if len(prod) > 1 and any(lesson[0] in missing_templates for lesson in PROD_LESSONS):
        several.append(f"inventory that reads {PROD_INVENTORY}")
    ambiguous = sorted(set([f"variable group {name!r}" for name in needed_envs if env_names.count(name) > 1]
                           + [f"tab {title!r}" for title in needed_views if view_titles.count(title) > 1] + several))
    triggers = existing.get("triggers", {})
    candidates = lab_templates(existing["templates"], REPLACED_TEMPLATES, repository_id, inventory_id)
    in_use = [t for t in candidates if triggered(triggers.get(t["id"]))]
    replaced = [t for t in candidates if t not in in_use]
    others = [t for t in existing["templates"] if t not in replaced]
    return {
        "environments": [name for name in groups if name not in env_names],
        "views": [title for title, _names in layout if title not in view_titles],
        "templates": missing_templates,
        "tabs": sorted(tabs, key=lambda t: (t["name"], t["id"])),
        "duplicates": duplicated,
        "ambiguous": ambiguous,
        "renames": renames,
        "taken": taken,
        "notes": notes,
        # Highest first, so that no two of them share a place on the way.
        "positions": sorted(positions, key=lambda item: -item["from"]),
        "moves": sorted(moves, key=lambda t: (t["name"], t["id"])),
        "limits": sorted(limits, key=lambda t: (t["name"], t["id"])),
        "repoint": sorted(({"id": t["id"], "name": t["name"], "from": t["playbook"],
                            "to": MOVED_PLAYBOOKS[t["playbook"]]} for t in repoint),
                          key=lambda t: (t["name"], t["id"])),
        "earlier_paths": sorted(({"id": t["id"], "name": t["name"], "playbook": t["playbook"],
                                  "moved_to": MOVED_PLAYBOOKS[t["playbook"]]} for t in earlier if t not in repoint),
                                key=lambda t: (t["name"], t["id"])),
        "replaced": {
            "templates": sorted(({"id": t["id"], "name": t["name"]} for t in replaced),
                                key=lambda t: (t["name"], t["id"])),
            "views": [{"id": v["id"], "title": v["title"]} for v in existing["views"]
                      if v["title"] in REPLACED_VIEWS and not any(t.get("view_id") == v["id"] for t in others)],
            "environments": [{"id": e["id"], "name": e["name"]} for e in existing["environments"]
                             if e["name"] in REPLACED_ENVIRONMENTS and not edited(e)
                             and not any(e["id"] in environments_of(t) for t in others)],
        },
        "in_use": sorted(({"id": t["id"], "name": t["name"], **trigger_names(triggers.get(t["id"]))}
                          for t in in_use), key=lambda t: (t["name"], t["id"])),
        "edited": [e["name"] for e in existing["environments"] if e["name"] in REPLACED_ENVIRONMENTS and edited(e)],
    }


def has_former_options(template):
    """Whether a seeded template still has the Ansible options that an earlier release gave it.

    It must also run its own playbook with its own arguments: one that you turned into
    another job is yours. An option that is off counts as absent, as the UI may save it.
    """
    name, path = template.get("name"), template.get("playbook")
    if name not in FORMER_OPTIONS:
        return False
    _name, playbook, extra_args, *_rest = LESSON_OF[name]
    options = {key: value for key, value in (template.get("task_params") or {}).items() if value}
    return (options == FORMER_OPTIONS[name] and MOVED_PLAYBOOKS.get(path, path) == playbook
            and json.loads(template.get("arguments") or "[]") == extra_args)


def limit_changes(plan):
    """What a plan does to the Limit of the templates it gives today's options, as readable lines."""
    return [f"{item['name']}: " + (f"starts with {item['to']['limit'][0]} and takes fewer, such as one machine's name"
                                   if item["to"]["limit"] else "asks for one machine and no longer runs on all of them")
            for item in plan["limits"]]


def reads(inventory, path, repository_id):
    """Whether this is a File inventory of that path in the lab folder's repository."""
    return (inventory.get("type") == "file" and inventory.get("repository_id") == repository_id
            and inventory.get("inventory") == path)


def planned_renames(existing):
    """(renames, taken, several, notes) for the seeded objects that still have an earlier release's name.

    A project, repository, inventory, key, variable group, tab or administrator is
    renamed only while its name is one that an earlier release gave it. The keys
    are the ones the inventory uses to log in and for sudo, and the administrator
    is the login the installer created. Where something else already has the new
    name, nothing is renamed and the pair is listed under taken. A variable group
    or tab whose earlier name two objects share is listed under several. notes
    says what this login may not rename.
    """
    renames, taken, several, notes = [], [], [], []

    def consider(what, item, new, field="name", others=()):
        if not item or item.get(field) not in FORMER_NAMES[new]:
            return
        if any(other.get(field) == new for other in others if other.get("id") != item.get("id")):
            taken.append(f"{what} {new!r}, the new name of the seeded {item[field]!r}")
            return
        renames.append({"what": what, "id": item.get("id"), "from": item[field], "to": new})

    def consider_named(what, items, new, field="name"):
        # Found by name alone: with two of that name, which one the installer made cannot be told.
        named = [item for item in items if item.get(field) in FORMER_NAMES[new]]
        if len(named) > 1:
            several.append(f"{what} {named[0][field]!r}")
        elif named:
            consider(what, named[0], new, field, items)

    project = existing.get("project")
    if project and project.get("name") in FORMER_NAMES[PROJECT_NAME] and existing.get("may_rename_project") is False:
        notes.append(f"The project keeps its name {project['name']!r}: this login may not rename a project. An "
                     "administrator or the project's owner can, with this update or under the project's settings.")
    else:
        consider("project", project, PROJECT_NAME, others=existing.get("projects") or [])
    consider("repository", existing.get("repository"), REPOSITORY_NAME, others=existing.get("repositories") or [])
    inventory = existing.get("inventory") or {}
    consider("inventory", inventory, INVENTORY_NAME, others=existing.get("inventories") or [])
    keys = existing.get("keys") or []
    by_id = {key.get("id"): key for key in keys}
    consider("key", by_id.get(inventory.get("ssh_key_id")), SSH_KEY_NAME, others=keys)
    consider("key", by_id.get(inventory.get("become_key_id")), SUDO_KEY_NAME, others=keys)
    consider_named("variable group", existing.get("environments") or [], DEFAULTS)
    consider_named("tab", existing.get("views") or [], BASELINE_TAB, field="title")
    if existing.get("users") is None and "may_rename_project" in existing:
        notes.append("The administrator's name was not looked at: only a Semaphore administrator may list the users. "
                     f"One named {FORMER_NAMES[ADMIN_NAME][0]!r} can be renamed under Users.")
    for user in existing.get("users") or []:
        if user.get("username") == ADMIN_LOGIN:
            consider("administrator", user, ADMIN_NAME)
    return renames, taken, several, notes


def lab_templates(templates, names, repository_id, inventory_id):
    """The templates with these names that run from the lab folder's repository and inventory."""
    return [t for t in templates if t["name"] in names
            and t.get("repository_id") == repository_id and t.get("inventory_id") == inventory_id]


def triggered(runs):
    """Whether a replaced template must stay: something runs it, or that could not be read."""
    return runs is None or bool(runs.get("error") or runs.get("schedules") or runs.get("integrations"))


def trigger_names(runs):
    """What triggers_of() found for one template, reduced to IDs and names."""
    if runs is None or runs.get("error"):
        return {"error": (runs or {}).get("error") or "not checked"}
    return {kind: [{"id": item["id"], "name": item.get("name") or ""} for item in runs[kind]]
            for kind in ("schedules", "integrations")}


def edited(environment):
    """Whether a replaced variable group holds anything but the values it was seeded with."""
    try:
        values = json.loads(environment.get("json") or "")
    except ValueError:
        return True
    try:
        variables = json.loads(environment.get("env") or "{}")
    except ValueError:
        return True
    return values != REPLACED_ENVIRONMENTS[environment["name"]] or variables != {}


def environments_of(template):
    """Every variable group a template links, under either of Semaphore's fields."""
    linked = set(template.get("environment_ids") or [])
    if template.get("environment_id"):
        linked.add(template["environment_id"])
    return linked


def replaced_names(plan):
    """The replaced objects of a plan as one readable list."""
    replaced = plan["replaced"]
    return ([f"template {t['name']!r}" for t in replaced["templates"]]
            + [f"tab {v['title']!r}" for v in replaced["views"]]
            + [f"variable group {e['name']!r}" for e in replaced["environments"]])


def in_use_names(plan):
    """The replaced templates that stay because something runs them, as readable lines."""
    return [f"template {t['name']!r}: {why_kept(t)}" for t in plan["in_use"]]


def successors(name):
    """The per-system templates that replace an old seeded template."""
    return [lesson[0] for lesson in LESSONS if lesson[0].endswith(f" · {REPLACED_BY[name]}")]


def why_kept(template):
    """Why a replaced template stays, from its trigger_names(), and what to do about it."""
    if template.get("error"):
        return (f"its schedules and integrations could not be read ({template['error']}), and Semaphore "
                "would delete them with it")
    uses = [f"{kind} {item['name']!r} (ID {item['id']})" if item["name"] else f"{kind} ID {item['id']}"
            for kind, items in (("schedule", template["schedules"]), ("integration", template["integrations"]))
            for item in items]
    return (f"{', '.join(uses)} {'runs' if len(uses) == 1 else 'run'} it. Move its schedules and integrations "
            f"to the per-system templates that replace it, such as {successors(template['name'])[0]!r}, "
            "then run the update with --remove-replaced")


def first_free_position(views):
    return max((view.get("position") or 0 for view in views), default=-1) + 1


# The settings an update must never lose when it puts a template on a tab.
KEPT_FIELDS = ("name", "app", "view_id", "playbook", "inventory_id", "repository_id", "environment_ids",
               "arguments", "task_params", "survey_vars", "vaults", "description", "type",
               "allow_override_args_in_task", "suppress_success_alerts")


def kept_settings(template):
    settings = {field: template.get(field) for field in KEPT_FIELDS}
    settings["environment_ids"] = sorted(settings["environment_ids"] or [])
    return settings


def parse_body(raw):
    """Semaphore answers JSON for objects but plain text for /ping; keep both."""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


def error_reason(raw):
    """Semaphore's reason for refusing a request: the "error" field of its JSON answer, shortened."""
    try:
        reason = json.loads(raw).get("error")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(reason, str):
        return ""
    reason = " ".join("".join(c if c.isprintable() else " " for c in reason).split())
    return reason if len(reason) <= 200 else reason[:197] + "..."


class ApiError(SystemExit):
    """Semaphore refused a request; the message gives its reason, never the request body."""

    def __init__(self, method, path, status, reason=""):
        super().__init__(f"{method} {path} failed with HTTP {status}" + (f": {reason}" if reason else ""))
        self.status, self.reason = status, reason


class Client:
    def __init__(self, base, token=None):
        self.base = base
        self.token = token
        # Semaphore marks its session cookie Secure when its web_host is https. On
        # loopback, plain http never leaves the controller, so the cookie goes back too.
        loopback = urllib.parse.urlsplit(base).hostname in ("127.0.0.1", "::1")
        policy = http.cookiejar.DefaultCookiePolicy(
            secure_protocols=("https", "wss", "http") if loopback else ("https", "wss"))
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar(policy))
        )

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with self.opener.open(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            # Show Semaphore's own reason from its answer. Never echo the request body;
            # it may hold credentials.
            try:
                answer = error.read(4096)
            except (OSError, http.client.HTTPException):
                answer = b""
            raise ApiError(method, path, error.code, error_reason(answer)) from None
        return parse_body(raw)


def wait_ready(client):
    for _ in range(30):
        try:
            client.call("GET", "/ping")
            return
        except (OSError, SystemExit):
            time.sleep(1)
    raise SystemExit("Semaphore did not answer /api/ping")


def log_in(client, admin_login, ask=False):
    """Log in and return the user as GET /user describes it.

    Uses SEMAPHORE_API_TOKEN when set, otherwise the installer's admin password.
    With ask, a password that is missing or no longer works (changed in the UI)
    is asked for at the terminal, without echo; it goes only to Semaphore on loopback.
    """
    if client.token:
        try:
            return client.call("GET", "/user")
        except ApiError as error:
            if error.status != 401:
                raise
            raise SystemExit("Semaphore does not accept SEMAPHORE_API_TOKEN: the token is wrong, expired or "
                             "deleted. Nothing was changed.") from None
    try:
        password = PASSWORD_FILE.read_text().strip()
    except OSError:
        password = None
    if password is not None:
        try:
            client.call("POST", "/auth/login", {"auth": admin_login, "password": password})
        except SystemExit:
            pass
        else:
            return session_user(client)
    if not (ask and sys.stdin.isatty()):
        raise SystemExit("The installer's admin password is missing or no longer logs in. Run this "
                         "from a terminal to be asked for a Semaphore administrator's login and "
                         "password, or set SEMAPHORE_API_TOKEN to an administrator's API token. "
                         "Nothing was changed.")
    print("The installer's admin password is missing or no longer logs in (changed in the UI?).",
          file=sys.stderr)
    try:
        # On standard error, as the line above and getpass's prompt are: with the plan saved
        # to a file or piped, a prompt on standard output would go there and look like a hang.
        print(f"Semaphore administrator login [{admin_login}]: ", end="", file=sys.stderr, flush=True)
        login = input().strip() or admin_login
        password = getpass.getpass("Password: ")
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("\nNo login given; nothing was changed.") from None
    try:
        client.call("POST", "/auth/login", {"auth": login, "password": password})
    except SystemExit:
        raise SystemExit("That login and password did not work; nothing was changed.") from None
    return session_user(client)


def session_user(client):
    """The user of the session a password login opened.

    Semaphore accepts a password before it asks for a second factor, so the
    login is complete only once GET /user answers.
    """
    try:
        return client.call("GET", "/user")
    except ApiError as error:
        if error.status != 401:
            raise
        # TOTP_REQUIRED for an account with one-time codes; no reason when no session came back.
        cause = (f"Semaphore also wants a second factor ({error.reason}), which this script cannot enter"
                 if error.reason else "Semaphore did not accept the session it had just opened")
        raise SystemExit(f"The password was accepted, but {cause}. Create an API token for a Semaphore "
                         "administrator in the UI, set SEMAPHORE_API_TOKEN to it and run this again with "
                         "sudo --preserve-env=SEMAPHORE_API_TOKEN. Nothing was changed.") from None


def check_access(client, user, found):
    """Stop before any change unless this login may change the project's templates."""
    if user.get("admin"):
        return
    role = client.call("GET", f"{found['base']}/role") or {}
    if not (role.get("permissions") or 0) & CAN_MANAGE_PROJECT_RESOURCES:
        raise SystemExit(f"Semaphore user {user.get('username')!r} may not change the templates of project "
                         f"{found['project']['name']!r} (project role: {role.get('role') or 'none'}). Use the "
                         "login or API token of a Semaphore administrator, or of the project's owner or a "
                         "manager. Nothing was changed.")


def exactly_one(items, what, hint):
    if len(items) != 1:
        found = ", ".join(str(item["id"]) for item in items) or "none"
        raise SystemExit(f"Expected one {what}, found {len(items)} (IDs: {found}). {hint} Nothing was changed.")
    return items[0]


def resolve(client, project_name, lab_dir, project_id=None, user=None):
    """Find the seeded project and its lab folder objects by what they are, not only by name."""
    projects = client.call("GET", "/projects") or []
    matches = ([p for p in projects if p["id"] == project_id] if project_id
               else [p for p in projects if p.get("name") == project_name])
    if not matches and not project_id and project_name == PROJECT_NAME:
        # A controller seeded by an earlier release still has that release's name for it.
        matches = [p for p in projects if p.get("name") in FORMER_NAMES[PROJECT_NAME]]
    if matches:
        hint = "Pass --project-id with the ID of the seeded one."
    elif (user or {}).get("admin"):
        # An administrator sees every project, so this one was renamed or deleted.
        hint = (f"No project has ID {project_id}; check --project-id." if project_id else
                f"No project is named {project_name!r}; if you renamed it, pass --project-id with its ID.")
    else:
        hint = ("A login that is not a Semaphore administrator sees only the projects it belongs "
                "to; use the login or API token of an administrator, or of the project's owner or a "
                "manager" + (", and check --project-id." if project_id else
                             ". If you renamed the project, pass --project-id with its ID."))
    project = exactly_one(matches, f"project named {project_name!r}", hint)
    base = f"/project/{project['id']}"
    repository = exactly_one(
        [r for r in client.call("GET", f"{base}/repositories") or []
         if (r.get("git_url") or "").rstrip("/") == lab_dir.rstrip("/")],
        f"repository whose URL is the lab folder {lab_dir}", "Check --lab-dir.")
    inventory = exactly_one(
        [i for i in client.call("GET", f"{base}/inventory") or []
         if reads(i, "inventories/lab.ini", repository["id"])],
        "file inventory inventories/lab.ini in that repository", "Add missing templates by hand.")
    templates = client.call("GET", f"{base}/templates") or []
    replaced = lab_templates(templates, REPLACED_TEMPLATES, repository["id"], inventory["id"])
    return {
        "project": project, "base": base, "repository": repository, "inventory": inventory,
        "environments": client.call("GET", f"{base}/environment") or [],
        "views": client.call("GET", f"{base}/views") or [],
        "templates": templates,
        "triggers": triggers_of(client, base, [t["id"] for t in replaced]),
        "projects": projects,
    }


def read_for_renames(client, found, user):
    """What resolve() found, with what an update also reads to plan its renames.

    These are the project's keys, repositories and inventories and, for a login
    that is a Semaphore administrator, the users: only such a login may list
    them, and another one renames no administrator. It also says whether this
    login may rename the project, and whether an update to the names of today
    was begun and not finished.
    """
    admin, base = bool((user or {}).get("admin")), found["base"]
    role = {} if admin else client.call("GET", f"{base}/role") or {}
    return dict(found, keys=client.call("GET", f"{base}/keys") or [],
                repositories=client.call("GET", f"{base}/repositories") or [],
                inventories=client.call("GET", f"{base}/inventory") or [],
                users=(client.call("GET", "/users") or []) if admin else None,
                may_rename_project=admin or bool((role.get("permissions") or 0) & CAN_UPDATE_PROJECT),
                # The marker file gets its name of today when an update is through.
                unfinished=seeded_marker() not in (None, MARKER))


PLAN_INPUT = ("environments", "views", "templates", "triggers", "project", "projects", "repository", "repositories",
              "inventory", "inventories", "keys", "users", "may_rename_project", "unfinished")


def plan_for(found):
    return update_plan({key: found[key] for key in PLAN_INPUT if key in found},
                       found["repository"]["id"], found["inventory"]["id"])


def read_list(client, path):
    """GET a list of objects; any other answer stops like a refused request."""
    answer = client.call("GET", path)
    if answer is None:
        return []
    if not isinstance(answer, list) or not all(isinstance(item, dict) for item in answer):
        raise SystemExit(f"GET {path} did not answer with a list")
    return answer


def triggers_of(client, base, template_ids):
    """The schedules and integrations that run each template, by template ID.

    Semaphore deletes them with their template. Its project schedule list holds
    only timed schedules, and a template's own schedule list only its commit
    checks, so both are read. A template whose triggers could not be read maps
    to {"error": reason} instead.
    """
    if not template_ids:
        return {}
    try:
        timed = read_list(client, f"{base}/schedules")
        integrations = read_list(client, f"{base}/integrations")
    except SystemExit as error:
        return {template_id: {"error": str(error)} for template_id in template_ids}
    result = {}
    for template_id in template_ids:
        try:
            commit_checks = read_list(client, f"{base}/templates/{template_id}/schedules")
        except SystemExit as error:
            result[template_id] = {"error": str(error)}
            continue
        schedules = {s["id"]: s for s in timed + commit_checks if s.get("template_id") == template_id}
        result[template_id] = {"schedules": list(schedules.values()),
                               "integrations": [i for i in integrations if i.get("template_id") == template_id]}
    return result


def pending_edits(backup_dir):
    """Template edits an earlier update began but could not confirm; each blocks an apply."""
    found = []
    for path in sorted(backup_dir.glob("pending-template-*.json")):
        try:
            name = json.loads(path.read_text()).get("name", "?")
        except (OSError, ValueError):
            name = "?"
        found.append({"name": name, "record": str(path)})
    return found


def save_verified(client, path, before, desired, backup_dir):
    """PUT desired and confirm every kept setting; otherwise put before back and stop.

    A record of the template as it was is written first and removed only once the
    result is confirmed, so an edit that could not be confirmed stops later runs
    until you have checked that template.
    """
    record = backup_dir / f"pending-template-{before['id']}.json"
    with open(os.open(record, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump(before, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    failed = None
    try:
        client.call("PUT", path, desired)
        if kept_settings(client.call("GET", path)) == kept_settings(desired):
            record.unlink()
            return
    except SystemExit as error:
        failed = error
    try:
        client.call("PUT", path, before)
        restored = kept_settings(client.call("GET", path)) == kept_settings(before)
    except SystemExit:
        restored = False
    if restored:
        record.unlink()
        state = "its settings were put back"
    else:
        state = f"compare it in the UI with {record}, which holds it as it was, then delete that file"
    raise SystemExit(f"Semaphore did not save template {desired['name']!r} as intended"
                     + (f" ({failed})" if failed else "") + f"; {state}. Stopped there; run the update again "
                     "once the cause is fixed.")


def seeded_vaults(client, base, found):
    """The vault passwords that every seeded template shares, for the templates an update adds.

    Stage 4's per-target sudo option adds a vault password to every template.
    Returns (vaults, note): vaults is empty when the seeded templates use none or
    differ, and note says what a person should check then.
    """
    names = set(VIEW_OF) | set(REPLACED_TEMPLATES)
    shared = set()
    for template in lab_templates(found["templates"], names, found["repository"]["id"], found["inventory"]["id"]):
        # Only GET of one template lists its vaults. A script vault has no key, and a
        # vault's name is its vault ID for ansible-playbook, so both are kept.
        vaults = client.call("GET", f"{base}/templates/{template['id']}").get("vaults") or []
        shared.add(tuple(sorted(((v.get("vault_key_id"), v.get("type") or "password", v.get("script") or "",
                                  v.get("name") or "") for v in vaults), key=repr)))
    if len(shared) == 1 and next(iter(shared)):
        vaults = [{"type": kind, **({"vault_key_id": key} if key is not None else {}),
                   **({"script": script} if script else {}), **({"name": name} if name else {})}
                  for key, kind, script, name in next(iter(shared))]
        return vaults, "The new templates use the same vault password as your seeded templates."
    if any(shared):
        return [], ("Your seeded templates use different vault passwords, so the new templates have none; "
                    "add yours under Ansible options -> Vaults if they need one.")
    return [], None


def removable(plan):
    replaced = plan["replaced"]
    return bool(replaced["templates"] or replaced["views"] or replaced["environments"])


def take_backup(client, base, found, backup_dir, prefix, extra=None):
    """Save every template as it is now, and any extra objects, root-only; returns the path."""
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Names sort by time, and two runs in one second never share one.
    stamp = time.time_ns()
    path = backup_dir / (f"{prefix}-{time.strftime('%Y%m%dT%H%M%S', time.localtime(stamp // 10**9))}"
                         f"-{stamp % 10**9:09d}.json")
    details = [client.call("GET", f"{base}/templates/{t['id']}")
               for t in client.call("GET", f"{base}/templates") or []]
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        json.dump(details if extra is None else {"templates": details, **extra}, handle, indent=2)
    return path


def remove_replaced(client, found, plan, backup_dir, say=print):
    """Delete what the plan lists as replaced, after a backup, checking each object again first.

    A template that a schedule or integration now runs is kept, because Semaphore
    would delete those with it. Returns (backup path or None, the names of what
    was removed).
    """
    for template in plan["in_use"]:
        say(f"Kept template {template['name']!r}: {why_kept(template)}")
    if not removable(plan):
        return None, []
    base = found["base"]
    replaced = plan["replaced"]
    view_ids = {v["id"] for v in replaced["views"]}
    environment_ids = {e["id"] for e in replaced["environments"]}
    triggers = triggers_of(client, base, [t["id"] for t in replaced["templates"] + plan["in_use"]])
    backup = take_backup(client, base, found, backup_dir, "semaphore-before-removal", {
        "views": [v for v in client.call("GET", f"{base}/views") or [] if v["id"] in view_ids],
        "environments": [e for e in client.call("GET", f"{base}/environment") or [] if e["id"] in environment_ids],
        # What runs the replaced templates. Their templates are kept, and these with them.
        "schedules": [s for runs in triggers.values() for s in runs.get("schedules", [])],
        "integrations": [i for runs in triggers.values() for i in runs.get("integrations", [])],
    })
    say(f"Templates, tab, variable group, schedules and integrations as they were before: {backup}")
    removed = []
    repository_id, inventory_id = found["repository"]["id"], found["inventory"]["id"]
    for template in replaced["templates"]:
        current = client.call("GET", f"{base}/templates/{template['id']}")
        if (current.get("name") != template["name"] or current.get("repository_id") != repository_id
                or current.get("inventory_id") != inventory_id):
            say(f"Kept template {template['name']!r}: it changed since the plan")
            continue
        runs = triggers_of(client, base, [template["id"]])[template["id"]]
        if triggered(runs):
            say(f"Kept template {template['name']!r}: {why_kept(dict(template, **trigger_names(runs)))}")
            continue
        client.call("DELETE", f"{base}/templates/{template['id']}")
        removed.append(f"template {template['name']!r}")
        say(f"Removed template {template['name']!r} and its task history")
    remaining = [client.call("GET", f"{base}/templates/{t['id']}")
                 for t in client.call("GET", f"{base}/templates") or []]
    for view in replaced["views"]:
        if any(t.get("view_id") == view["id"] for t in remaining):
            say(f"Kept tab {view['title']!r}: other templates are on it")
            continue
        client.call("DELETE", f"{base}/views/{view['id']}")
        removed.append(f"tab {view['title']!r}")
        say(f"Removed tab {view['title']!r}")
    current = {e["id"]: e for e in client.call("GET", f"{base}/environment") or []}
    for environment in replaced["environments"]:
        if any(environment["id"] in environments_of(t) for t in remaining):
            say(f"Kept variable group {environment['name']!r}: other templates use it")
            continue
        if environment["id"] not in current or edited(current[environment["id"]]):
            say(f"Kept variable group {environment['name']!r}: it changed since the plan")
            continue
        client.call("DELETE", f"{base}/environment/{environment['id']}")
        removed.append(f"variable group {environment['name']!r}")
        say(f"Removed variable group {environment['name']!r}")
    return backup, removed


# Where each kind of object is read and saved, below the project's own path, and what
# besides its name has to be the same after a rename.
RENAMED = {
    "project": ("", "name", ("alert", "max_parallel_tasks")),
    "repository": ("/repositories/{id}", "name", ("git_url", "git_branch", "ssh_key_id")),
    "inventory": ("/inventory/{id}", "name", ("type", "inventory", "repository_id", "ssh_key_id", "become_key_id")),
    "key": ("/keys/{id}", "name", ("type",)),
    "variable group": ("/environment/{id}", "name", ("json", "env")),
    "tab": ("/views/{id}", "title", ("position",)),
    "administrator": ("/users/{id}", "name", ("username", "email", "admin")),
}


def rename_path(base, rename):
    path = RENAMED[rename["what"]][0].format(id=rename["id"])
    return path if rename["what"] == "administrator" else base + path


def rename_body(what, current, new):
    """What to save so that one object gets its new name and nothing else changes."""
    if what == "key":
        # Without override_secret Semaphore keeps the secret it holds.
        return dict(current, name=new, override_secret=False)
    if what == "variable group":
        # A group's secrets are saved as a list of changes; this makes none.
        return dict(current, name=new, secrets=[])
    return dict(current, **{RENAMED[what][1]: new})


def secret_names(item):
    return sorted(str(secret.get("name")) for secret in item.get("secrets") or [])


def apply_renames(client, found, plan, backup_dir, say=print):
    """Give the seeded objects that still have an earlier release's name their name of today.

    Each object is read again first and renamed only while it has the name the
    plan saw. What it was is saved, root-only, before the first change, and after
    each one the object is read back: a rename that changed anything else stops
    the update there. Returns the path of that record, if one was written.
    """
    renames = plan.get("renames") or []
    if not renames:
        return None
    base = found["base"]
    before = [{"what": rename["what"], "object": client.call("GET", rename_path(base, rename))} for rename in renames]
    backup = take_backup(client, base, found, backup_dir, "semaphore-before-renames", {"renamed": before})
    say(f"The renamed objects and every template as they were before: {backup}")
    for rename in renames:
        what, path = rename["what"], rename_path(base, rename)
        field, kept = RENAMED[what][1:]
        current = client.call("GET", path)
        if current.get(field) != rename["from"]:
            say(f"Kept the {what} {current.get(field)!r}: its name changed since the plan")
            continue
        client.call("PUT", path, rename_body(what, current, rename["to"]))
        after = client.call("GET", path)
        same = (all(after.get(key) == current.get(key) for key in kept)
                and secret_names(after) == secret_names(current))
        if after.get(field) != rename["to"] or not same:
            raise SystemExit(f"Semaphore did not rename the {what} {rename['from']!r} to {rename['to']!r} and leave "
                             f"the rest as it was; compare it in the UI with {backup}. Stopped there; run the "
                             "update again once the cause is fixed.")
        say(f"Renamed the {what} {rename['from']!r} to {rename['to']!r}")
    return backup


def repoint_templates(client, found, plan, backup_dir, say=print, lab_dir=None):
    """Point the seeded templates at the playbooks' new paths. Returns the names of those it changed.

    Call it once the lab folder holds the playbooks at their new paths: until
    then the earlier paths are the ones that exist. With lab_dir, a template is
    left on its earlier path while the folder lacks the new one. A template
    whose playbook you changed meanwhile is left alone.
    """
    todo, done = plan.get("repoint") or [], []
    if not todo:
        return done
    base = found["base"]
    backup = take_backup(client, base, found, backup_dir, "semaphore-templates")
    say(f"Templates as they were before their playbook paths changed: {backup}")
    for item in todo:
        if lab_dir is not None and not (Path(lab_dir) / item["to"]).is_file():
            say(f"Left {item['name']!r} on {item['from']}: the lab folder has no {item['to']} yet. Update its "
                "files with controller/update-controller.sh, which then changes the path.")
            continue
        path = f"{base}/templates/{item['id']}"
        before = client.call("GET", path)
        if before.get("playbook") != item["from"]:
            say(f"Kept the playbook you gave {item['name']!r} meanwhile")
            continue
        save_verified(client, path, before, dict(before, playbook=item["to"]), backup_dir)
        done.append(item["name"])
    return done


def rename_marker():
    """Give the marker file of a controller seeded by an earlier release its name of today."""
    current = seeded_marker()
    if current is not None and current != MARKER:
        current.rename(MARKER)


def apply_update(client, found, plan, backup_dir, say=print):
    """Rename and add what the plan lists. Returns the path of the template backup, if one was taken.

    It removes nothing and changes no playbook path; remove_replaced() and
    repoint_templates() do that, once the lab folder holds the playbooks the
    templates of this release run.
    """
    if plan["ambiguous"]:
        raise SystemExit("The update needs one of each, and there are several: " + "; ".join(plan["ambiguous"])
                         + ". Rename or remove the extra ones, or give an extra inventory another path, then run "
                         "again. Nothing was changed.")
    if plan.get("taken"):
        raise SystemExit("A name this release gives a seeded object is in use: " + "; ".join(plan["taken"])
                         + ". Rename or remove yours, then run again. Nothing was changed.")
    pending = pending_edits(backup_dir)
    if pending:
        raise SystemExit("An earlier update could not confirm its edit of " + ", ".join(
            f"{item['name']!r} (see {item['record']})" for item in pending)
            + ". Check that template in the UI, delete the record, and run again. Nothing was changed.")
    base, project_id = found["base"], found["project"]["id"]
    # Read the vault passwords for the new templates first, so a failure changes nothing.
    vaults, note = seeded_vaults(client, base, found) if plan["templates"] else ([], None)
    if note:
        say(note)
    environments, views = found["environments"], found["views"]
    view_of = assignments(update_views(views) + PROD_VIEWS)
    renamed = apply_renames(client, found, plan, backup_dir, say)
    for item in plan.get("positions") or []:
        path = f"{base}/views/{item['id']}"
        current = client.call("GET", path)
        if (current.get("position") or 0) != item["from"]:
            say(f"Kept the place you gave the tab {current.get('title')!r} meanwhile")
            continue
        client.call("PUT", path, dict(current, position=item["to"]))
    if renamed or plan.get("positions"):
        # The lists below are keyed by name and place, so read them as they are now.
        environments = client.call("GET", f"{base}/environment") or []
        views = client.call("GET", f"{base}/views") or []
    backup = None
    if plan["tabs"] or plan.get("moves") or plan.get("limits"):
        # Semaphore rewrites a template's variable-group links when it saves one; keep
        # every template as it was, root-only, before changing any of them.
        backup = take_backup(client, base, found, backup_dir, "semaphore-templates")
        say(f"Templates as they were before: {backup}")

    ids = {"repository": found["repository"]["id"], "inventory": found["inventory"]["id"],
           "environments": {env["name"]: env["id"] for env in environments},
           "views": {view["title"]: view["id"] for view in views}}
    bodies = environment_payloads(project_id, {**VARIABLE_GROUPS, **PROD_VARIABLE_GROUPS})
    for name in plan["environments"]:
        ids["environments"][name] = client.call("POST", f"{base}/environment", bodies[name])["id"]
    position = first_free_position(views)
    for title in plan["views"]:
        body = {"project_id": project_id, "title": title, "position": position}
        ids["views"][title] = client.call("POST", f"{base}/views", body)["id"]
        position += 1
    prod = next((i["id"] for i in found.get("inventories") or []
                 if reads(i, PROD_INVENTORY, ids["repository"])), None)
    for lesson in LESSONS + PROD_LESSONS:
        if lesson[0] in plan["templates"]:
            inventory = prod if lesson in PROD_LESSONS else ids["inventory"]
            client.call("POST", f"{base}/templates",
                        template_payload(project_id, dict(ids, inventory=inventory), lesson, vaults, view_of))
    for tab in plan["tabs"]:
        path = f"{base}/templates/{tab['id']}"
        before = client.call("GET", path)
        if before.get("view_id"):
            say(f"Kept the tab you gave {tab['name']!r} meanwhile")
            continue
        save_verified(client, path, before, dict(before, view_id=ids["views"][view_of[tab["name"]]]), backup_dir)
    for move in plan.get("moves") or []:
        path = f"{base}/templates/{move['id']}"
        before = client.call("GET", path)
        if before.get("view_id") != move["view_id"]:
            say(f"Kept the tab you gave {move['name']!r} meanwhile")
            continue
        save_verified(client, path, before, dict(before, view_id=ids["views"][move["to"]]), backup_dir)
    for item in plan.get("limits") or []:
        path = f"{base}/templates/{item['id']}"
        before = client.call("GET", path)
        if before.get("name") != item["name"] or not has_former_options(before):
            say(f"Kept the Ansible options you gave {item['name']!r} meanwhile")
            continue
        after = dict(before, task_params=item["to"])
        if before.get("description") == seeded_description(FORMER_OPTIONS[item["name"]]):
            after["description"] = seeded_description(item["to"])
        save_verified(client, path, before, after, backup_dir)
    return backup


def update(client, args, user):
    """--update for seed-semaphore.py itself; update-controller.py calls the parts directly."""
    found = resolve(client, args.project_name, args.lab_dir, getattr(args, "project_id", None), user)
    check_access(client, user, found)
    found = read_for_renames(client, found, user)
    plan = plan_for(found)
    result = {"project": {"name": found["project"]["name"], "id": found["project"]["id"]},
              "planned" if args.plan else "done": plan}
    if not args.plan:
        notes = []
        backup = apply_update(client, found, plan, BACKUP_DIR, say=notes.append)
        if backup:
            result["template_backup"] = str(backup)
        if any(rename["what"] == "project" for rename in plan["renames"]):
            result["project"]["name"] = client.call("GET", f"/project/{found['project']['id']}")["name"]
        # This command does not write the lab folder's files, so only paths that exist are named.
        repointed = repoint_templates(client, found, plan, BACKUP_DIR, say=notes.append, lab_dir=args.lab_dir)
        if len(repointed) == len(plan["repoint"]):
            rename_marker()
        if args.remove_replaced:
            removal_backup, removed = remove_replaced(client, found, plan, BACKUP_DIR, say=notes.append)
            result["removed"] = removed
            if removal_backup:
                result["removal_backup"] = str(removal_backup)
        result["notes"] = plan["notes"] + [note for note in notes
                                           if not note.startswith(("Templates", "Removed", "The renamed"))]
    print(json.dumps(result, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab-dir", type=lab_dir_path, required=True)
    parser.add_argument("--key-file", type=Path, help="private automation key, root-only (seeding only)")
    parser.add_argument("--known-hosts", type=Path, help="Semaphore's known_hosts file (seeding only)")
    parser.add_argument("--project-name", default=PROJECT_NAME)
    parser.add_argument("--ssh-login", default="svc_ansible")
    parser.add_argument("--admin-login", default=ADMIN_LOGIN)
    parser.add_argument("--update", action="store_true", help="add what this release seeds to a seeded project")
    parser.add_argument("--plan", action="store_true", help="with --update, only show what would change")
    parser.add_argument("--project-id", type=int, help="with --update, the seeded project's ID when names repeat")
    parser.add_argument("--remove-replaced", action="store_true",
                        help="with --update, delete the seeded objects this release replaces, "
                             "including the old templates' task history; a template that a schedule "
                             "or integration runs is kept")
    args = parser.parse_args()

    if args.update:
        if seeded_marker() is None:
            raise SystemExit("This controller was not seeded by the installer; there is no project to update")
        client = Client(API, os.environ.get("SEMAPHORE_API_TOKEN") or None)
        wait_ready(client)
        user = log_in(client, args.admin_login, ask=True)
        update(client, args, user)
        return 0
    if args.plan or args.remove_replaced:
        raise SystemExit("--plan and --remove-replaced apply only to --update")
    if args.key_file is None or args.known_hosts is None:
        raise SystemExit("Seeding needs --key-file and --known-hosts")

    if seeded_marker() is not None:
        raise SystemExit("The guide's project is already seeded; manage further changes in the UI")
    for required in (args.key_file, args.known_hosts, Path(args.lab_dir) / "inventories" / "lab.ini"):
        if not required.is_file():
            raise SystemExit(f"Missing required file: {required}")
    private_key = args.key_file.read_text()
    if "PRIVATE KEY-----" not in private_key:
        raise SystemExit("The key file does not look like an OpenSSH private key")

    client = Client(API, os.environ.get("SEMAPHORE_API_TOKEN") or None)
    wait_ready(client)
    user = log_in(client, args.admin_login, ask=True)
    if not user.get("admin"):
        raise SystemExit(f"Semaphore user {user.get('username')!r} is not an administrator; seeding needs "
                         "the login or API token of one. Nothing was changed.")

    existing = client.call("GET", "/projects") or []
    if any(project.get("name") == args.project_name for project in existing):
        raise SystemExit("A project with that name already exists; refusing to duplicate it")
    project = client.call("POST", "/projects", {"name": args.project_name, "max_parallel_tasks": 1, "alert": False})
    project_id = project["id"]

    keys = client.call("GET", f"/project/{project_id}/keys") or []
    none_keys = [key["id"] for key in keys if key.get("type") == "none"]
    if not none_keys:
        none_keys = [client.call("POST", f"/project/{project_id}/keys",
                                 {"project_id": project_id, "name": "None", "type": "none"})["id"]]
    ids = {"none_key": none_keys[0]}

    ids["ssh_key"] = client.call("POST", f"/project/{project_id}/keys", {
        "project_id": project_id, "name": SSH_KEY_NAME, "type": "ssh",
        "ssh": {"login": args.ssh_login, "passphrase": "", "private_key": private_key},
    })["id"]
    ids["repository"] = client.call("POST", f"/project/{project_id}/repositories",
                                    repository_payload(project_id, ids, args.lab_dir))["id"]
    ids["environments"] = {}
    for name, body in environment_payloads(project_id).items():
        ids["environments"][name] = client.call("POST", f"/project/{project_id}/environment", body)["id"]
    ids["views"] = {}
    for title, body in view_payloads(project_id).items():
        ids["views"][title] = client.call("POST", f"/project/{project_id}/views", body)["id"]
    ids["inventory"] = client.call("POST", f"/project/{project_id}/inventory", inventory_payload(project_id, ids))["id"]
    templates = {}
    for lesson in LESSONS:
        body = template_payload(project_id, ids, lesson)
        templates[body["name"]] = client.call("POST", f"/project/{project_id}/templates", body)["id"]

    MARKER.touch(mode=0o600, exist_ok=False)
    print(json.dumps({
        "project": {"name": args.project_name, "id": project_id},
        "repository": {"name": REPOSITORY_NAME, "path": args.lab_dir},
        "inventory": {"name": INVENTORY_NAME, "file": str(Path(args.lab_dir) / "inventories" / "lab.ini")},
        "views": list(ids["views"]),
        "templates": templates,
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
