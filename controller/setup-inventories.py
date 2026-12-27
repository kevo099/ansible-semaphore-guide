#!/usr/bin/env python3
"""Set up Lab, Prod, All and Ping by inventory on a guide-seeded controller."""

import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import pwd
import shlex
import subprocess
import sys


sys.dont_write_bytecode = True  # Run with sudo: no root-owned files in the reader's copy of the guide.
spec = importlib.util.spec_from_file_location("seed_semaphore", Path(__file__).with_name("seed-semaphore.py"))
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)

PATHS = {"Lab": "inventories/lab.ini", "Prod": "inventories/prod.ini", "All": "inventories/all"}
NAME = "Ping by inventory"
PLAY = "playbooks/site/inventory-ping.yml"
DEFAULT_LAB = "/opt/ansible-lab"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def matches(rows, name, repository, field, path):
    """A name or a path already in use must refer to one compatible object."""
    found = [r for r in rows if r.get("name", "").strip().casefold() == name.casefold()
             or (r.get("repository_id") == repository and os.path.normpath(r.get(field) or "") == path)]
    require(len(found) <= 1, f"Several entries match {name} or {path}. Resolve the duplicates first.")
    return found[0] if found else None


def check_ping(template, inventory, environment):
    """The existing Ping by inventory. A vault password may be there: it only lets Ansible read the machines' variables."""
    params = template.get("task_params") or {}
    options = {key: value for key, value in params.items() if value}
    unsafe = ("working_dir", "runner_tag", "allow_override_args_in_task", "allow_override_branch_in_task",
              "survey_vars", "autorun", "allow_parallel_tasks", "build_template_id")
    require(template.get("name") == NAME and template.get("app") == "ansible"
            and template.get("repository_id") == inventory["repository_id"]
            and template.get("inventory_id") == inventory["id"]
            and template.get("playbook") == PLAY
            and seed.environments_of(template) == {environment}
            and template.get("arguments") in (None, "", "[]", [])
            and not any(template.get(k) for k in unsafe) and options == {"allow_override_inventory": True},
            f"Review the existing {NAME} template. Its settings differ from the guide.")


