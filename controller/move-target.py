#!/usr/bin/env python3
"""Manage Lab and Prod membership in a guide installation as its inventory owner."""
import argparse
from contextlib import ExitStack
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

FILES = {"lab": "lab.ini", "prod": "prod.ini"}
PING = Path(__file__).resolve().parent.parent / "examples/semaphore/inventory-ping.yml"
VARS = ("host_vars", "group_vars")
SSH_OVERRIDES = {"ansible_ssh_args", "ansible_ssh_common_args", "ansible_ssh_extra_args",
                 "ansible_ssh_executable", "ansible_host_key_checking", "ansible_ssh_host_key_checking"}
OS = ("ubuntu", "enterprise_linux")
PROD = """# Managed by the inventory owner. New machines join Lab first.
[prod_ubuntu]

[prod_enterprise_linux]

[prod:children]
prod_ubuntu
prod_enterprise_linux

[prod:vars]
ansible_user=svc_ansible
ansible_python_interpreter=/usr/bin/python3
"""
HOST = re.compile(r"([a-zA-Z0-9][a-zA-Z0-9._-]*)\s+ansible_host=([a-zA-Z0-9:][a-zA-Z0-9.:-]*)")
GROUP = re.compile(r"\[([a-z_]+(?::children|:vars)?)\]\s*(?:#.*)?")
RESERVED = {"lab", "prod", "all", "ungrouped", "localhost", "127.0.0.1", *OS, *("prod_" + s for s in OS)}


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def endpoint(value):
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return value.lower().rstrip(".")


def read_file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid(),
            f"Run as the inventory owner. {path.name} must be an owned regular file without links.")
    require(stat.S_IMODE(info.st_mode) == 0o640 and info.st_gid == path.parent.stat().st_gid,
            f"Review {path.name} permissions. Use 0640 and the inventory directory's group.")
    return path.read_bytes()


def parse(files):
    """Accept only the guide's two OS groups and its simple host lines, with no hidden membership."""
    hosts, seen = {}, {}
    for env, data in files.items():
        os_groups = {s if env == "lab" else "prod_" + s: s for s in OS}
        children, variables = env + ":children", env + ":vars"
        headings, members = set(), set()
        section = None
        for i, raw in enumerate(data.decode().splitlines()):
            line = raw.strip()
            if not line or line.startswith(("#", ";")):
                continue
            error = f"Unsupported entry in {FILES[env]} at line {i + 1}. Review it manually."
            header = GROUP.fullmatch(line)
            if header and header[1] in {*os_groups, children, variables}:
                section = header[1]
                require(section not in headings, error)
                headings.add(section)
            elif line.startswith("[") and ":vars]" not in line:
                raise SystemExit(f"{FILES[env]} has a group of your own at line {i + 1}, {line.partition(']')[0]}]. Take your "
                                 "own groups out first: docs/inventory-environments.md shows how. Nothing was changed.")
            elif section == children:
                require(line in os_groups and line not in members, error)
                members.add(line)
            elif section == variables:
                require(line in ("ansible_user=svc_ansible", "ansible_python_interpreter=/usr/bin/python3"), error)
            else:
                match = HOST.fullmatch(line)
                require(section in os_groups and match, error)
                name, address = match.groups()
                require(endpoint(name) not in RESERVED, f"Reserved host alias {name}.")
                for key in (endpoint(name), endpoint(address)):
                    require(key not in seen or seen[key] == name, "Duplicate alias or address across inventories.")
                    seen[key] = name
                require(name not in hosts, f"Duplicate inventory alias {name}.")
                hosts[name] = (env, address, os_groups[section], i)
        require(members == set(os_groups) and members <= headings,
                f"Check the OS groups and [{children}] in {FILES[env]}.")
    return hosts


def links(folder, create=False):
    # Ansible looks beside the directory source itself for variables. Keep the
    # links even before a variables directory is created, so later files work.
    names = (*FILES.values(), *VARS)
    if create:
        folder.mkdir(mode=0o750)
        for file in names:
            (folder / file).symlink_to("../" + file)
        # Last, so that the links took the inventory group from the folder above.
        folder.chmod(0o750)
    info = folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_gid == folder.parent.stat().st_gid and stat.S_IMODE(info.st_mode) & ~stat.S_ISGID == 0o750,
            "Check the owner, inventory group and 0750 permissions of inventories/all.")
    require({p.name for p in folder.iterdir()} == set(names)
            and all((folder / f).is_symlink() and os.readlink(folder / f) == "../" + f for f in names),
            "All must contain only the original links to lab.ini, prod.ini, host_vars and group_vars.")


