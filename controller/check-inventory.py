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
ADDRESS = re.compile(r"[A-Za-z0-9:][A-Za-z0-9.:-]*")
CHILD_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}
KNOWN_HOSTS = "/etc/semaphore/known_hosts"
CONFIG = Path("/etc/semaphore/config.json")
SSH_OVERRIDES = {"ansible_ssh_args", "ansible_ssh_common_args", "ansible_ssh_extra_args",
                 "ansible_ssh_executable", "ansible_host_key_checking", "ansible_ssh_host_key_checking"}


class SelectionError(Exception):
    pass


def one(items, reason):
    if len(items) != 1:
        raise SelectionError(reason)
    return items[0]


def ping_settings(client, project_id, lab, *, preflight=False):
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
                    or (preflight and SSH_OVERRIDES.intersection(extra))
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
    if not isinstance(limits, list) or not limits or any(item == "all" or not NAME.fullmatch(item) for item in limits):
        raise SelectionError("Check the Ping Limit. Automatic checking supports plain host or group names, not all or *.")
    if "lab" in limits and len(set(limits)) > 1:
        raise SelectionError("The Ping Limit names lab and others beside it, which is every machine in lab. "
                             "Keep one or the other.")
    if (params.get("allow_override_limit") or params.get("allow_override_inventory")
            or template.get("allow_override_args_in_task")):
        print("Launch overrides enabled. Checking the saved defaults only.")
    print(f"Ping template {int(template['id'])}, inventory {int(template['inventory_id'])}, Limit {','.join(limits)}")
    return template["playbook"], ",".join(limits)


def settings(lab, project_id, *, preflight=False):
    spec = importlib.util.spec_from_file_location("seeder", Path(__file__).with_name("seed-semaphore.py"))
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    client = seed.Client(seed.API, os.environ.get("SEMAPHORE_API_TOKEN") or None)
    try:
        seed.log_in(client, seed.ADMIN_LOGIN, ask=preflight)
    except (SystemExit, OSError) as error:
        if preflight:
            raise SelectionError("Preflight needs a working Semaphore login. Check access or use "
                                 "SEMAPHORE_API_TOKEN with project read access.") from None
        if project_id is not None or client.token:
            raise SelectionError("Could not verify the requested Semaphore project or API token. Check access.") from None
        # The scripts call this through sudo, which drops the reader's variables: name a way that asks.
        reason = ("Semaphore did not answer" if isinstance(error, OSError) else
                  "the installer's admin password does not log in to Semaphore, as after the change in Stage 1")
        print(f"Checked the inventory only: {reason}.\nTo check the saved Ping template too, with your own login: "
              "sudo python3.12 -I controller/check-inventory.py --preflight")
        return PING, "lab"
    try:
        if not project_id:
            projects = client.call("GET", "/projects") or []
            names = (seed.PROJECT_NAME, *seed.FORMER_NAMES[seed.PROJECT_NAME])
            project_id = one([p for p in projects if p.get("name") in names],
                             "Choose the seeded project with --project-id.")["id"]
        return ping_settings(client, int(project_id), lab, preflight=preflight)
    except (OSError, SystemExit) as exc:
        raise SelectionError("Cannot inspect Ping. Check project permissions and the template inventory.") from exc
    finally:
        if not client.token:
            try:
                client.call("POST", "/auth/logout")
            except (OSError, SystemExit):
                pass


