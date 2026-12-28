#!/usr/bin/env bash
# Add one managed target to the local lab inventory together with its verified host key.
# Usage: sudo bash controller/add-target.sh --name NAME --address ADDRESS --group ubuntu|enterprise_linux \
#            --fingerprint SHA256:... [--lab-dir /opt/ansible-lab] [--known-hosts /etc/semaphore/known_hosts]
#    or: sudo bash controller/add-target.sh --from-info [--address ADDRESS] [--lab-dir DIR] [--known-hosts FILE]
#
# --from-info reads what the onboarding scripts print on the VM: paste their name=,
# address=, group= and fingerprint= lines, then press Ctrl-D; Ctrl-C and then Ctrl-D
# cancels. A VM's output is not trusted, so it is data for this script and never a
# command for a shell: the script reads the whole paste before anything else, on a
# terminal discards whatever still arrives after it, takes only those four values,
# checks them as it checks the options, and ignores every other line. An option fills
# in a value the paste lacks, such as --address; a value given both ways is refused.
#
# The fingerprint comes from the target through a trusted channel: its console or
# Azure Run Command. Prefer the RSA key: STIG and FIPS crypto policies can stop a
# target from offering its Ed25519 host key.
#   sudo ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub
# The script compares each scanned key against that fingerprint. It checks with Ansible
# that the lab group selects the target, stages both files, then publishes the verified
# key before the inventory. A mismatch or a disconnected group leaves both files unchanged,
# and so does a host key that another name in Lab or Prod already has.
# Running it again for a host it added, with the same values, changes nothing. A rebuilt
# VM keeps its inventory line but has a new host key: the script prints the commands
# that remove the old key, and once that is done it trusts the verified new key without
# adding the line again. Runs on one lab folder take turns, waiting up to two minutes.
set -euo pipefail
umask 077
# Match bytes: in a UTF-8 locale, [A-Za-z] also matches other alphabets' look-alike letters.
export LC_ALL=C

# Print the comment block at the top of this file.
usage() { sed -n '2,/^[^#]/{/^#/p}' "$0"; }
missing() { echo "$1 needs a value."; usage; exit 2; }

# With --from-info, read the paste first and to its end, so that no part of it is
# left for the shell when this script stops, whatever the reason.
from_info=no
for argument in "$@"; do
  [[ $argument != --from-info ]] || from_info=yes
done
pasted='' cancelled=no name_pasted=no
if [[ $from_info == yes ]]; then
  if [[ -t 0 ]]; then
    # A control character in the paste must not stop the reading: Ctrl-\ and Ctrl-Z do
    # nothing, and a Ctrl-C is only noted, so that it cancels once the input has ended.
    trap 'cancelled=yes' INT
    trap '' QUIT TSTP
  fi
  # Keep at most 64 KiB; one byte more means the paste is longer. A NUL becomes a space.
  # On a terminal the reader ignores Ctrl-C itself, and asks for the paste only then.
  pasted=$(if [[ -t 0 ]]; then
             trap '' INT
             echo "To cancel, press Ctrl-C and then Ctrl-D." >&2
             echo "Paste the name=, address=, group= and fingerprint= lines the VM printed, then press Ctrl-D:" >&2
           fi
           head -c 65537 | tr '\0' ' '; echo .)
  pasted=${pasted%.}
  # The input has ended; from here Ctrl-C does nothing, so the rest is always discarded.
  [[ ! -t 0 ]] || trap '' INT
  too_long=no
  if [[ $(printf '%s' "$pasted" | wc -c) -gt 65536 ]]; then
    too_long=yes
    cat > /dev/null
  fi
  if [[ -t 0 ]]; then
    # A Ctrl-D inside the paste ends the reading early, and the rest of a long paste, or
    # of one over a slow link, can still be arriving: discard what comes, unechoed, until
    # the terminal has been quiet for a second.
    python3 -I -c '
import os, termios
saved = termios.tcgetattr(0)
quiet = termios.tcgetattr(0)
quiet[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG)
quiet[6][termios.VMIN], quiet[6][termios.VTIME] = 0, 10
termios.tcsetattr(0, termios.TCSANOW, quiet)
try:
    while os.read(0, 65536):
        pass