def read_pair(directory):
    require(not os.path.lexists(directory / ".move-pending"),
            "Interrupted move. Inspect inventories/.move-pending and both inventories before continuing.")
    missing = ["inventories/" + name for name in (*FILES.values(), "all") if not os.path.lexists(directory / name)]
    require(not missing, f"Not found: {', '.join(missing)}. The guide keeps the machines you move to Prod in prod.ini, with "
            "the folder all beside it. sudo python3.12 -I controller/setup-inventories.py --plan shows the setup that makes "
            "both. If you made one of them yourself, give it another name first, also in Semaphore's inventory. "
            "Nothing was changed.")
    files = {env: read_file(directory / file) for env, file in FILES.items()}
    links(directory / "all")
    return files, parse(files)


def transfer(files, hosts, name, target):
    source, address, family, number = hosts[name]
    group = family if target == "lab" else "prod_" + family
    before = files[source].splitlines(keepends=True)
    entry = before.pop(number).strip()
    after = files[target].splitlines(keepends=True)
    pos = next(i for i, row in enumerate(after) if (m := GROUP.fullmatch(row.decode().strip())) and m[1] == group)
    newline = b"\r\n" if after[pos].endswith(b"\r\n") else b"\n"
    after.insert(pos + 1, entry + newline)
    proposed = {source: b"".join(before), target: b"".join(after)}
    updated = parse(proposed)
    require(updated[name][:3] == (target, address, family) and
            {k: v[:3] for k, v in updated.items() if k != name} ==
            {k: v[:3] for k, v in hosts.items() if k != name}, "Unexpected change to another host.")
    return proposed


def link_variables(source, target):
    """Link the files Ansible can read without a Vault password. Return the encrypted ones."""
    encrypted = []
    target.mkdir()
    for path in sorted(source.iterdir()):
        if path.is_dir():
            encrypted += link_variables(path, target / path.name)
        elif path.is_file() and path.read_bytes().startswith(b"$ANSIBLE_VAULT"):
            encrypted.append(path)
        else:
            (target / path.name).symlink_to(path)
    return encrypted


def verify(directory, files):
    """Resolve all three staged selections in Ansible without connecting or printing variables."""
    binary = "/opt/ansible-venv/bin/ansible-inventory"
    if not Path(binary).is_file():
        binary = shutil.which("ansible-inventory")
    require(binary, "Install the guide's Ansible runtime first.")
    hosts = parse(files)
    with tempfile.TemporaryDirectory(dir=directory, prefix=".check-") as tmp:
        root = Path(tmp)
        for env, data in files.items():
            (root / FILES[env]).write_bytes(data)
        links(root / "all", create=True)
        # Stage 4 can keep each target's sudo password in a Vault file, and one such file ends the
        # whole listing. Ansible gets the others here, and the message below names the rest.
        encrypted = []
        contexts = [[]]
        plays = directory.parent / "playbooks"
        for i, path in enumerate((directory, plays, *plays.glob("*/"))):
            present = [name for name in VARS if (path / name).is_dir()]
            beside = root if path == directory else root / f"plays{i}"
            beside.mkdir(exist_ok=True)
            for name in present:
                encrypted += link_variables(path / name, beside / name)
            if present and beside != root:
                contexts.append(["--playbook-dir", str(beside)])
        for env, file in {**FILES, "all": "all"}.items():
            for extra in contexts:
                verify_source(binary, root, env, file, hosts, extra)
    if encrypted:
        names = ", ".join(str(path.relative_to(directory.parent)) for path in encrypted)
        print(f"Encrypted, so not checked: {names}. Make sure that they set no address, port or SSH option.")


def verify_source(binary, root, env, file, hosts, extra):
    tmp = str(root)
    result = subprocess.run([binary, "-i", str(root / file), "--list", *extra],
                            env={"HOME": tmp, "PATH": os.environ["PATH"], "LC_ALL": "C.UTF-8",
                                 "ANSIBLE_INVENTORY_ENABLED": "ini",
                                 "ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED": "True"},
                            cwd=tmp, capture_output=True, timeout=60)
    require(result.returncode == 0, f"Cannot verify {env}. Check the syntax of the inventory, host_vars and group_vars.")
    data = json.loads(result.stdout)
    expected = {k for k, v in hosts.items() if env in ("all", v[0])}
    variables = data["_meta"]["hostvars"]
    require(set(variables) == expected, f"Ansible selected unexpected hosts in {env}.")
    for group in (*OS, *("prod_" + s for s in OS)):
        members = {k for k in expected if group == ("" if hosts[k][0] == "lab" else "prod_") + hosts[k][2]}
        require(set(data.get(group, {}).get("hosts", [])) == members,
                f"Unexpected membership in {group}. Review the inventory groups.")
    for name in expected:
        values = variables[name]
        address = hosts[name][1]
        require(values.get("ansible_host") == address and values.get("ansible_ssh_host", address) == address
                and values.get("ansible_connection", "ssh") in ("ssh", "smart")
                and not SSH_OVERRIDES.intersection(values)
                and all(str(values.get(k, 22)) == "22" for k in ("ansible_port", "ansible_ssh_port")),
                f"{name} has conflicting connection settings. Inspect host_vars and group_vars.")


