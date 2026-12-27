#!/usr/bin/env bash
# Bring the Ansible runtime, the Semaphore program and Semaphore's settings of a
# controller that either installer made up to this copy of the guide.
# controller/update-controller.sh updates the lab folder and the Semaphore project;
# these live outside both, so it leaves them alone and names this script when they
# are older.
# Usage: sudo bash controller/update-runtime.sh [--plan | --apply] [--force]
#
# No arguments or --plan: show what is older than this copy and change nothing.
# --apply changes only what the plan lists:
#   - /opt/ansible-venv: installs the versions requirements-controller.txt pins, in
#     place. A controller installed from v1.1.0 or v1.2.0 has ansible-core 2.20.8. The
#     list of what was installed is saved first; if the installation fails, those
#     versions are installed again. Packages you added yourself are kept.
#   - /etc/semaphore/config.json: adds two SSH settings to ANSIBLE_SSH_ARGS. Connection
#     reuse, which controllers installed before v1.8.0 lack, lets a job log in to a
#     host once instead of once per task. The connection check, new in v1.17.0, ends
#     a job two minutes after a machine stops answering; without it the job, and every
#     job behind it, waits 15 minutes to two hours. The file as it was is saved first.
#   - /usr/local/bin/semaphore: installs the Semaphore release this copy pins, after
#     checking its SHA-256. The database and the earlier program are saved first; if
#     the new release does not start, both are put back.
#   - on Ubuntu, PostgreSQL's unit: makes it start Semaphore too. Ubuntu stops that unit
#     to update PostgreSQL, and Semaphore with it; on a controller installed before
#     v1.17.0 Semaphore then stayed stopped.
# What it saves is root-only, under /root/ansible-lab-update/.
#
# Semaphore is stopped while the first three change and started again afterwards,
# usually within a minute; the last one needs no stop. The readiness check runs at the
# end. While a Semaphore task runs (ansible-playbook as the semaphore account), what
# needs Semaphore stopped is refused and nothing is changed, because the stop would end
# that task; --force goes ahead anyway. It does not change PostgreSQL's version, the lab
# folder, the inventory or keys. Running it again changes nothing.
set -euo pipefail
umask 077

# Print the comment block at the top of this file.
usage() { sed -n '2,/^[^#]/{/^#/p}' "$0"; }

mode=--plan force='' hint='' selected=''
for argument in "$@"; do
  case "$argument" in
    --help|-h) usage; exit 0 ;;
    --plan|--apply)
      [[ -z $selected || $selected == "$argument" ]] || { usage; exit 2; }
      selected=$argument; mode=$argument ;;
    --force) force=1 ;;
    # For update-controller.sh: a few lines when something is older, otherwise nothing.
    --hint) hint=1 ;;
    *) usage; exit 2 ;;
  esac
done
[[ $(id -u) == 0 ]] || { echo 'Run it with sudo on the controller.' >&2; exit 1; }
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(cd -- "$script_dir/.." && pwd)
# The pinned Semaphore release and its download; sourcing it runs nothing.
# shellcheck source=controller-common.sh
source "$script_dir/controller-common.sh"
requirements=$repo_dir/requirements-controller.txt
pip=/opt/ansible-venv/bin/pip
config=/etc/semaphore/config.json
saved=/root/ansible-lab-update
semaphore=/usr/local/bin/semaphore
cluster=postgresql@16-main.service
reuse='-o ControlMaster=auto -o ControlPersist=60s'
alive='-o ServerAliveInterval=15 -o ServerAliveCountMax=8'

if [[ ! -x $pip || ! -f $config ]]; then
  [[ -z $hint ]] || exit 0
  echo "No /opt/ansible-venv or $config here: this controller was not made by the guide's installer."
  exit 1
fi
[[ -f $requirements ]] || { echo "Missing $requirements; run this from a complete copy of the guide."; exit 1; }

# One line per pinned package whose installed version differs: NAME INSTALLED PINNED, with
# "missing" for one that is absent. Lines that start with "+" name packages the pins do
# not cover, which stay as they are.
compare_runtime() {
  "$pip" --disable-pip-version-check freeze 2>/dev/null | python3 -I -c '
import re, sys

def key(name):
    return re.sub(r"[-_.]+", "-", name).lower()

pins = {}
for line in open(sys.argv[1]):
    line = line.split("#")[0].strip()
    if not line:
        continue
    match = re.fullmatch(r"([A-Za-z0-9._-]+)==([A-Za-z0-9.!+_-]+)", line)
    if not match:
        sys.exit("requirements-controller.txt has a line this script cannot read: " + line)
    pins[key(match[1])] = match.groups()
installed, other = {}, []
for line in sys.stdin:
    line = line.strip()
    match = re.fullmatch(r"([A-Za-z0-9._-]+)==(\S+)", line)
    if match:
        installed[key(match[1])] = match[2]
    elif line:
        other.append(line.split()[0])
for name, (shown, version) in pins.items():
    have = installed.get(name)
    if have != version:
        print(shown, have or "missing", version)
for name in sorted(set(installed) - set(pins)) + other:
    print("+", name)
' "$requirements"
}