finally:
    termios.tcsetattr(0, termios.TCSAFLUSH, saved)' 2>/dev/null || true
    trap - INT QUIT TSTP
  fi
  [[ $cancelled == no ]] || { echo "Cancelled; nothing changed."; exit 130; }
  [[ $too_long == no ]] || { echo "The paste is longer than 64 KiB; paste one VM's lines at a time."; exit 2; }
fi

batch=no name='' address='' group='' fingerprint='' lab_dir=/opt/ansible-lab known_hosts=/etc/semaphore/known_hosts
while [[ $# -gt 0 ]]; do
  case "$1" in
    --name) [[ $# -ge 2 ]] || missing "$1"; name="$2"; shift ;;
    --address) [[ $# -ge 2 ]] || missing "$1"; address="$2"; shift ;;
    --group) [[ $# -ge 2 ]] || missing "$1"; group="$2"; shift ;;
    --fingerprint) [[ $# -ge 2 ]] || missing "$1"; fingerprint="$2"; shift ;;
    --lab-dir) [[ $# -ge 2 ]] || missing "$1"; lab_dir="$2"; shift ;;
    --known-hosts) [[ $# -ge 2 ]] || missing "$1"; known_hosts="$2"; shift ;;
    --from-info) ;;
    --batch) batch=yes ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1"; exit 2 ;;
  esac
  shift
done
if [[ $from_info == yes ]]; then
  # A value counts only on a line that ends with one of the four keys and its value,
  # either alone on the line or after the "onboard:" prefix cloud-init logs it with.
  # A serial console and the journal put their own stamp before that prefix, such as
  # "[   83.1] cloud-init[1026]: ", so anything may come before "onboard:".
  info_line='^([[:space:]]*|(.*[^[:alnum:]_.-])?onboard:[[:space:]]+)(name|address|group|fingerprint)=(.*[^[:space:]])[[:space:]]*$'
  declare -A info=()
  while IFS= read -r line; do
    line=${line%$'\r'}
    [[ $line =~ $info_line ]] || continue
    key=${BASH_REMATCH[3]}
    [[ -z ${info[$key]+set} ]] || { echo "The paste has more than one $key= line; paste one VM's lines at a time."; exit 2; }
    info[$key]=${BASH_REMATCH[4]}
  done <<< "$pasted"
  for key in name address group fingerprint; do
    if [[ -n ${info[$key]+set} ]]; then
      [[ -z ${!key} ]] || { echo "The $key is both in the paste and given with --$key; give it once."; exit 2; }
      printf -v "$key" '%s' "${info[$key]}"
      [[ $key != name ]] || name_pasted=yes
    elif [[ -z ${!key} ]]; then
      echo "The paste has no $key= line; give that value with --$key."; exit 2
    fi
  done
fi
[[ -n "$name" && -n "$address" && -n "$group" && -n "$fingerprint" ]] || { usage; exit 2; }
[[ $(id -u) == 0 ]] || { echo 'Run with sudo: the service known-hosts file is root-owned.'; exit 1; }
# The values end up in the inventory and in ssh-keyscan's arguments: plain tokens only.
[[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo 'Inventory name must be a plain hostname-like token.'; exit 1; }
[[ "$address" =~ ^[A-Za-z0-9:][A-Za-z0-9.:-]*$ ]] || { echo 'Address must be an IP address or a DNS name.'; exit 1; }
[[ "$group" == ubuntu || "$group" == enterprise_linux ]] || { echo 'Group must be ubuntu or enterprise_linux.'; exit 1; }
[[ "$fingerprint" =~ ^SHA256:[A-Za-z0-9+/]+$ ]] || { echo 'Fingerprint must be the SHA256:... form printed by ssh-keygen -l.'; exit 1; }
# Shown only once checked, so nothing unchecked from the VM reaches the terminal.
[[ $from_info == no ]] || echo "Using name=$name address=$address group=$group fingerprint=$fingerprint"
# A name the VM printed can be left out of the paste and given as an option instead.
refuse_name() {
  echo "$1"
  if [[ $name_pasted == yes ]]; then
    echo "Paste the lines again without the name= line and add --name NAME, or set INVENTORY_NAME in inventory-info.sh."
  fi
  exit 1
}
# Match move-target.py even before the optional Prod groups exist.
if [[ ${name,,} =~ ^(localhost|127[.]0[.]0[.]1)[.]*$ ]]; then
  refuse_name "$name is the name Ansible gives the controller; choose another name."
fi
if [[ ${name,,} =~ ^(all|ungrouped|lab|ubuntu|enterprise_linux|prod|prod_ubuntu|prod_enterprise_linux)[.]*$ ]]; then
  refuse_name "$name is also the name of an inventory group; choose another name."
fi
inventory="$lab_dir/inventories/lab.ini"
# One run at a time per lab folder: two runs for one VM could otherwise both pass the
# checks below before either writes, and add its line and its key twice.
{ exec 9<"$lab_dir/inventories"; } 2>/dev/null || { echo 'Missing inventory or known-hosts file.'; exit 1; }
flock -w 120 9 || { echo "Another add-target.sh run is changing $lab_dir; run this again when it has finished."; exit 1; }
# A hard link to the previous trust file survives even an interrupted process.
known_dir=$(dirname -- "$known_hosts")
# Two lab directories can share the service's trust file. Lock its parent too,
# since the trust file itself is replaced on a successful edit.
if [[ ! $known_dir -ef $lab_dir/inventories ]]; then
  { exec 8<"$known_dir"; } 2>/dev/null || { echo 'Missing inventory or known-hosts file.'; exit 1; }
  flock -w 120 8 || { echo "Another edit is using $known_hosts. Retry when it finishes."; exit 1; }
fi
saved_key="$known_dir/.$(basename -- "$known_hosts").before-add"
if [[ -e $saved_key || -L $saved_key ]]; then
  echo "Interrupted addition. Compare $known_hosts with $saved_key and the inventory before retrying."
  echo "After checking both files, move the saved copy aside or restore it if the addition did not finish."
  exit 1
fi
[[ -f "$inventory" && -f "$known_hosts" ]] || { echo 'Missing inventory or known-hosts file.'; exit 1; }
# As in remove-target.sh, never fall back to root to write an editor's inventory.
for file in "$inventory" "$known_hosts"; do
  [[ ! -L "$file" ]] || { echo "$file is a symbolic link; edit it by hand instead."; exit 1; }
done
lab_owner=$(stat -c %U -- "$(dirname -- "$inventory")")
if [[ $lab_owner == UNKNOWN || $(stat -c %U -- "$inventory") != "$lab_owner" ]]; then
  echo "$inventory and its folder must have the same known owner; nothing was changed."
  exit 1
fi
if [[ $known_hosts == /etc/semaphore/known_hosts ]] && ! runuser -u semaphore -- test -r "$inventory"; then
  echo "Semaphore cannot read $inventory. Check its group, mode and parent directories. Nothing was changed."
  exit 1
fi
writer=()
if [[ $lab_owner != root ]]; then writer=(runuser -u "$lab_owner" --); fi

# The inventory lock also excludes moves. Check Prod before scanning the target.
prod=$lab_dir/inventories/prod.ini
pending=$lab_dir/inventories/.move-pending
if [[ -e $prod || -L $prod || -e $pending || -L $pending || -d $lab_dir/inventories/all ]]; then
  [[ $lab_owner != root ]] || { echo "Lab and Prod inventories need a non-root editor."; exit 1; }
  here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
  python=python3.12
  command -v "$python" >/dev/null || python=python3
  # This script opens the helper: the lab folder's owner cannot read another administrator's home.
  "${writer[@]}" "$python" -I - guard --lab-dir "$lab_dir" --name "$name" --address "$address" < "$here/move-target.py"
fi

candidate='' new_key='' scan='' matched='' linked=no
finish() {
  if [[ $linked == yes ]]; then
    # A signal can arrive immediately after mv, before the next shell assignment.
    if [[ -n $candidate && -e $candidate && ! $saved_key -ef $known_hosts ]]; then
      mv -fT -- "$saved_key" "$known_hosts" ||
        echo "Could not restore $known_hosts. Its original is $saved_key. Check both files before retrying." >&2
    else
      rm -f -- "$saved_key"
    fi
  fi
  [[ -z $candidate ]] || "${writer[@]}" rm -f -- "$candidate"
  rm -f -- "$scan" "$matched" "$new_key"
}
trap finish EXIT
trap 'exit 130' HUP INT TERM

# Check the proposed inventory with the same host pattern and limit as Ping. A group
# header alone does not imply membership in lab. Check existing entries too, since
# an edit after onboarding can disconnect a whole group. Never widen the scope here.
check_inventory() {
  candidate=$("${writer[@]}" mktemp "$lab_dir/inventories/.lab.XXXXXX.ini")
  original_hash=$("${writer[@]}" sha256sum -- "$inventory")
  "${writer[@]}" python3 -I - "$inventory" "$group" "$1" "$address" "$2" "$candidate" <<'PY'
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

path = Path(sys.argv[1]).absolute()
group, name, address, check_only, staged = sys.argv[2:]
candidate = Path(staged).absolute()
original = path.read_text()
content = original
if check_only == "no":
    lines = original.splitlines()
    header = re.compile(r"\[" + re.escape(group) + r"\]\s*(?:#.*)?")
    start = next((i for i, line in enumerate(lines) if header.fullmatch(line.strip())), None)
    if start is None:
        raise SystemExit(f"Inventory lacks the [{group}] section; nothing was changed.")
    index = start + 1
    while index < len(lines) and lines[index].strip() and not lines[index].lstrip().startswith("["):
        index += 1
    lines.insert(index, f"{name} ansible_host={address}")
    content = "\n".join(lines) + "\n"

# Parse only INI in a clean working directory. Suppress diagnostics that
# might include private variable values or inventory lines.
ansible = "/opt/ansible-venv/bin/ansible"
if not Path(ansible).is_file():
    ansible = shutil.which("ansible")
if not ansible:
    raise SystemExit("Cannot check the inventory. Install the controller's Ansible runtime first.")
with tempfile.TemporaryDirectory(prefix=".check-", dir=path.parent) as work:
    candidate.write_text(content)
    env = {"HOME": work, "PATH": os.environ["PATH"], "LC_ALL": "C.UTF-8",
           "ANSIBLE_INVENTORY_ENABLED": "ini", "ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED": "True"}
    result = subprocess.run(
        [ansible, "lab", "-i", str(candidate), "--limit", "lab", "--list-hosts"],
        cwd=work, env=env,
        text=True, capture_output=True, timeout=60)
    if result.returncode:
        raise SystemExit(f"Ansible could not read the proposed inventory. Check {path} with "
                         "ansible-inventory --graph and verify [lab:children]. Nothing was changed.")
    if name not in {line.strip() for line in result.stdout.splitlines()[1:]}:
        raise SystemExit(f"Ping would skip {name}. Check that [{group}] belongs to [lab:children] "
                         f"in {path} and that no host is named lab. Nothing was changed.")
    # Host variables survive retirement. Resolve only the connection fields locally,
    # including settings beside the playbook. Never print a raw variable or parser error.
    plays = path.parents[1] / "playbooks"
    contexts = [d for d in (plays, *plays.glob("*/")) if
                (d / "host_vars").is_dir() or (d / "group_vars").is_dir()]
    if (path.parent / "host_vars").is_dir() or (path.parent / "group_vars").is_dir():
        contexts.append(plays / "baseline")
    if any((folder / "host_vars" / (name + suffix)).exists()
           for folder in (path.parent, *contexts) for suffix in ("", ".yml", ".yaml", ".json")):
        print(f"{name}: retained host_vars found. Checking the destination. Review account settings before Ping.")
    for directory in set(contexts):
        result = subprocess.run(
            [ansible + "-inventory", "-i", str(candidate), "--playbook-dir", str(directory), "--host", name],
            cwd=work, env=env,
            text=True, capture_output=True, timeout=60)
        if result.returncode:
            if "vault" in result.stderr.lower() or "decrypt" in result.stderr.lower():
                print(f"{name}: encrypted variables. Destination unverified. Check the Vault file before Ping.")
                continue
            raise SystemExit(f"Cannot check variables for {name}. Inspect host_vars and group_vars. Nothing changed.")
        settings = json.loads(result.stdout)
        if (any(str(settings.get(key, address)) != address for key in ("ansible_host", "ansible_ssh_host"))
                or any(str(settings.get(key, 22)) != "22" for key in ("ansible_port", "ansible_ssh_port"))
                or settings.get("ansible_connection", "ssh") not in ("ssh", "smart")):
            raise SystemExit(f"Connection conflict for {name}. Check host_vars and group_vars for a stale "
                             "address, port or transport. Nothing changed.")
    if check_only == "no":
        metadata = path.stat()
        if candidate.stat().st_gid != metadata.st_gid:
            os.chown(candidate, -1, metadata.st_gid)
        candidate.chmod(stat.S_IMODE(metadata.st_mode))
        if shutil.which("selinuxenabled") and subprocess.run(["selinuxenabled"]).returncode == 0:
            subprocess.run(["chcon", "--reference", path, candidate], check=True)
        if path.is_symlink() or path.read_text() != original:
            raise SystemExit("Inventory changed during the check. Retry with the latest file.")
PY
}

check_ping() {
  # Only the installed controller has a Semaphore service. A custom known-hosts
  # path is also used for offline inventories without a service account.
  [[ $known_hosts == /etc/semaphore/known_hosts ]] || return 0
  if [[ $batch == yes ]]; then
    echo "Enrollment $2 $1"
    return 0
  fi
  local here
  here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
  python3.12 -I "$here/check-inventory.py" --lab-dir "$lab_dir" --expect "$1=$address" ||
    { echo "Inventory and trust are saved. Correct the Ping selection before running jobs."; exit 3; }
}
# Check additional groups the operator created in this inventory.
if awk -v n="$name" '
    match($0, /^[[:space:]]*\[[^]]+\]/) {
      header = substr($0, RSTART, RLENGTH); sub(/^[[:space:]]*\[/, "", header); sub(/\]$/, "", header)
      sub(/:.*/, "", header); if (header == n) found = 1
    }
    END {exit !found}' "$inventory"; then
  refuse_name "$name is also the name of an inventory group; choose another name."
fi
# Compare whole fields as text: a dot in the name is not a wildcard, and names that
# look like numbers (10 and 010) stay different.
existing=$(awk -v n="$name" '$1 == (n "") {print $1, $2; exit}' "$inventory")
owner=$(awk -v a="ansible_host=$address" -v n="$name" '$1 != (n "") {for (i = 2; i <= NF; i++) if ($i == a) {print $1; exit}}' "$inventory")
trusted=$(ssh-keygen -F "$address" -f "$known_hosts" 2>/dev/null | grep -v '^#' || true)
trusted_matches=no
if [[ -n "$trusted" ]] && printf '%s\n' "$trusted" | ssh-keygen -lf - 2>/dev/null | grep -qF -- " $fingerprint "; then
  trusted_matches=yes
fi
key_only=no
# The section a host's line is under; a line above every section is in Ansible's ungrouped.
section_of() {
  awk -v n="$1" '
      BEGIN {section = "ungrouped"}
      match($0, /^[[:space:]]*\[[^]]+\]/) {
        section = substr($0, RSTART, RLENGTH); sub(/^[[:space:]]*\[/, "", section); sub(/\]$/, "", section); next
      }
      $1 == (n "") {print section; exit}' "$inventory"
}
if [[ -n "$existing" ]]; then
  if [[ "$existing" != "$name ansible_host=$address" ]]; then
    # Clones, and machines of one name in two networks, are both real: offer the way to keep both first.
    if [[ $existing == "$name ansible_host="* ]]; then
      echo "$name is already the inventory name of ${existing#*ansible_host=}. If this is another machine with the same host name, give it a name of its own with --name. Nothing was changed on this controller."
      [[ $name_pasted == no || $batch == yes ]] || echo "For that, paste the lines again without the name= line and add --name NAME."
    else
      echo "Inventory already contains $name with other settings; edit it by hand instead."
    fi
    echo "If that line is an earlier machine's, retire it first: sudo bash controller/remove-target.sh --name $name"
    exit 1
  fi
  listed_group=$(section_of "$name")
  if [[ "$listed_group" != "$group" ]]; then
    echo "Inventory lists $name under [$listed_group], not under [$group]; edit it by hand instead."
    echo "If that line is an earlier machine's, retire it first: sudo bash controller/remove-target.sh --name $name"
    exit 1
  fi
  if [[ $trusted_matches == yes ]]; then
    check_inventory "$name" yes
    check_ping "$name" existing
    echo "Already present: $name ($address) is in $inventory and its verified key is trusted; nothing changed."
    exit 0
  fi
  # A rebuilt VM keeps its name and address and gets a new host key.
  if [[ -n "$trusted" ]]; then
    echo "$name ($address) is in $inventory, but known-hosts holds a different key for $address. After verifying why its key changed,"
    echo "remove the old entry and give the rewritten file back to the service, then run this again:"
    echo "  sudo ssh-keygen -R $address -f $known_hosts"
    echo "  sudo chown root:semaphore $known_hosts && sudo chmod 0640 $known_hosts"
    exit 1
  fi
  # The line is right and no key is trusted for the address: only the key is missing.
  key_only=yes
fi
if [[ -n "$owner" ]]; then
  # The same machine under the name it was given when it was added, by hand or by an
  # earlier release: the name here is only the one the machine printed, the line is the
  # plain one this script writes, under the same group, and the key the machine presents
  # is the one already trusted for the address. A name given with --name is a request for
  # that name, so it is refused below as before.
  owner_line=$(awk -v n="$owner" '$1 == (n "") {print $1, $2, NF; exit}' "$inventory")
  if [[ $name_pasted == yes && $trusted_matches == yes && "$owner_line" == "$owner ansible_host=$address 2" &&
        $(section_of "$owner") == "$group" ]]; then
    check_inventory "$owner" yes
    check_ping "$owner" existing
    echo "Already present as $owner: $address is in $inventory under that name and its verified key is trusted; nothing changed."
    echo "The machine calls itself $name. To list it under that name instead, retire $owner first: sudo bash controller/remove-target.sh --name $owner"
    exit 0
  fi
  echo "Inventory already lists $address as $owner. If $owner is an earlier machine at that address, retire it first: sudo bash controller/remove-target.sh --name $owner"
  exit 1
fi
if [[ -n "$trusted" && $trusted_matches == no ]]; then
  echo "Known-hosts already contains a different key for $address. After verifying why its key changed,"
  echo "remove the old entry and give the rewritten file back to the service before re-adding:"
  echo "  sudo ssh-keygen -R $address -f $known_hosts"
  echo "  sudo chown root:semaphore $known_hosts && sudo chmod 0640 $known_hosts"
  exit 1
fi

scan=$(mktemp)
ssh-keyscan -T 10 -t ed25519,rsa,ecdsa -- "$address" > "$scan" 2>/dev/null || true
[[ -s "$scan" ]] || { echo "No SSH host key received from $address."; exit 1; }
matched=$(mktemp)
while read -r line; do
  [[ -n "$line" && "$line" != \#* ]] || continue
  if printf '%s\n' "$line" | ssh-keygen -lf - | grep -qF -- " $fingerprint "; then
    printf '%s\n' "$line" >> "$matched"
  fi
done < "$scan"
if [[ ! -s "$matched" ]]; then
  echo "No scanned key matched $fingerprint. Scanned fingerprints (unverified):"
  ssh-keygen -lf "$scan" | awk '{print "  " $2 " " $4}'
  exit 1
fi

# A machine keeps its host keys under every address and name. So a key that is here already is
# the same machine, which could be in Prod, or a clone, which SSH cannot tell from the first.
# Every key it offers counts: the fingerprint given can be of another type than the trusted key.
offered=$fingerprint$'\n'$(ssh-keygen -lf "$scan" 2>/dev/null | awk '{print $2}' || true)
inventories=("$inventory")
[[ ! -f $prod ]] || inventories+=("$prod")
while read -r environment other other_address; do
  [[ $other != "$name" ]] || continue
  known=$({ ssh-keygen -F "$other_address" -f "$known_hosts" | grep -v '^#' | ssh-keygen -lf - | awk '{print $2}'; } 2>/dev/null || true)
  if [[ -z $known ]] || ! grep -qxF -- "$known" <<< "$offered"; then continue; fi
  ssh_unit=sshd
  [[ $group != ubuntu ]] || ssh_unit=ssh
  echo "$address answers with the SSH host key of $other ($other_address), which is in $environment. Nothing was changed on this controller."
  echo "The same machine needs no second entry. If its address changed, retire the old one first: sudo bash controller/remove-target.sh --name $other"
  echo "A clone needs host keys of its own. Run the first line at its console and the second here, then onboard it again, because its fingerprint is new:"
  echo "  sudo rm /etc/ssh/ssh_host_*; sudo ssh-keygen -A; sudo systemctl restart $ssh_unit"
  echo "  ssh-keygen -R $address"
  exit 1
done < <(awk -v prod="$prod" '
           {sub(/\r$/, "")}
           $1 !~ /^[#;]/ {for (i = 2; i <= NF; i++) if ($i ~ /^ansible_host=/) print (FILENAME == prod ? "Prod" : "Lab"), $1, substr($i, 14)}
         ' "${inventories[@]}")

# Check even a rebuilt target before trusting a replacement key.
check_inventory "$name" "$key_only"
if [[ $key_only == no && -f $prod ]]; then
  "${writer[@]}" "$python" -I - guard --lab-dir "$lab_dir" --candidate "$candidate" < "$here/move-target.py"
fi
# Publish trust first. A failed inventory replacement triggers finish above.
if [[ $trusted_matches != yes ]]; then
  new_key=$(mktemp "$known_dir/.add-key.XXXXXX")
  cat -- "$known_hosts" > "$new_key"
  if [[ -s $new_key && -n $(tail -c 1 -- "$new_key") ]]; then printf '\n' >> "$new_key"; fi
  cat -- "$matched" >> "$new_key"
  chown --reference="$known_hosts" -- "$new_key"
  chmod --reference="$known_hosts" -- "$new_key"
  if command -v selinuxenabled >/dev/null && selinuxenabled; then
    chcon --reference="$known_hosts" -- "$new_key"
  fi
  ln -- "$known_hosts" "$saved_key"
  linked=yes
  mv -fT -- "$new_key" "$known_hosts"
  new_key=''
fi
if [[ $key_only != yes ]]; then
  [[ ! -L $inventory && $("${writer[@]}" sha256sum -- "$inventory") == "$original_hash" ]] ||
    { echo "Inventory changed during the check. Retry with the latest file."; exit 1; }
  "${writer[@]}" mv -fT -- "$candidate" "$inventory"
  candidate=''
fi
if [[ $linked == yes ]]; then
  linked=no
  rm -f -- "$saved_key"
fi
check_ping "$name" added
if [[ $key_only == yes ]]; then
  echo "Trusted the verified host key of $name ($address), which $inventory already lists."
else
  echo "Added $name ($address) to $inventory under [$group] and trusted its verified host key."
fi
echo "Next: run the Ping template, which covers every host in the lab group. If $name fails with Permission denied (publickey),"
echo "svc_ansible on $name lacks the key 'sudo cat /etc/semaphore/svc_ansible.pub' shows; if sudo asks for a"
echo "password, give Semaphore the targets' sudo password: sudo python3.12 controller/lab-sudo.py"
# The one command says this itself, once for all of its machines.
if [[ $batch == no && $key_only == no && -f "$lab_dir/inventories/prod.ini" ]]; then
  echo "$name is in Lab now, so scheduled Lab jobs reach it. Move it to Prod when it is in use: python3.12 -I controller/move-target.py"
fi