def review(client, user, lab_dir, project_id):
    found = seed.resolve(client, seed.PROJECT_NAME, lab_dir, project_id, user)
    seed.check_access(client, user, found)
    project, base = found["project"]["id"], found["base"]
    if not project_id:
        names = (seed.PROJECT_NAME, *seed.FORMER_NAMES[seed.PROJECT_NAME])
        require(sum(p["name"] in names for p in found["projects"]) == 1, "Choose a project with --project-id.")
    jobs = [f"#{t['id']} ({t.get('status')})" for t in seed.read_list(client, base + "/tasks")
            if t.get("status") not in ("success", "error", "stopped", "rejected")]
    require(not jobs, f"Wait for these jobs to finish: {', '.join(jobs[:5])}. One that a restart of Semaphore cut off "
                      "never does: open it under Dashboard -> History and choose Stop.")
    require(not any(s.get("active") for s in seed.read_list(client, base + "/schedules")),
            "Pause active project schedules before setup.")
    lab = found["inventory"]
    repository, key = found["repository"]["id"], lab.get("ssh_key_id")
    require(lab["name"] in ("Lab", seed.INVENTORY_NAME, *seed.FORMER_NAMES[seed.INVENTORY_NAME])
            and not lab.get("runner_tag"), "Review the existing Lab inventory name and runner.")
    keys = seed.read_list(client, base + "/keys")
    require(key and any(k["id"] == key and k.get("type") == "ssh" and not k.get("empty")
                        for k in keys),
            "Select the project's SSH key on the original inventory first.")
    inventories = seed.read_list(client, base + "/inventory")
    found["inventories"] = inventories
    ids = {}
    changes = {}
    for name, path in PATHS.items():
        row = matches(inventories, name, repository, "inventory", path)
        if name == "Lab":
            require(row == lab, "The original inventory changed. Preview again.")
            if lab["name"] != name:
                changes[name] = {"what": "inventory", "id": lab["id"], "from": lab["name"], "to": name}
        else:
            body = dict(name=name, project_id=project, type="file", inventory=path,
                        repository_id=repository, ssh_key_id=key)
            if not row:
                changes[name] = body
                continue
            # Prod jobs may already have their own sudo password. Setup never
            # assigns, replaces or copies it. All is strictly for Ping.
            sudo = row.get("become_key_id")
            if sudo is not None:
                require(name == "Prod" and type(sudo) is int and sudo > 0 and
                        sum(k.get("id") == sudo and k.get("type") == "login_password"
                            and k.get("project_id") == project and not k.get("empty") for k in keys) == 1,
                        f"Review {name}. Its sudo credential differs from the guide.")
            require(all(row.get(k) == v for k, v in body.items()) and not row.get("runner_tag"),
                    f"Review {name}. Its file, repository or credentials differ.")
        ids[name] = row["id"]

    groups = [g for g in found["environments"] if g["name"] in (seed.DEFAULTS, *seed.FORMER_NAMES[seed.DEFAULTS])]
    require(len(groups) == 1, "Expected one Defaults variable group.")
    env_id = groups[0]["id"]
    group = client.call("GET", f"{base}/environment/{env_id}")
    require(not group.get("secrets") and json.loads(group["json"]) == {} and json.loads(group.get("env") or "{}") == {},
            "Review Defaults. The connectivity check needs the original empty variable group.")
    task = matches(found["templates"], NAME, repository, "playbook", PLAY)
    if task:
        check_ping(client.call("GET", f"{base}/templates/{task['id']}"), lab, env_id)
        ids[NAME] = task["id"]
    else:
        vaults, found["note"] = seed.seeded_vaults(client, base, found)  # Stage 4's password per machine, where it is used.
        changes[NAME] = dict(name=NAME, project_id=project, app="ansible", playbook=PLAY, arguments="[]",
                             inventory_id=lab["id"], repository_id=repository, environment_ids=[env_id],
                             task_params={"allow_override_inventory": True}, allow_override_args_in_task=False,
                             description="Read-only access check for the selected inventory.",
                             survey_vars=[], vaults=vaults, view_id=None)
    return found, changes, ids


def files(lab_dir, apply):
    """Only the existing editor runs Ansible and writes to the live tree."""
    lab = Path(lab_dir)
    require(lab.resolve() == lab and lab.is_dir(), "Use the installed lab folder without symlinks.")
    info = lab.stat()
    try:
        editor = pwd.getpwuid(info.st_uid)
    except KeyError:
        raise SystemExit(f"The account that owned {lab} no longer exists. Give the folder to an administrator, then run "
                         f"this again: sudo chown -Rh ADMIN {lab}") from None
    service = pwd.getpwnam("semaphore")
    require(editor.pw_uid not in (0, service.pw_uid) and editor.pw_gid != 0 and info.st_gid == service.pw_gid
            and not info.st_mode & 0o022, "Check the lab editor and the semaphore group on the lab folder.")
    command = [sys.executable, "-I", str(Path(__file__).resolve().with_name("move-target.py")),
               "init", "--with-ping", "--lab-dir", lab_dir]
    if apply:
        command.append("--apply")
    result = subprocess.run(command, user=editor.pw_uid, group=editor.pw_gid, extra_groups=[],
                            env={"PATH": "/usr/bin:/bin", "HOME": editor.pw_dir, "LC_ALL": "C.UTF-8"},
                            cwd="/", stdin=subprocess.DEVNULL)
    require(result.returncode == 0, "The message above says why. Semaphore was unchanged.")
    if apply:
        for path in (*PATHS.values(), PLAY):
            result = subprocess.run(["/usr/bin/test", "-r", str(lab / path)], user=service.pw_uid,
                                    group=service.pw_gid, extra_groups=[], env={}, cwd="/", stdin=subprocess.DEVNULL)
            require(result.returncode == 0, f"Semaphore cannot read {path}. Check file access before retrying.")


