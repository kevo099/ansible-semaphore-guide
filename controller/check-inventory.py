#!/usr/bin/env python3
"""Check the saved Ping selection as Semaphore without connecting to targets."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PING = "playbooks/baseline/ping.yml"
INVENTORY = "inventories/lab.ini"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class SelectionError(Exception):
    pass


def one(items, reason):
    if len(items) != 1:
        raise SelectionError(reason)
    return items[0]


def ping_settings(client, project_id, lab):
    base = f"/project/{project_id}"
    templates = client.call("GET", base + "/templates") or []
    template = one([t for t in templates if t.get("name") == "Ping"],
                   "Expected one Ping template. Check its name and project.")
    inventory = client.call("GET", base + "/inventory/" + str(int(template["inventory_id"])))
    if inventory.get("type") != "file":
        raise SelectionError("Ping uses a separate inventory. Choose the File inventory linked to the lab folder.")
    repos = client.call("GET", base + "/repositories") or []
    paths = {r["id"]: r.get("git_url", "").rstrip("/") for r in repos}
    repo = template.get("repository_id")
    if paths.get(inventory.get("repository_id") or repo) != str(lab) or inventory.get("inventory") != INVENTORY:
        raise SelectionError("Ping reads another inventory path or repository. Check Inventory file and --lab-dir.")
    if (paths.get(repo) != str(lab) or template.get("playbook") not in (PING, "playbooks/ping.yml")
            or template.get("working_dir") or template.get("app") != "ansible"):
        raise SelectionError("Ping uses another playbook or repository. Check selection on the actual runner.")
    linked = set(template.get("environment_ids") or [])
    if template.get("environment_id"):
        linked.add(template["environment_id"])
    if linked:
        groups = client.call("GET", base + "/environment") or []
        active = [group for group in groups if group["id"] in linked]
        if len(active) != len(linked):
            raise SelectionError("Cannot check all Ping variable groups.")
        for group in active:
            extra = json.loads(group.get("json") or "{}") or {}
            env = json.loads(group.get("env") or "{}") or {}
            if (any(key in extra for key in ("ansible_host", "ansible_ssh_host", "ansible_port",
                                             "ansible_ssh_port", "ansible_connection", "ansible_ssh_common_args"))
                    or any(key.startswith("ANSIBLE_") for key in env)):
                raise SelectionError("Ping has connection or Ansible configuration overrides. Review its variable groups.")
    params = template.get("task_params") or {}
    args = template.get("arguments") or []
    if isinstance(args, str):
        args = json.loads(args) or []
    limits = params.get("limit") or []
    if args:
        if limits and any(a in ("-l", "--limit") or a.startswith("--limit=") for a in args):
            raise SelectionError("Ping has two limits. Keep one in the template Limit field.")
        raise SelectionError("Ping has custom CLI arguments. Review them and use the template Limit field.")
    if not isinstance(limits, list) or not limits or any(not NAME.fullmatch(item) for item in limits):
        raise SelectionError("Check the Ping Limit. Automatic checking supports plain host or group names.")
    if params.get("allow_override_limit") or template.get("allow_override_args_in_task"):
        print("Launch overrides enabled. Checking the saved defaults only.")
    print(f"Ping template {int(template['id'])}, inventory {int(template['inventory_id'])}, Limit {','.join(limits)}")
    return template["playbook"], ",".join(limits)


def settings(lab, project_id):
    spec = importlib.util.spec_from_file_location("seeder", Path(__file__).with_name("seed-semaphore.py"))
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    client = seed.Client(seed.API, os.environ.get("SEMAPHORE_API_TOKEN") or None)
    try:
        seed.log_in(client, seed.ADMIN_LOGIN)
    except (SystemExit, OSError):
        if project_id is not None or client.token:
            raise SelectionError("Could not verify the requested Semaphore project or API token. Check access.") from None
        print("Local check only. Semaphore login unavailable. Verify the template in the UI or use SEMAPHORE_API_TOKEN.")
        return PING, "lab"
    try:
        if not project_id:
            projects = client.call("GET", "/projects") or []
            names = (seed.PROJECT_NAME, *seed.FORMER_NAMES[seed.PROJECT_NAME])
            project_id = one([p for p in projects if p.get("name") in names],
                             "Choose the seeded project with --project-id.")["id"]
        return ping_settings(client, int(project_id), lab)
    except (OSError, SystemExit) as exc:
        raise SelectionError("Cannot inspect Ping. Check project permissions and the template inventory.") from exc
    finally:
        if not client.token:
            try:
                client.call("POST", "/auth/logout")
            except (OSError, SystemExit):
                pass


def service_cli(lab, program, *args):
    path = "/opt/ansible-venv/bin"
    cmd = ["runuser", "-u", "semaphore", "--", "env", "-i", "HOME=/var/lib/semaphore",
           f"PATH={path}:/usr/local/bin:/usr/bin:/bin", "LC_ALL=C.UTF-8", "ANSIBLE_NOCOLOR=1",
           "ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED=True", "ANSIBLE_HOST_PATTERN_MISMATCH=error",
           f"{path}/{program}", "-i", INVENTORY, *args]
    return subprocess.run(cmd, cwd=lab, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"})


def selected(output):
    # Only the two reviewed, single-play Ping paths are accepted.
    sections = list(re.finditer(r"^\s*hosts \((\d+)\):[ \t]*$", output, re.M))
    match = one(sections, "Could not identify the playbook's selected host list.")
    hosts = {line.strip() for line in output[match.end():].splitlines() if line.strip()}
    if len(hosts) != int(match[1]) or any(not NAME.fullmatch(h) for h in hosts):
        raise SelectionError("Could not verify every alias in the playbook host list.")
    return hosts


def connection_conflict(values, name, address):
    return (str(values.get("ansible_host", name)) != address
            or str(values.get("ansible_ssh_host", address)) != address
            or any(str(values.get(key, 22)) != "22" for key in ("ansible_port", "ansible_ssh_port"))
            or values.get("ansible_connection", "ssh") not in ("ssh", "smart"))


def check(lab, playbook, limit, expected, cli=service_cli):
    def listing(pattern):
        result = cli(lab, "ansible-playbook", playbook, "--limit", pattern, "--list-hosts")
        if result.returncode:
            raise SelectionError("Ping selection failed. Check service permissions, inventory syntax and the Limit.")
        return selected(result.stdout)

    members = listing("lab")
    hosts = members if limit == "lab" else listing(limit)
    data = cli(lab, "ansible-inventory", "--playbook-dir", str(Path(playbook).parent), "--list")
    if data.returncode and not any(word in data.stderr.lower() for word in ("decrypt", "vault")):
        raise SelectionError("Semaphore cannot read the inventory variables. Check permissions and YAML.")
    # Ansible omits aliases without variables from _meta.hostvars.
    inventory = {} if data.returncode else json.loads(data.stdout)
    listed = {name for key, group in inventory.items() if key != "_meta" for name in group.get("hosts", [])}
    variables = None if data.returncode else inventory["_meta"]["hostvars"]
    if variables is None:
        print("Encrypted variables. Destinations unverified. Check with the job's Vault before connecting.")
    print(f"Ping selects {len(hosts)} of {len(members)} lab hosts. No connections made.")
    if listed - members:
        print(f"{len(listed - members)} inventory host(s) outside lab. Review [lab:children] if unexpected.")
    failed = not hosts
    for name, address in expected or [(n, None) for n in sorted(members)]:
        if name not in members:
            reason = ("missing from inventory" if variables is not None and name not in listed
                      else "outside lab, check [lab:children]")
        elif name not in hosts:
            reason = "excluded by the Ping Limit"
        else:
            reason = "selected"
            if variables is not None:
                values = variables.get(name, {})
                if connection_conflict(values, name, address or str(values.get("ansible_host", name))):
                    reason = "connection conflict, check host_vars and group_vars"
        print(f"{name} — {reason}")
        failed |= reason != "selected"
    if failed:
        raise SelectionError("Ping would miss an intended target or use different connection settings.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab-dir", type=Path, default=Path("/opt/ansible-lab"))
    parser.add_argument("--expect", action="append", default=[], metavar="ALIAS[=ADDRESS]")
    parser.add_argument("--project-id", type=int)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run with sudo on the controller.")
    if args.project_id is not None and args.project_id <= 0:
        parser.error("Use a positive project ID.")
    expected = []
    for item in args.expect:
        name, _, address = item.partition("=")
        if not NAME.fullmatch(name) or (address and not re.fullmatch(r"[A-Za-z0-9:][A-Za-z0-9.:-]*", address)):
            parser.error("Use --expect ALIAS or --expect ALIAS=ADDRESS.")
        expected.append((name, address or None))
    lab = args.lab_dir.absolute()
    try:
        check(lab, *settings(lab, args.project_id), expected)
    except SelectionError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, AttributeError):
        raise SystemExit("Cannot verify the Ping selection. Check the controller, template and inventory.") from None


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    main()