def staged(parent, name, data, reference):
    """Use the inventory directory's setgid inheritance and preserve the owner's file mode."""
    info = reference.stat()
    path = parent / name
    with path.open("xb") as stream:
        stream.write(data)
        require(os.fstat(stream.fileno()).st_gid == info.st_gid,
                "The inventory group would change. Check the inventory directory's setgid bit.")
        os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode))
        os.fsync(stream.fileno())
    if "security.selinux" in os.listxattr(reference):
        # An editor can create unconfined_u files beside the installer's system_u
        # inventory. Match add-target.sh and verify the full label before publishing.
        label = os.getxattr(reference, "security.selinux")
        if os.getxattr(path, "security.selinux") != label:
            result = subprocess.run(["chcon", "--reference", reference, "--", path],
                                    capture_output=True, timeout=10)
            require(result.returncode == 0 and os.getxattr(path, "security.selinux") == label,
                    "Cannot preserve the SELinux label. Check the inventory directory.")
    return path


def check_ping(directory):
    """Check the optional playbook and its destination before modifying either inventory."""
    require(PING.resolve() == PING and PING.is_file(), "Use the guide copy with examples/semaphore/inventory-ping.yml.")
    data = PING.read_bytes()
    require(data, "The guide's Ping example is empty.")
    plays = directory.parent / "playbooks"
    site = plays / "site"
    for folder in (plays, site):
        if folder == site and not os.path.lexists(site):
            break
        info = folder.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                and info.st_gid == directory.stat().st_gid and stat.S_IMODE(info.st_mode) == 0o2750,
                f"Check the owner, inventory group and 2750 permissions of {folder.name}.")
    target = site / PING.name
    if os.path.lexists(target):
        require(read_file(target) == data, "The installed inventory-ping.yml differs from the guide. Review it manually.")
        return None
    return data


def install_ping(directory, data):
    site = directory.parent / "playbooks/site"
    if not os.path.lexists(site):
        # Let the kernel inherit setgid even if the editor isn't a member of the service group.
        previous = os.umask(0o027)
        try:
            site.mkdir(mode=0o750)
        finally:
            os.umask(previous)
    require(check_ping(directory) == data, "Ping playbook changed. Retry.")
    with tempfile.TemporaryDirectory(dir=site, prefix=".setup-") as tmp:
        new = staged(Path(tmp), PING.name, data, directory / "lab.ini")
        os.link(new, site / PING.name)  # Never replace a playbook, even after a concurrent edit.
    require(read_file(site / PING.name) == data, "Check the installed inventory-ping.yml before continuing.")
    commit_ping(directory.parent)


def commit_ping(lab):
    """Keep the new playbook in the lab folder's own history, as the updater does with its files."""
    if not (lab / ".git").is_dir():
        return
    name = f"playbooks/site/{PING.name}"
    git = ["git", "-C", str(lab)]
    if subprocess.run([*git, "var", "GIT_COMMITTER_IDENT"], capture_output=True).returncode:
        git += ["-c", "user.name=ansible-guide", "-c", "user.email=ansible-guide@example.test"]
    for step in (["add", "--", name], ["commit", "-q", "-m", "Add Ping by inventory", "--", name]):
        if subprocess.run([*git, *step], capture_output=True).returncode:
            print(f"It is not committed. In {lab} run: git add {name} && git commit -m 'Add Ping by inventory' -- {name}")
            return
    print(f"Committed it in {lab}.")