def configure(client, user, lab_dir, project_id, apply):
    found, changes, ids = review(client, user, lab_dir, project_id)
    project, base = found["project"], found["base"]
    print(f"Project {project['id']} {project['name']!r}, repository {lab_dir}", flush=True)
    files(lab_dir, apply)
    for name in changes:
        print(f"Rename the original inventory to Lab (ID {ids['Lab']})." if name == "Lab" else f"Create {name}.")
    if found.get("note"):
        print(found["note"])
    if not apply:
        print("Preview only. " + ("Use --apply to set up the files and Semaphore." if changes else
                                   "Semaphore needs no change."))
        return

    # Re-read before writing and after every request. A retry after a lost
    # response can reuse each completed step without replaying any POST.
    expected = dict(found["inventory"])
    def prod_sudo(current):
        return next((i.get("become_key_id") for i in current["inventories"] if i["name"] == "Prod"), None)
    expected_sudo = prod_sudo(found)
    while True:
        current, pending, actual = review(client, user, lab_dir, project["id"])
        require(current["inventory"] == expected and prod_sudo(current) == expected_sudo
                and pending == changes and actual == ids,
                "Semaphore settings changed or a save was not confirmed. Check the project and preview again.")
        if not changes:
            break
        name = next(iter(changes))
        body = changes.pop(name)
        if name == "Lab":
            seed.apply_renames(client, current, {"renames": [body]}, seed.BACKUP_DIR)
            expected["name"] = "Lab"
        else:
            path = "/templates" if name == NAME else "/inventory"
            ids[name] = client.call("POST", base + path, body)["id"]
    print("Verified Lab, Prod, All and Ping by inventory. No jobs launched.")
    # This made the inventory only. Jobs on Prod need two more steps, and each is named until it is done.
    left = []
    # With a password of its own for each machine, in Vault, neither inventory has such a key.
    if current["inventory"].get("become_key_id") and not prod_sudo(current):
        left.append("In Semaphore, under Inventory -> Prod -> Sudo Credentials, choose the key with the sudo password of those "
                    "machines.")
    jobs = {lesson[0] for lesson in seed.PROD_LESSONS}
    if len(seed.lab_templates(current["templates"], jobs, current["repository"]["id"], ids["Prod"])) < len(jobs):
        options = [*([] if lab_dir == DEFAULT_LAB else ["--lab-dir", lab_dir]),
                   *(["--project-id", str(project_id)] if project_id else [])]
        left.append("Add the tab Prod with its jobs: "
                    + shlex.join(["sudo", "bash", "controller/update-controller.sh", "--apply", *options]))
    if left:
        print("Next, for jobs on Prod:", *left, sep="\n  ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="preview changes (default)")
    mode.add_argument("--apply", action="store_true", help="prepare files and configure Semaphore")
    parser.add_argument("--project-id", type=int)
    parser.add_argument("--lab-dir", type=seed.lab_dir_path, default=DEFAULT_LAB)
    args = parser.parse_args()
    if args.project_id is not None and args.project_id < 1:
        parser.error("use a positive project ID")
    require(os.geteuid() == 0, "Run with sudo on the controller.")
    marker = seed.seeded_marker()
    require(marker, "The guide's seed marker was not found on this controller.")
    with marker.open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another inventory setup is running. Retry when it finishes.") from None
        client = seed.Client(seed.API, os.environ.get("SEMAPHORE_API_TOKEN") or None)
        user = seed.log_in(client, seed.ADMIN_LOGIN, ask=True)
        try:
            configure(client, user, args.lab_dir, args.project_id, args.apply)
        finally:
            if not client.token:
                try:
                    client.call("POST", "/auth/logout")
                except (OSError, SystemExit):
                    print("Could not confirm logout.", file=sys.stderr)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except seed.ApiError as exc:
        raise SystemExit(f"Semaphore returned HTTP {exc.status}. Check the project and preview again.") from None
    except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt) as exc:
        raise SystemExit(f"Setup stopped ({type(exc).__name__}). Check the files and project, then preview again.") from None