# Which of the two SSH settings ANSIBLE_SSH_ARGS lacks: "both", "reuse", "alive" or "none".
# "absent" when config.json has no ANSIBLE_SSH_ARGS of the installer's form to add them to.
ssh_settings_state() {
  python3 -I -c '
import json, sys
try:
    arguments = json.load(open(sys.argv[1]))["env_vars"]["ANSIBLE_SSH_ARGS"]
except (KeyError, TypeError, ValueError):
    arguments = None
if not isinstance(arguments, str) or "UserKnownHostsFile=" not in arguments:
    print("absent")
else:
    reuse = "ControlMaster" in arguments or "ControlPersist" in arguments
    alive = "ServerAliveInterval" in arguments
    print({(True, True): "none", (False, True): "reuse", (True, False): "alive", (False, False): "both"}[reuse, alive])
' "$config"
}

# "current", "older VERSION" when this copy pins a newer release, "newer VERSION", or
# "unknown" when the program or its database is not the one the installer set up.
semaphore_state() {
  local version
  version=$("$semaphore" version 2>/dev/null | grep -oE '^v?[0-9]+\.[0-9]+\.[0-9]+' | tr -d v) || version=
  if [[ -z $version ]] || ! python3 -I -c '
import json, sys
database = json.load(open(sys.argv[1])).get("postgres", {})
sys.exit(not (database.get("name") == database.get("user") == "semaphore" and database.get("host") == "127.0.0.1:5432"))
' "$config" 2>/dev/null; then
    echo unknown
  elif [[ $version == "$semaphore_version" ]]; then
    echo current
  elif [[ $(printf '%s\n' "$version" "$semaphore_version" | sort -V | head -n 1) == "$version" ]]; then
    echo "older $version"
  else
    echo "newer $version"
  fi
}

# Whether a PostgreSQL package update leaves Semaphore stopped: "missing", "set", or "no
# need". Ubuntu's package stops the cluster unit and starts it again. Semaphore requires
# that unit, so it stops too, and starts again only where that unit wants it. Enterprise
# Linux's package restarts its unit, postgresql.service, and systemd restarts Semaphore
# with it. A Semaphore that is not enabled is not meant to start by itself.
start_state() {
  if [[ " $(systemctl show --property=Requires --value semaphore.service) " != *" $cluster "* ]] ||
     ! systemctl is-enabled --quiet semaphore; then
    echo 'no need'
  elif [[ " $(systemctl show --property=WantedBy --value semaphore.service) " == *" $cluster "* ]]; then
    echo 'set'
  else
    echo missing
  fi
}

compared=$(compare_runtime) || { echo "Could not compare /opt/ansible-venv with $requirements."; exit 1; }
changes=$(printf '%s\n' "$compared" | grep -v -e '^+' -e '^$' || true)
added=$(printf '%s\n' "$compared" | sed -n 's/^+ //p')
ssh_lacks=$(ssh_settings_state)
semaphore_now=$(semaphore_state)
start_now=$(start_state)
core_now=$(printf '%s\n' "$changes" | awk '$1 == "ansible-core" {print $2 " installed, " $3 " pinned"}')
# What cannot change under a running Semaphore.
stops=''
if [[ -n $changes || $ssh_lacks == @(both|reuse|alive) || $semaphore_now == older* ]]; then stops=1; fi

if [[ -n $hint ]]; then
  [[ -n $stops || $start_now == missing ]] || exit 0
  echo 'Also older than this copy of the guide, and left alone by update-controller.sh:'
  [[ -z $changes ]] || echo "  Ansible runtime /opt/ansible-venv: ${core_now:-$(printf '%s\n' "$changes" | wc -l) pinned package(s) differ}"
  [[ $semaphore_now != older* ]] || echo "  Semaphore: ${semaphore_now#older } installed, $semaphore_version pinned"
  [[ $ssh_lacks != @(both|reuse) ]] || echo '  SSH connection reuse for Semaphore jobs: not set'
  [[ $ssh_lacks != @(both|alive) ]] || echo '  SSH connection check for Semaphore jobs: not set'
  [[ $start_now != missing ]] || echo "  Semaphore's start after a PostgreSQL update: not set"
  echo 'To see and apply those: sudo bash controller/update-runtime.sh'
  exit 0
fi