def initialize(directory, apply, with_ping=False):
    lab, prod, combined = directory / "lab.ini", directory / "prod.ini", directory / "all"
    configured = os.path.lexists(prod) and os.path.lexists(combined)
    if configured:
        files, _ = read_pair(directory)
    else:
        require(not any(os.path.lexists(p) for p in (prod, combined, directory / ".move-pending")),
                "Partial setup or existing files. Inspect prod.ini, all and .move-pending before continuing.")
        files = {"lab": read_file(lab), "prod": PROD.encode()}
    ping = check_ping(directory) if with_ping else None
    verify(directory, files)
    if ping:
        print("Install playbooks/site/inventory-ping.yml.")
        if apply:
            install_ping(directory, ping)
    if configured:
        print("Lab, Prod and All are already configured.")
        return
    print("Keep lab.ini, create an empty prod.ini and link both into inventories/all.")
    if not apply:
        if not with_ping:
            print("Plan only. Repeat init with --apply.")
        return
    with tempfile.TemporaryDirectory(dir=directory, prefix=".setup-") as tmp:
        folder = Path(tmp)
        new = staged(folder, "prod.ini", files["prod"], lab)
        links(folder / "all", create=True)
        require(read_file(lab) == files["lab"] and not os.path.lexists(combined), "Inventory changed. Retry.")
        os.link(new, prod)  # Do not overwrite an existing production inventory.
        try:
            (folder / "all").rename(combined)
        except OSError:
            if new.samefile(prod):
                prod.unlink()
            raise
    if not with_ping:
        print("Inventories ready. Register the File paths in Semaphore once.")


def publish(directory, files, proposed, source, target):
    """Remove from the source first. Keep both originals for recovery across the two renames."""
    pending = directory / ".move-pending"
    paths = {env: directory / file for env, file in FILES.items()}
    require(read_pair(directory)[0] == files, "Inventory changed. Check both files and retry.")
    with tempfile.TemporaryDirectory(dir=directory, prefix=".stage-") as tmp:
        work = Path(tmp)
        changes = {k: staged(work, FILES[k], proposed[k], paths[k]) for k in FILES}
        undo = staged(work, "restore", files[source], paths[source])
        backup = work / "originals"
        backup.mkdir(mode=0o700)
        for k in FILES:
            staged(backup, FILES[k], files[k], paths[k])
        require(read_pair(directory)[0] == files, "Inventory changed before publication. Retry.")
        backup.rename(pending)
        changes[source].replace(paths[source])
        try:
            require(read_file(paths[target]) == files[target] and read_file(paths[source]) == proposed[source],
                    "Concurrent edit. Inspect .move-pending before continuing.")
            changes[target].replace(paths[target])
        except (OSError, SystemExit):
            if read_file(paths[source]) == proposed[source] and read_file(paths[target]) == files[target]:
                undo.replace(paths[source])
                pending.rename(work / "rolled-back")
                raise SystemExit("Destination write failed. The original inventory was restored.") from None
            raise
        require(all(read_file(paths[k]) == proposed[k] for k in FILES),
                "An edit interrupted verification. Inspect .move-pending and both inventories.")
        saved = directory / (".before-move-" + work.name.removeprefix(".stage-"))
        pending.rename(saved)
        print(f"Moved. Previous inventories saved in {saved}")


def menu(hosts):
    names = sorted(hosts)
    print("     Environment  Alias                        Address")
    for i, name in enumerate(names, 1):
        env, address, _, _ = hosts[name]
        print(f"{i:>3}  {env.title():<12} {name:<28} {address}")
    lab = sum(v[0] == "lab" for v in hosts.values())
    print(f"Lab {lab}   Prod {len(hosts) - lab}   All {len(hosts)}")
    return names


