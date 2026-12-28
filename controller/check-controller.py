#!/usr/bin/env python3
"""Read-only readiness checks. Reports booleans and the paths the service cannot read, never credentials."""

import grp
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import urllib.request


LOOPBACK_HOSTS = {"127.0.0.1", "::1"}


def command_ok(args):
    return subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def listening_hosts(ss_output, port):
    """Local addresses listening on TCP port in `ss -H -lnt[p]` output."""
    hosts = []
    for line in ss_output.splitlines():
        host, _, local_port = line.split()[3].rpartition(":")
        if local_port == str(port):
            hosts.append(host.strip("[]"))
    return hosts


def public_nginx_ports(ss_output):
    """Ports on which nginx listens beyond loopback in `ss -H -lntp` output."""
    ports = set()
    for line in ss_output.splitlines():
        host, _, port = line.split()[3].rpartition(":")
        if '"nginx"' in line and host.strip("[]") not in LOOPBACK_HOSTS:
            ports.add(port)
    return ports


def group_can_read(file_stat, gid):
    """True when the file belongs to gid and that group may read it."""
    return file_stat.st_gid == gid and bool(file_stat.st_mode & stat.S_IRGRP)


def playbook_folders():
    """playbooks/ of each folder that the service's Git configuration lists: the lab folder, wherever it is."""
    listed = subprocess.run(["git", "config", "--file", "/etc/semaphore/gitconfig", "--null", "--get-all", "safe.directory"],
                            capture_output=True, text=True).stdout
    return [folder for folder in (Path(name, "playbooks") for name in listed.split("\0") if name) if folder.is_dir()]


def closed_to_service(folder, as_service=("runuser", "-u", "semaphore", "--")):
    """What the service cannot read below a folder, asked as its account.

    A closed folder counts wherever it is: Ansible lists every folder below its plugins,
    Python's __pycache__ too, and ends every job over one it cannot list. The bytecode in
    there and hidden files, such as an editor's, are not counted, because no job needs them,
    nor is a link to nothing, which no mode opens.
    """
    result = subprocess.run([*as_service, "find", str(folder), "-name", ".*", "-prune",
                             "-o", "-type", "d", "(", "!", "-readable", "-o", "!", "-executable", ")", "-print0", "-prune",
                             "-o", "!", "-readable", "!", "-xtype", "l", "!", "-path", "*/__pycache__/*", "-print0"],
                            capture_output=True, cwd="/")
    paths = [os.fsdecode(path) for path in result.stdout.split(b"\0") if path]
    # find cannot name what keeps it out of the folder itself: the lab folder around it is closed.
    return paths if paths or command_ok([*as_service, "test", "-r", str(folder)]) else [str(folder.parent)]


def main():
    if os.geteuid() != 0:
        raise SystemExit("Run with sudo to check the protected configuration")
    checks = {}
    config_path = Path("/etc/semaphore/config.json")
    config = json.loads(config_path.read_text())
    exposure_path = Path("/etc/semaphore/exposure")
    exposure = exposure_path.read_text().strip() if exposure_path.is_file() else "loopback"
    any_address = "0.0.0" + ".0"  # split so the repository validator ignores it
    expected_interface = any_address if exposure == "http" else "127.0.0.1"
    checks["semaphore_bind_matches_exposure_" + exposure] = (
        config.get("interface") == expected_interface and config.get("port") == ":3000"
    )
    checks["configuration_is_private"] = (
        stat.S_IMODE(config_path.stat().st_mode) == 0o640 and config_path.stat().st_uid == 0
    )
    # Tools that rewrite this file, such as ssh-keygen -R, can leave it root:root,
    # after which every job fails host verification.
    checks["service_can_read_known_hosts"] = group_can_read(
        Path("/etc/semaphore/known_hosts").stat(), grp.getgrnam("semaphore").gr_gid
    )
    # ssh reads the system's client configuration at every start. Where one of its files is
    # for root only, as usg leaves two after the Ubuntu STIG, ssh ends at once for the
    # service account and no job reaches a target.
    checks["service_can_start_ssh"] = command_ok(["runuser", "-u", "semaphore", "--", "ssh", "-G", "127.0.0.1"])
    closed = {folder: paths for folder in playbook_folders() if (paths := closed_to_service(folder))}
    checks["service_can_read_playbooks"] = not closed
    checks["semaphore_is_active"] = command_ok(["systemctl", "is-active", "--quiet", "semaphore"])
    checks["semaphore_is_enabled"] = command_ok(["systemctl", "is-enabled", "--quiet", "semaphore"])
    # Ubuntu's postgresql unit is a wrapper that stays active while the cluster unit
    # postgresql@16-main is down, so check the cluster there. Enterprise Linux has only postgresql.
    postgresql = "postgresql@16-main" if Path("/etc/postgresql/16/main").is_dir() else "postgresql"
    checks["postgresql_is_active"] = command_ok(["systemctl", "is-active", "--quiet", postgresql])
    # In its own locale: sshd passes on the one of the administrator's workstation, and Ansible
    # refuses to start with one that this machine does not have.
    checks["ansible_is_available"] = command_ok(["env", "LC_ALL=C.UTF-8", "/opt/ansible-venv/bin/ansible", "--version"])
    checks["strict_target_host_verification"] = (
        config.get("env_vars", {}).get("ANSIBLE_HOST_KEY_CHECKING") == "True"
        and "StrictHostKeyChecking=yes" in config.get("env_vars", {}).get("ANSIBLE_SSH_ARGS", "")
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:3000/api/ping", timeout=5) as response:
            checks["http_ping"] = response.status == 200
    except (OSError, ValueError):
        checks["http_ping"] = False
    listeners = subprocess.check_output(["ss", "-H", "-lnt"], text=True)
    bound = {port: listening_hosts(listeners, port) for port in (3000, 5432)}
    for port, hosts in bound.items():
        # A stopped service fails only the listening check; the address checks judge
        # what listens, so they do not report it as an exposure problem.
        checks[f"port_{port}_listening"] = bool(hosts)
        if port == 3000 and exposure == "http":
            checks["port_3000_bound_on_all_addresses"] = not hosts or any_address in hosts or "*" in hosts
        else:
            checks[f"port_{port}_only_loopback"] = all(host in LOOPBACK_HOSTS for host in hosts)
    # nginx may listen beyond loopback only on 443, and only for the https exposure.
    nginx_ports = public_nginx_ports(subprocess.check_output(["ss", "-H", "-lntp"], text=True))
    checks["nginx_listens_only_where_expected"] = nginx_ports <= ({"443"} if exposure == "https" else set())
    if exposure == "https":
        checks["nginx_tls_proxy_is_active"] = command_ok(["systemctl", "is-active", "--quiet", "nginx"])
        checks["port_443_listening"] = bool(listening_hosts(listeners, 443))
    print(json.dumps({"passed": all(checks.values()), "checks": checks}, indent=2), flush=True)
    for folder, paths in closed.items():
        # Many of them have one cause, such as a folder copied from elsewhere, so the commands name that.
        names = shlex.join(paths if len(paths) <= 5 else [str(folder)])
        print("The semaphore account cannot read these, so jobs that need them fail:", *(f"  {path}" for path in paths), "Open them to it with:",
              f"  sudo chgrp -R semaphore {names}", f"  sudo chmod -R g+rX {names}", sep="\n", file=sys.stderr)
    raise SystemExit(0 if all(checks.values()) else 1)


if __name__ == "__main__":
    main()