echo "This copy of the guide -> the controller's Ansible runtime, Semaphore and its settings"
if [[ -n $changes ]]; then
  echo "  Ansible runtime /opt/ansible-venv, packages to install at the pinned version: $(printf '%s\n' "$changes" | wc -l)"
  printf '%s\n' "$changes" | awk '{print "    " $1 " " $2 " -> " $3}'
else
  echo '  Ansible runtime /opt/ansible-venv: every pinned package is at its pinned version.'
fi
if [[ -n $added ]]; then
  echo "  Packages you added, kept as they are: $(printf '%s\n' "$added" | wc -l)"
  printf '%s\n' "$added" | sed 's/^/    /'
fi
case $semaphore_now in
  current) echo "  Semaphore: at the pinned release, $semaphore_version." ;;
  older*) echo "  Semaphore ${semaphore_now#older } -> $semaphore_version; its database is saved first." ;;
  newer*) echo "  Semaphore ${semaphore_now#newer } is newer than the $semaphore_version this copy pins; left alone." ;;
  unknown) echo "  Semaphore: $semaphore or its database is not as the installer set it up; left alone." ;;
esac
if [[ $ssh_lacks == absent ]]; then
  echo "  SSH settings for Semaphore jobs: $config has no ANSIBLE_SSH_ARGS of the installer's form; left alone."
else
  for setting in 'reuse:SSH connection reuse' 'alive:SSH connection check'; do
    if [[ $ssh_lacks == @(both|"${setting%%:*}") ]]; then
      echo "  ${setting#*:} for Semaphore jobs: to add to ANSIBLE_SSH_ARGS in $config."
    else
      echo "  ${setting#*:} for Semaphore jobs: already set."
    fi
  done
fi
case $start_now in
  set) echo "  Semaphore's start after a PostgreSQL update: already set." ;;
  missing) echo "  Semaphore's start after a PostgreSQL update: to add to $cluster; without it Semaphore stays stopped." ;;
esac
if [[ -z $stops && $start_now != missing ]]; then
  echo 'Nothing to do: all of it matches this copy of the guide.'
  exit 0
fi
if [[ $mode == --plan ]]; then
  if [[ -n $stops ]]; then
    echo 'Plan only. Run again with --apply to make these changes; Semaphore stops while they are made.'
  else
    echo 'Plan only. Run again with --apply to make this change; Semaphore keeps running.'
  fi
  exit 0
fi

# Stopping Semaphore stops every task it runs, which can leave a host half changed.
if [[ -n $stops && -z $force ]] && pgrep -u semaphore -f ansible-playbook >/dev/null; then
  echo 'A Semaphore task is running (ansible-playbook as the semaphore account). These changes'
  echo 'need Semaphore stopped, and that would stop the task. Nothing was changed: run this'
  echo 'again once the task has finished, or add --force to go ahead anyway.'
  exit 1
fi

# Downloaded and checked while Semaphore still runs.
if [[ $semaphore_now == older* ]] && ! controller_fetch_semaphore; then
  echo "Could not download Semaphore $semaphore_version. Nothing was changed."
  exit 1
fi

# runuser's accounts cannot enter an administrator's home folder.
cd /
[[ -z $stops ]] || install -d -m 0700 "$saved"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
was_active=no stopped=''
if systemctl is-active --quiet semaphore; then was_active=yes; fi
start_again() {
  stopped=''
  if [[ $was_active == yes ]]; then systemctl start semaphore || echo 'Semaphore did not start; see sudo journalctl -u semaphore.'; fi
}
# A full disk or a lost SSH session can end this script anywhere: it does not leave Semaphore stopped.
trap '[[ -z $stopped ]] || start_again' EXIT
answers() {
  local attempt
  for attempt in {1..30}; do
    # Never through a proxy that the machine's environment names.
    if curl --noproxy '*' -fs -o /dev/null http://127.0.0.1:3000/api/ping; then return 0; fi
    # A program that ended does not come back by waiting for it.
    if [[ $attempt -gt 3 ]] && ! systemctl is-active --quiet semaphore; then return 1; fi
    sleep 1
  done
  return 1
}
put_semaphore() {
  install -m 0755 "$1" "$semaphore" || return
  if command -v restorecon >/dev/null; then restorecon -F "$semaphore"; fi
}
# The program and the database as they were: the only way back that does not depend
# on what the new release did to the database.
earlier_semaphore_again() {
  echo "Semaphore $semaphore_version $1; putting ${semaphore_now#older } and its database back."
  # From here on only a complete way back starts it.
  stopped=''
  systemctl stop semaphore || true
  if put_semaphore "$old_program" &&
     runuser -u postgres -- dropdb --if-exists semaphore &&
     runuser -u postgres -- createdb -T template0 -O semaphore semaphore &&
     runuser -u postgres -- pg_restore --exit-on-error --dbname semaphore < "$old_database"; then
    start_again
    echo "Semaphore ${semaphore_now#older } is back, with its database as it was. The rest of the update stays."
  else
    echo "Could not put them back, so Semaphore stays stopped. They are saved as $old_program"
    echo "and $old_database. Once the cause is fixed, use the commands of docs/controller-update.md,"
    echo '"If it fails, or you want to go back".'
  fi
  exit 1
}
if [[ -n $stops ]]; then
  stopped=1
  systemctl stop semaphore