def check_controller():
    script = Path(__file__).resolve().with_name("check-controller.py")
    try:
        result = subprocess.run([sys.executable, "-I", str(script)], cwd="/", env=CHILD_ENV,
                                capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        report = json.loads(result.stdout)
        checks = report["checks"]
        if (result.returncode or report["passed"] is not True or not isinstance(checks, dict)
                or not checks or not all(value is True for value in checks.values())):
            raise ValueError
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        raise SelectionError("Controller readiness failed. Run sudo python3.12 -I controller/check-controller.py "
                             "for details.") from None
    # Only model the guide's SSH options: today's, and those of controllers that
    # update-runtime.sh has not brought up to date.
    env = json.loads(CONFIG.read_text())["env_vars"]
    trust = f"-o UserKnownHostsFile={KNOWN_HOSTS} -o StrictHostKeyChecking=yes"
    reuse = "-o ControlMaster=auto -o ControlPersist=60s "
    alive = "-o ServerAliveInterval=15 -o ServerAliveCountMax=8 "
    if (env.get("ANSIBLE_SSH_ARGS", "").split() not in [
            (options + trust).split() for options in (reuse + alive, alive + reuse, reuse, "")]
            or any(key.startswith("ANSIBLE_SSH_") and key != "ANSIBLE_SSH_ARGS" for key in env)):
        raise SelectionError("Review the controller's custom SSH settings. Preflight expects the guide's "
                             "strict settings and /etc/semaphore/known_hosts.")
    print("Controller readiness passed.")


def has_host_key(address):
    # Match hashed entries too. This only reads the local file and never accepts a key.
    if not ADDRESS.fullmatch(address):
        return False
    try:
        result = subprocess.run(["runuser", "-u", "semaphore", "--", "ssh-keygen", "-F", address,
                                 "-l", "-E", "sha256", "-f", KNOWN_HOSTS], cwd="/", env=CHILD_ENV, timeout=10,
                                capture_output=True, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        raise SelectionError("Could not check the Semaphore SSH host key file.") from None
    # -F alone matches even malformed keys. With -l, markers appear in comment lines.
    lines = [line.strip() for line in result.stdout.splitlines()]
    if result.returncode or any(line.startswith(b"@") or
                               (line.startswith(b"#") and line.endswith((b" REVOKED", b" CA"))) for line in lines):
        return False
    return any(b" SHA256:" in line for line in lines if not line.startswith(b"#"))


def service_cli(lab, program, *args):
    path = "/opt/ansible-venv/bin"
    cmd = ["runuser", "-u", "semaphore", "--", "env", "-i", "HOME=/var/lib/semaphore",
           f"PATH={path}:/usr/local/bin:/usr/bin:/bin", "LC_ALL=C.UTF-8", "ANSIBLE_NOCOLOR=1",
           "ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED=True", "ANSIBLE_HOST_PATTERN_MISMATCH=error",
           f"{path}/{program}", "-i", INVENTORY, *args]
    return subprocess.run(cmd, cwd=lab, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                          env=CHILD_ENV)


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


def check(lab, playbook, limit, expected, cli=service_cli, *, preflight=False):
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
    if preflight:
        if not isinstance(variables, dict):
            raise SelectionError("Preflight cannot verify encrypted destinations. Review the job's Vault settings.")
        if not hosts <= members <= listed or not all(NAME.fullmatch(name) for name in listed):
            raise SelectionError("Inconsistent inventory or unsupported alias. Check the inventory and retry.")
        # Match lab_selection's launch guard. --list-hosts silently drops named hosts outside lab.
        if "," in limit and (set(limit.split(",")) & listed) - hosts:
            raise SelectionError("A named host in Limit is outside lab. Check [lab:children].")
        if not expected:
            expected = [(name, None) for name in sorted(listed)]
            print("Checking the entire current inventory. Use --expect to detect missing aliases.")
    if variables is None:
        print("Encrypted variables. Destinations unverified. Check with the job's Vault before connecting.")
    print(f"Ping selects {len(hosts)} of {len(members)} lab hosts. No connections made.")
    if listed - members:
        print(f"{len(listed - members)} inventory host(s) outside lab. Review [lab:children] if unexpected.")
    failed = not hosts
    if preflight:
        unexpected = hosts - {name for name, _ in expected}
        if unexpected:
            print(f"Ping also selects {len(unexpected)} unexpected host(s). Review its Limit before running it.")
            failed = True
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
                destination = address or str(values.get("ansible_host", name))
                if connection_conflict(values, name, destination):
                    reason = "connection conflict, check host_vars and group_vars"
                elif preflight and SSH_OVERRIDES.intersection(values):
                    reason = "custom SSH settings, review host_vars and group_vars"
                elif preflight and not has_host_key(destination):
                    reason = "no usable SSH host key entry, verify the fingerprint from the target console"
        print(f"{name}: {reason}")
        failed |= reason != "selected"
    if failed:
        if preflight:
            raise SelectionError("Preflight failed. Review the saved Ping selection and SSH settings.")
        raise SelectionError("Ping would miss an intended target or use different connection settings.")
    if preflight:
        print("Preflight passed for the saved Ping selection. Run Ping to test SSH and Python. Sudo is untested.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab-dir", type=Path, default=Path("/opt/ansible-lab"))
    parser.add_argument("--expect", action="append", default=[], metavar="ALIAS[=ADDRESS]")
    parser.add_argument("--project-id", type=int)
    parser.add_argument("--preflight", action="store_true",
                        help="require controller readiness, an authenticated Ping selection matching exactly "
                             "the --expect aliases (default: the entire inventory), and recorded SSH host keys")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run with sudo on the controller.")
    if args.project_id is not None and args.project_id <= 0:
        parser.error("Use a positive project ID.")
    expected = []
    names = set()
    for item in args.expect:
        name, separator, address = item.partition("=")
        if not NAME.fullmatch(name) or (address and not ADDRESS.fullmatch(address)):
            parser.error("Use --expect ALIAS or --expect ALIAS=ADDRESS.")
        if args.preflight and separator and not address:
            parser.error("Give an address after = or use --expect ALIAS.")
        if args.preflight and name in names:
            parser.error("Give each --expect alias only once during preflight.")
        names.add(name)
        expected.append((name, address or None))
    lab = args.lab_dir.absolute()
    try:
        if args.preflight:
            check_controller()
        playbook, limit = settings(lab, args.project_id, preflight=args.preflight)
        check(lab, playbook, limit, expected, preflight=args.preflight)
    except SelectionError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, AttributeError):
        raise SystemExit("Cannot verify the Ping selection. Check the controller, template and inventory.") from None


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    main()
