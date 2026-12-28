#!/usr/bin/env python3
"""Preview or apply the guide's Task Templates tabs on an existing controller."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys


sys.dont_write_bytecode = True  # Run with sudo: no root-owned files in the reader's copy of the guide.
spec = importlib.util.spec_from_file_location("seed_semaphore", Path(__file__).with_name("seed-semaphore.py"))
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)

# An old combined STIG tab can still contain useful history and scheduled jobs.
ORDER = [title for title, _ in seed.VIEWS]
ORDER.insert(ORDER.index("Examples"), "STIG")
PREVIOUS = seed.assignments(seed.PREVIOUS_VIEWS)
PATHS = {name: playbook for name, playbook, *_ in seed.LESSONS}
PATHS.update({name: "playbooks/stig/apply.yml" if "apply" in name else "playbooks/stig/audit.yml"
              for name in seed.REPLACED_TEMPLATES})


def plan(found):
    """Only use known templates in the seeded repository and inventory, on their original tabs."""
    views = {v["id"]: v for v in found["views"]}
    candidates = seed.lab_templates(found["templates"], PATHS, found["repository"]["id"], found["inventory"]["id"])
    names = [t["name"] for t in candidates]
    moves, required, managed = [], set(), set()
    for template in candidates:
        name, path = template["name"], template.get("playbook")
        if names.count(name) != 1:
            raise SystemExit(f"Several templates named {name!r} use this repository and inventory.")
        if template.get("app") != "ansible" or seed.MOVED_PLAYBOOKS.get(path, path) != PATHS[name]:
            continue
        current_id = template.get("view_id")
        if current_id and current_id not in views:
            raise SystemExit("A template refers to a missing tab. Refresh the project first.")
        current = views[current_id]["title"] if current_id else None
        target = seed.VIEW_OF.get(name, "STIG")
        allowed = {target, PREVIOUS.get(name), None}
        if name in seed.FORMER_TAB_OF or PREVIOUS.get(name) == seed.BASELINE_TAB:
            allowed.add("Lessons")
        if current not in allowed:
            continue  # The operator has already chosen another tab.
        required.add(target)
        managed.add(template["id"])
        if current != target:
            moves.append({"id": template["id"], "name": name, "playbook": path,
                          "view_id": current_id, "from": current, "to": target})
    if not managed:
        raise SystemExit("No guide templates on their original tabs in this project.")

    # Keep tab IDs and bookmarks. A shared or customized tab must be reviewed by hand.
    aliases = {"Lessons": "Baseline", "Operations": "Reboot"}
    existing = {}
    for view in views.values():
        title = view["title"]
        target = aliases.get(title, title)
        if target not in required:
            continue
        members = [t for t in found["templates"] if t.get("view_id") == view["id"]]
        if title in aliases and not any(t["id"] in managed for t in members):
            continue
        if (target in existing or view.get("type") or view.get("filter") or view.get("hidden")
                or any(t["id"] not in managed for t in members)):
            raise SystemExit(f"Review the duplicate, customized or shared tab {title!r} before organizing.")
        existing[target] = view

    # Reuse only the guide's positions. Keep All and operator tabs at their exact positions,
    # including on older installations where the first guide tab tied with All at zero.
    fixed = {v["position"] for v in views.values() if v not in existing.values()}
    slots = sorted({v["position"] for v in existing.values()} - fixed)
    last = max(fixed.union(slots, {0}))
    slots.extend(range(last + 1, last + 1 + len(required) - len(slots)))
    tabs = []
    for title, position in zip((name for name in ORDER if name in required), slots):
        old = existing.get(title)
        if not old or (old["title"], old["position"]) != (title, position):
            tabs.append({"id": old and old["id"], "from": old and old["title"], "title": title,
                         "position": position})
    # Renaming an existing tab already carries its members along.
    moves = [move for move in moves if move["to"] not in existing
             or existing[move["to"]]["id"] != move["view_id"]]
    return {"tabs": tabs, "moves": sorted(moves, key=lambda move: move["id"])}


def apply(client, found, changes, backup_dir):
    """Save the layout, then verify each edit. Re-running completes an interrupted change."""
    if not any(changes.values()):
        return
    if seed.pending_edits(backup_dir):
        raise SystemExit(f"Review the unconfirmed template edits in {backup_dir} first.")
    base = found["base"]
    views = {v["id"]: v for v in found["views"]}
    backup = seed.take_backup(client, base, found, backup_dir, "semaphore-tabs",
                              {"project_id": found["project"]["id"], "views": found["views"]})
    print(f"Saved the original tabs and templates in {backup}", flush=True)
    fresh = dict(found, views=client.call("GET", base + "/views") or [],
                 templates=client.call("GET", base + "/templates") or [])
    if views != {v["id"]: v for v in fresh["views"]} or plan(fresh) != changes:
        raise SystemExit("The project changed during backup. Review a new plan.")
    # Assign templates before renaming their old tabs. An interrupted move can
    # then be recognized on a retry, without treating a custom assignment as old.
    ids = {v["title"]: v["id"] for v in views.values()}
    for tab in changes["tabs"]:
        number = tab["id"]
        if number is None:
            body = {"title": tab["title"], "position": tab["position"], "project_id": found["project"]["id"]}
            number = client.call("POST", base + "/views", body)["id"]
            verify_tab(client, base, number, body, backup)
        ids[tab["title"]] = number

    for move in changes["moves"]:
        path = f"{base}/templates/{move['id']}"
        before = client.call("GET", path)
        if (any(before.get(k) != move[k] for k in ("id", "name", "playbook", "view_id"))
                or before.get("app") != "ansible" or before.get("repository_id") != found["repository"]["id"]
                or before.get("inventory_id") != found["inventory"]["id"]):
            raise SystemExit("A template changed during this run. Review a new plan.")
        seed.save_verified(client, path, before, dict(before, view_id=ids[move["to"]]), backup_dir)

    for tab in changes["tabs"]:
        number = tab["id"]
        if number is None:
            continue
        path = f"{base}/views/{number}"
        if client.call("GET", path) != views[number]:
            raise SystemExit("A tab changed during this run. Review a new plan.")
        body = dict(views[number], title=tab["title"], position=tab["position"])
        client.call("PUT", path, body)
        verify_tab(client, base, number, body, backup)


def verify_tab(client, base, number, body, backup):
    after = client.call("GET", f"{base}/views/{number}")
    if any(after.get(k) != value for k, value in body.items()):
        raise SystemExit(f"Could not confirm tab {body['title']!r}. Check {backup}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="show the changes without applying them (default)")
    mode.add_argument("--apply", action="store_true", help="back up and organize existing templates")
    parser.add_argument("--project-id", type=int)
    parser.add_argument("--lab-dir", type=seed.lab_dir_path, default="/opt/ansible-lab")
    args = parser.parse_args()
    if not seed.seeded_marker():
        raise SystemExit("The guide's seed marker was not found on this controller.")
    if args.project_id is not None and args.project_id < 1:
        parser.error("use a positive project ID")
    client = seed.Client(seed.API, os.environ.get("SEMAPHORE_API_TOKEN") or None)
    user = seed.log_in(client, seed.ADMIN_LOGIN, ask=True)
    found = seed.resolve(client, seed.PROJECT_NAME, args.lab_dir, args.project_id, user)
    seed.check_access(client, user, found)
    changes = plan(found)
    print(json.dumps({"project": found["project"]["name"], "id": found["project"]["id"], **changes},
                     indent=2, ensure_ascii=False))
    if not any(changes.values()):
        print("No tab changes needed.")
    elif args.apply:
        apply(client, found, changes, seed.BACKUP_DIR)
        after = seed.resolve(client, seed.PROJECT_NAME, args.lab_dir, found["project"]["id"], user)
        if any(plan(after).values()):
            raise SystemExit("Tab changes are incomplete. Review a new plan.")
        print("Verified the Task Templates tabs.")


if __name__ == "__main__":
    main()