fi

if [[ -n $changes ]]; then
  before=$saved/ansible-venv-before-$stamp.txt
  "$pip" --disable-pip-version-check freeze > "$before"
  echo "Installed packages as they were: $before"
  # The service reads the environment as another account: files must not be root-only.
  if ! (umask 022 && "$pip" install --disable-pip-version-check --requirement "$requirements"); then
    echo 'Installing the pinned versions failed; installing the earlier versions again.'
    if (umask 022 && "$pip" install --disable-pip-version-check --requirement "$before"); then
      echo 'The earlier versions are back. Nothing else was changed.'
    else
      echo "Could not put the earlier versions back. Once the cause is fixed, run:"
      echo "  sudo $pip install --requirement $before"
    fi
    chmod -R go+rX /opt/ansible-venv
    start_again
    exit 1
  fi
  chmod -R go+rX /opt/ansible-venv
  left=$(compare_runtime | grep -v -e '^+' -e '^$' || true)
  if [[ -n $left ]]; then
    echo 'pip finished, but these packages are still not at their pinned version:'
    printf '%s\n' "$left" | awk '{print "  " $1 " " $2 " (pinned " $3 ")"}'
    echo "The earlier list is in $before."
    start_again
    exit 1
  fi
  echo "Ansible runtime updated: $(printf '%s\n' "$changes" | wc -l) package(s) are now at their pinned version."
fi

if [[ $ssh_lacks == @(both|reuse|alive) ]]; then
  before=$saved/semaphore-config-before-$stamp.json
  install -m 0600 "$config" "$before"
  echo "Semaphore's configuration as it was (holds secrets, root-only): $before"
  case $ssh_lacks in both) add="$reuse $alive" ;; reuse) add=$reuse ;; alive) add=$alive ;; esac
  python3 -I - "$config" "$add" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
config = json.loads(p.read_text())
config["env_vars"]["ANSIBLE_SSH_ARGS"] = sys.argv[2] + " " + config["env_vars"]["ANSIBLE_SSH_ARGS"]
p.write_text(json.dumps(config, indent=2) + "\n")
PY
  chown root:semaphore "$config"
  chmod 0640 "$config"
  echo "Added to ANSIBLE_SSH_ARGS: $add"
fi

if [[ $semaphore_now == older* ]]; then
  old_program=$saved/semaphore-${semaphore_now#older }-$stamp
  old_database=$saved/semaphore-db-before-$stamp.dump
  if ! runuser -u postgres -- pg_dump --format=custom semaphore > "$old_database"; then
    rm -f -- "$old_database"
    echo "Could not save Semaphore's database, so Semaphore stays at ${semaphore_now#older }."
    start_again
    exit 1
  fi
  install -m 0700 "$semaphore" "$old_program"
  echo "Semaphore's program and database as they were (the database holds secrets, root-only):"
  echo "  $old_program"
  echo "  $old_database"
  put_semaphore "$cache/semaphore" || earlier_semaphore_again 'could not be installed'
  runuser -u semaphore -- "$semaphore" migrate --config "$config" >/dev/null ||
    earlier_semaphore_again 'could not prepare the database'
  if [[ $was_active == yes ]]; then
    if ! systemctl start semaphore || ! answers; then earlier_semaphore_again 'did not start'; fi
  fi
  stopped=''
  echo "Semaphore updated: ${semaphore_now#older } -> $semaphore_version."
elif [[ -n $stops ]]; then
  start_again
fi

if [[ $start_now == missing ]]; then
  systemctl add-wants --quiet "$cluster" semaphore.service
  echo "Added: $cluster starts Semaphore too, so a PostgreSQL update no longer leaves it stopped."
fi
if [[ $was_active == no ]]; then
  echo 'Semaphore was stopped before this ran and is still stopped; start it with sudo systemctl start semaphore.'
  exit 0
fi
answers || true
if readiness=$(python3.12 "$script_dir/check-controller.py"); then
  echo 'Updated. The readiness check passed.'
else
  echo 'Updated, but the readiness check does not pass:'
  printf '%s\n' "$readiness" | python3 -I -c '
import json, sys
try:
    checks = json.load(sys.stdin)["checks"]
except (KeyError, TypeError, ValueError):
    checks = {}
for name, passed in checks.items():
    if not passed:
        print("  " + name)'
  echo 'For all of it: sudo python3.12 controller/check-controller.py'
  exit 1
fi