def run(args, directory):
    if args.action == "init":
        initialize(directory, args.apply, args.with_ping)
        return
    files, hosts = read_pair(directory)
    if args.action == "guard":
        if args.candidate:
            parse({"lab": read_file(args.candidate), "prod": files["prod"]})
        require(not args.name or endpoint(args.name) not in RESERVED, "Use an alias distinct from inventory groups.")
        addresses = {endpoint(s) for s in args.address}
        requested = addresses | {endpoint(args.name or "")}
        found = {name: address for name, (env, address, _, _) in hosts.items()
                 if env == "prod" and requested.intersection({endpoint(name), endpoint(address)})}
        if found:
            lab = "" if str(directory.parent) == "/opt/ansible-lab" else f" --lab-dir {shlex.quote(str(directory.parent))}"
            lines = [f"{name} ({address}) is in Prod." for name, address in found.items()]
            if addresses and not addresses.intersection(endpoint(value) for pair in found.items() for value in pair):
                lines[0] += " If this is another machine with the same host name, give it a name of its own with --name."
            lines.append("Machines join through Lab only, so nothing was changed on this controller. If that machine is gone, "
                         "or a new one replaces it, retire it, then repeat this:")
            lines += [f"  sudo bash controller/remove-target.sh --name {name}{lab}" for name in found]
            lines.append("If it is the same machine, pause the Lab schedules, move it to Lab, repeat this, and move it back "
                         "with --to prod:")
            lines += [f"  python3.12 -I controller/move-target.py move {name} --to lab --apply{lab}" for name in found]
            raise SystemExit("\n".join(lines))
        return
    if args.action == "list":
        menu(hosts)
        return
    if args.action == "menu":
        names = menu(hosts)
        if not names:
            return
        answer = input("Number to move, or Enter to cancel: ").strip()
        if not answer:
            return
        require(answer.isdecimal() and 0 < int(answer) <= len(names), "Choose one listed number.")
        name = names[int(answer) - 1]
        target = "prod" if hosts[name][0] == "lab" else "lab"
    else:
        name, target = args.alias, args.to
    require(name in hosts, "Unknown alias. Run list to check its spelling.")
    source, address, family, _ = hosts[name]
    if source == target:
        print(f"{name} is already in {target.title()}. Nothing changed.")
        return
    proposed = transfer(files, hosts, name, target)
    verify(directory, proposed)
    print(f"{name} ({address}, {family})   {source.title()} -> {target.title()}   All unchanged")
    print("Wait until no job runs. "
          + ("No schedule needs a pause, but a move between a scheduled preview and its apply makes that apply refuse."
             if target == "prod" else f"Pause the Lab schedules first: once {name} is in Lab, they reach it.")
          + " SSH access and credentials stay unchanged.")
    if args.action == "menu":
        if input(f"Type {name} to confirm or Enter to cancel: ") != name:
            print("Cancelled.")
            return
    elif not args.apply:
        print("Plan only. Repeat move with --apply.")
        return
    publish(directory, files, proposed, source, target)
    if target == "prod":
        print(f"Lab schedules no longer reach {name}. Prod jobs need schedules of their own, for example Prod · Health report.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Omit the subcommand for the interactive menu.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--lab-dir", type=Path, default=argparse.SUPPRESS)
    parser.add_argument("--lab-dir", type=Path, default=Path("/opt/ansible-lab"))
    parser.set_defaults(action="menu")
    commands = parser.add_subparsers(dest="command")
    for action in ("list", "init", "move", "guard"):
        sub = commands.add_parser(action, parents=[common])
        sub.set_defaults(action=action)
        if action in ("init", "move"):
            sub.add_argument("--apply", action="store_true", help="write the reviewed change")
        if action == "init":
            sub.add_argument("--with-ping", action="store_true", help="also install the optional inventory Ping playbook")
        if action == "move":
            sub.add_argument("alias")
            sub.add_argument("--to", choices=tuple(FILES), required=True)
        if action == "guard":
            sub.add_argument("--candidate", type=Path)
            sub.add_argument("--name")
            sub.add_argument("--address", action="append", default=[])
    args = parser.parse_args()
    lab = Path(os.path.abspath(args.lab_dir))
    directory = lab / "inventories"
    if lab.exists() and (os.geteuid() == 0 or not os.access(lab, os.X_OK)):
        # The owner cannot read somebody else's copy of the guide, so the shell of whoever runs it opens this file.
        # That leaves no input for the menu's questions, so its two steps are named instead.
        steps = [[]] if args.command else [["list"], ["move", "NAME", "--to", "prod", "--apply"]]
        raise SystemExit("\n".join([
            f"{lab} belongs to {lab.owner()}, who runs this without sudo. Another administrator runs, in a copy of the guide:",
            *(f"  sudo -u {lab.owner()} python3.12 -I - {shlex.join([*sys.argv[1:], *words])} < controller/move-target.py"
              for words in steps)]))
    require(os.geteuid() != 0, "Run as the inventory owner without sudo.")
    require(directory.resolve() == directory and directory.is_dir() and directory.stat().st_uid == os.geteuid()
            and not directory.stat().st_mode & 0o022, "Use the owned inventory directory without symlinks or shared writes.")
    with ExitStack() as stack:
        # Guard is called by the shell helpers under their own locks.
        if args.action != "guard":
            for folder in (lab, directory):
                fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, fd)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise SystemExit("Another inventory operation is active. Retry when it finishes.") from None
        run(args, directory)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Interrupted. Check both inventories and any .move-pending directory.") from None
    except (OSError, ValueError, subprocess.TimeoutExpired, KeyError) as exc:
        raise SystemExit(f"Inventory check failed ({type(exc).__name__}). Review files, ownership and any "
                         ".move-pending directory before retrying.") from None
