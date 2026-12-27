#!/usr/bin/env bash
# Prepare machines that already exist for the guide's automation account and add
# them to the lab inventory, in one command on the controller.
# Usage: bash controller/onboard-target.sh ADMIN@ADDRESS [ADMIN@ADDRESS ...]
#            [--name NAME] [--keep-password] [--extra-key FILE] [--lab-dir /opt/ansible-lab]
#
# Run it as your administrator account, without sudo, in the guide's folder. For
# each machine it copies onboard/existing/onboard-linux.sh and the service key
# there over SSH as that machine's administrator, runs the script with sudo, and
# gives the lines it prints to add-target.sh --from-info, which checks them and
# adds the machine with its verified host key. It asks once for the sudo password
# that svc_ansible gets on these machines and sends only its hash; with
# --keep-password it leaves the password each account already has.
#
# SSH asks you to confirm a machine's host key the first time it connects.
# Compare the RSA fingerprint it shows with the one on the machine's console:
#   sudo ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub
# and answer yes only when they are the same. The fingerprint that add-target.sh
# then trusts for Semaphore is read over that verified connection, and it uses
# the address you typed here, not one the machine reports.
#
# --name NAME        the inventory name, for one machine: needed when its hostname
#                    is one the inventory reserves, such as localhost or ubuntu, or
#                    is that of another machine in it
# --keep-password    do not ask for a sudo password; keep each account's own
# --extra-key FILE   also authorize the public key in FILE for svc_ansible, such as
#                    your own key for the command-line lessons; repeat it for more.
#                    The account's authorized keys become exactly the service key
#                    and these, so give them on every run for that machine.
# --lab-dir DIR      a lab folder other than /opt/ansible-lab
# Running it again for a machine is safe: the script reports what is unchanged,
# and add-target.sh says "Already present". Any administrator who may use sudo here
# can run it, from a copy of the guide of their own.
set -euo pipefail
umask 077
# Match bytes: in a UTF-8 locale, [A-Za-z] also matches other alphabets' look-alike letters.
export LC_ALL=C

usage() { sed -n '2,/^[^#]/{/^#/p}' "$0"; }
stop() { echo "$*" >&2; exit 1; }

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
onboard_script=$here/../onboard/existing/onboard-linux.sh
service_key=/etc/semaphore/svc_ansible.pub

targets=() extra_keys=() name='' lab_dir='' keep_password=no
while [[ $# -gt 0 ]]; do
  case "$1" in
    --name|--lab-dir|--extra-key)
      [[ $# -ge 2 && -n $2 && $2 != -* ]] || { echo "$1 needs a value."; exit 2; }
      case "$1" in
        --name) name=$2 ;;
        --lab-dir) lab_dir=$2 ;;
        --extra-key) extra_keys+=("$2") ;;
      esac
      shift ;;
    --keep-password) keep_password=yes ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "Unknown option: $1"; exit 2 ;;
    *) targets+=("$1") ;;
  esac
  shift
done
[[ ${#targets[@]} -gt 0 ]] || { usage; exit 2; }
[[ -z $name || ${#targets[@]} -eq 1 ]] || { echo '--name names one machine; give one ADMIN@ADDRESS with it.'; exit 2; }
[[ -z $name || $name =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo 'The name must be a plain hostname-like token.'; exit 2; }
# Reject an explicit reserved alias before touching the machine, even before Prod is set up.
reserved='^(localhost|127[.]0[.]0[.]1|all|ungrouped|lab|ubuntu|enterprise_linux|prod|prod_ubuntu|prod_enterprise_linux)[.]*$'
if [[ ${name,,} =~ $reserved ]]; then
  echo "Reserved inventory name $name. Choose a different --name."
  exit 2
fi
declare -A destinations=()
for target in "${targets[@]}"; do
  # These end up in ssh's and add-target.sh's arguments: plain tokens only. An Entra ID
  # login has an @ of its own; ssh and scp take the address after the last one, as this does.
  [[ $target =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*(@[A-Za-z0-9.-]+)?@[A-Za-z0-9:][A-Za-z0-9.:-]*$ ]] ||
    { echo "Give each machine as ADMIN@ADDRESS, the administrator's login and an IP address or DNS name: $target"; exit 2; }
  [[ ${target%@*} != svc_ansible ]] ||
    { echo 'Log in as the machine'"'"'s administrator, not as svc_ansible, the account this prepares.'; exit 2; }
  address=${target##*@}
  # One colon is a port; an IPv6 address has more.
  [[ $address != *:* || $address == *:*:* ]] ||
    { echo "The guide reaches SSH on port 22 only; give the address without a port: $target"; exit 2; }
  if [[ -n ${destinations[${address,,}]:-} ]]; then
    echo "Repeated address $address in this batch. Give each destination once. Nothing was changed."
    exit 2
  fi
  destinations[${address,,}]=yes
done
[[ $(id -u) != 0 ]] || stop 'Run it as your administrator account, without sudo: it uses your SSH keys and known hosts, and asks for sudo where it needs it.'
[[ -f $onboard_script ]] || stop "Missing $onboard_script; run this from a complete copy of the guide."
for tool in ssh scp ssh-keygen sudo; do
  command -v "$tool" >/dev/null || stop "This needs $tool."
done

# Check the entire batch before the first SSH connection. Keep moves out until
# add-target.sh finishes, including a first move that would create prod.ini.
folder=${lab_dir:-/opt/ansible-lab}
# The commands this script prints need the same lab folder.
lab_option='' as_owner=() prod=''
[[ -z $lab_dir ]] || printf -v lab_option ' --lab-dir %q' "$lab_dir"
if [[ -d $folder ]]; then
  # One administrator owns the lab folder, and the others cannot read it. For them this check
  # goes through sudo, without the lock; add-target.sh takes its own and checks again.
  owner=$(stat -c %U -- "$folder")
  if [[ $owner != "$(id -un)" ]]; then
    echo "$folder belongs to $owner, so looking into it needs sudo on this controller."
    as_owner=(sudo -u "$owner" --)
  fi
  if [[ -r $folder ]]; then
    exec 9<"$folder"
    flock -s -w 120 9 || stop "Another process is moving targets in $folder. Retry when it finishes."
  fi
  # shellcheck disable=SC2016  # expanded by the inner shell
  prod=$("${as_owner[@]}" bash -c 'cd -- "$1/inventories" || exit
    for f in prod.ini .move-pending all; do [[ ! -e $f && ! -L $f ]] || echo "$f"; done' bash "$folder") ||
    stop "Could not look into $folder as $owner. Nothing was changed."
  if [[ -n $prod ]]; then
    guard=(guard --lab-dir "$folder")
    [[ -z $name ]] || guard+=(--name "$name")
    for target in "${targets[@]}"; do guard+=(--address "${target##*@}"); done
    python=python3.12
    command -v "$python" >/dev/null || python=python3
    # The owner may not be able to read this copy of the guide, so this shell opens the helper.
    "${as_owner[@]}" "$python" -I - "${guard[@]}" < "$here/move-target.py" ||
      stop "None of these machines was onboarded: ${targets[*]}"
  fi
fi

work=$(mktemp -d)
masters=()
cleanup() {
  local target
  for target in "${masters[@]}"; do
    ssh -o ControlPath="$work/%C" -O exit "$target" 2>/dev/null || true
  done
  rm -rf "$work"
}
trap cleanup EXIT

# The key Semaphore logs in with, read from its source rather than from a copy that
# an earlier installation may have left in a home folder.
echo "Reading the service key $service_key, which needs sudo on this controller."
# One key per line, each line ended: a file without a final newline must not run into the next key.
key_lines() { awk '{ sub(/\r$/, "") } NF' < "$1"; }
# shellcheck disable=SC2024  # the copy is this account's own file; only the read needs root
sudo cat "$service_key" > "$work/service-key" || stop "Could not read $service_key. Was this controller made by the guide's installer?"
ssh-keygen -l -f "$work/service-key" >/dev/null 2>&1 || stop "$service_key is not a public key ssh-keygen can read."
key_lines "$work/service-key" > "$work/svc_ansible.pub"
# The script on the machine replaces the account's keys with exactly this list.
for extra_key in "${extra_keys[@]}"; do
  [[ -f $extra_key && -r $extra_key ]] || stop "Cannot read the key file $extra_key."
  ssh-keygen -l -f "$extra_key" >/dev/null 2>&1 || stop "$extra_key is not a public key ssh-keygen can read."
  grep -q 'PRIVATE KEY' -- "$extra_key" && stop "$extra_key is a private key; give its .pub file."
  key_lines "$extra_key" >> "$work/svc_ansible.pub"
done

script_options=(--keys svc_ansible.pub)
files=("$onboard_script" "$work/svc_ansible.pub")
if [[ $keep_password == no ]]; then
  [[ -t 0 ]] || stop 'Run it from a terminal to be asked for the sudo password, or pass --keep-password.'
  command -v openssl >/dev/null || stop 'This needs openssl to hash the sudo password.'
  echo 'The sudo password that svc_ansible gets on these machines: the one shared lab password.'
  echo 'If Semaphore has it already, type exactly that one. For the first machine choose it now,'
  echo 'and save it in your password manager.'
  IFS= read -rs -p 'Sudo password for svc_ansible, 12 characters or more: ' first || stop 'No password was entered.'
  echo
  IFS= read -rs -p 'The same password again: ' second || stop 'No password was entered.'
  echo
  [[ $first == "$second" ]] || stop 'The two entries differ; nothing was changed. Run it again.'
  # Characters, not bytes, as the bootstrap playbook counts them.
  [[ $(printf '%s' "$first" | LC_ALL=C.UTF-8 wc -m) -ge 12 ]] || stop 'The password has fewer than 12 characters; nothing was changed.'
  # On standard input, so that the password never appears in a command line.
  printf '%s' "$first" | openssl passwd -6 -stdin > "$work/sudo-password.hash" || stop 'openssl could not hash the password.'
  first='' second=''
  script_options+=(--password-hash-file sudo-password.hash)
  files+=("$work/sudo-password.hash")
fi

failed=() added=() fresh=() existing=() prepared=() expected=()
# For the summary: the machine, and why it is not finished.
not_finished() { failed+=("$target: $1"); }
for target in "${targets[@]}"; do
  address=${target##*@}
  echo
  echo "=== $target"
  ssh_options=(-o ControlMaster=auto -o ControlPath="$work/%C" -o ControlPersist=120 -o StrictHostKeyChecking=ask)
  known=yes
  if ! ssh-keygen -F "$address" >/dev/null 2>&1; then
    known=no
    echo "This account has not connected to $address before. SSH shows its RSA key fingerprint next."
    echo 'Compare it with the machine'"'"'s console, sudo ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub,'
    echo 'and answer yes only when they are the same.'
    # The RSA key, so that the fingerprint is the one the console command and add-target.sh use.
    # shellcheck disable=SC2054  # one option value, with its own comma
    ssh_options+=(-o HostKeyAlgorithms=rsa-sha2-512,rsa-sha2-256)
  fi
  # One connection for the three steps, so a password login is typed once. The
  # folder's name is the machine's answer: accept only what mktemp prints.
  # sh -c, because an administrator's login shell need not be a POSIX shell.
  status=0
  remote_dir=$(ssh "${ssh_options[@]}" "$target" "sh -c 'umask 077 && mktemp -d /tmp/ansible-onboard.XXXXXXXXXX'") || status=$?
  # ssh ends with 255 for a fault of its own, and otherwise as the command there did.
  if [[ $status == 255 ]]; then
    echo "Could not log in to $target; SSH's message above says why."
    if [[ $known == yes ]]; then
      # An earlier machine at this address can also be in the inventory, with a key that Semaphore trusts.
      # shellcheck disable=SC2016  # awk interprets the fields
      listed=$("${as_owner[@]}" awk -v a="ansible_host=$address" \
        '$1 !~ /^[#;]/ {for (i = 2; i <= NF; i++) if ($i == a) {print $1; exit}}' "$folder/inventories/lab.ini" 2>/dev/null) || listed=''
      if [[ -n $listed ]]; then
        echo "When it says that the host's identification has changed: the inventory lists $address as $listed."
        echo "If $listed is gone or was rebuilt, run this and start again, with --name $listed where the name should stay:"
        echo "  sudo bash controller/remove-target.sh --name $listed$lab_option"
      else
        echo "When it says that the host's identification has changed, and a new machine has this address now, run this and start again:"
      fi
      echo "  ssh-keygen -R $address"
    fi
    not_finished "could not log in; SSH's message is above, under === $target"; continue
  fi
  masters+=("$target")
  if [[ $status != 0 ]]; then
    echo "Logged in to $target, but could not make a folder in its /tmp; the message above says why, such as a full disk."
    not_finished "could not make a folder in its /tmp; the message is above, under === $target"; continue
  fi
  remote_dir=${remote_dir%$'\r'}
  if ! [[ $remote_dir =~ ^/tmp/ansible-onboard\.[A-Za-z0-9]{10}$ ]]; then
    echo "$target did not return the expected temporary folder name. No files copied."
    not_finished 'did not return the expected temporary folder name'; continue
  fi
  # Only remove onboarding files. Leave unexpected files and links to other folders alone.
  remote_cleanup="if [ -L $remote_dir ]; then exit 1; elif [ -d $remote_dir ]; then cd $remote_dir"
  remote_cleanup+=" && rm -f -- sudo-password.hash svc_ansible.pub onboard-linux.sh"
  remote_cleanup+=" && cd / && rmdir -- $remote_dir; fi"
  retry_cleanup="sh -c '$remote_cleanup'"
  # scp splits its destination at the first colon: an IPv6 address goes in brackets.
  copy_to=$target
  [[ $address != *:* ]] || copy_to="${target%@*}@[$address]"
  if ! scp -q -o ControlPath="$work/%C" "${files[@]}" "$copy_to:$remote_dir/"; then
    echo "Could not copy the script to $target; scp's message above says why, such as a full disk."
    ssh -o BatchMode=yes "${ssh_options[@]}" "$target" "$retry_cleanup" || echo "Check $remote_dir on $target."
    not_finished "could not copy the script to it; scp's message is above, under === $target"; continue
  fi
  # The script runs in its folder, so the options name the files without a path.
  # SSH_CONNECTION starts with this controller's address as the machine sees it.
  # Clean up on script exit, Ctrl-C at the sudo prompt and connection loss.
  # A cleanup failure also stops enrollment so an administrator can review it.
  remote_command="sh -c 'cleanup() { $remote_cleanup; }; trap \"cleanup; exit 130\" HUP INT TERM; [ ! -L $remote_dir ] && cd $remote_dir && sudo bash onboard-linux.sh ${script_options[*]} --controller-address \"\${SSH_CONNECTION%% *}\"; status=\$?; cleanup || exit 1; exit \$status'"
  # -t gives sudo on the machine a terminal for its own password prompt.
  status=0
  ssh -t "${ssh_options[@]}" "$target" "$remote_command" | tee "$work/output" || status=${PIPESTATUS[*]}
  if [[ $status != 0 ]]; then
    if [[ $status == 255* ]]; then
      echo "Lost the connection to $target; SSH's message above says why."
      result="lost the connection; SSH's message is above, under === $target"
    else
      echo "The script did not finish on $target; its last line above says why."
      result=$(tr -cd '[:print:]\n' < "$work/output" | grep -v '^ *$' | tail -n 1 || true)
      [[ $result != 'RESULT: OK' ]] || result="could not remove $remote_dir there"
    fi
    # Once more over the connection that is still open, in case the shell there was killed.
    ssh -o BatchMode=yes "${ssh_options[@]}" "$target" "$retry_cleanup" 2>/dev/null || echo "Check $remote_dir on $target."
    not_finished "${result#RESULT: FAILED: }"; continue
  fi
  tr -d '\r' < "$work/output" > "$work/output.clean"
  if [[ $(grep -v '^[[:space:]]*$' "$work/output.clean" | tail -n 1) != 'RESULT: OK' ]]; then
    echo "The script did not report RESULT: OK on $target; not adding it."
    not_finished 'the script there did not report RESULT: OK'; continue
  fi
  # Data for add-target.sh, which checks every value. The address is the one typed
  # here, and --name replaces the machine's own name.
  if [[ -n $name ]]; then
    grep -E '^(group|fingerprint)=' "$work/output.clean" > "$work/lines" || true
  else
    grep -E '^(name|group|fingerprint)=' "$work/output.clean" > "$work/lines" || true
  fi
  add_options=(--batch --from-info --address "$address")
  [[ -z $name ]] || add_options+=(--name "$name")
  [[ -z $lab_dir ]] || add_options+=(--lab-dir "$lab_dir")
  echo
  echo "Nothing to paste: this command passes those lines on. Adding $address on this controller, which needs sudo here:"
  # add-target.sh's closing hint is for a run by hand; this command ends with its own.
  # shellcheck disable=SC2024  # the administrator reads their own private file into sudo
  if sudo bash "$here/add-target.sh" "${add_options[@]}" < "$work/lines" 2>&1 | tee "$work/enrollment" | sed -e '/^Enrollment /d' -e '/^Next: run the Ping template/,$d'; then
    enrollment=$(grep -E '^Enrollment (added|existing) [A-Za-z0-9][A-Za-z0-9._-]*$' "$work/enrollment" || true)
    if [[ -z $enrollment || $enrollment == *$'\n'* ]]; then
      echo "Cannot verify the saved alias for $target. Check the installed helpers."
      not_finished 'add-target.sh did not confirm its inventory name'; continue
    fi
    expected+=(--expect "${enrollment##* }=$address")
    if [[ $enrollment == "Enrollment existing "* ]]; then existing+=("$target"); else fresh+=("$target"); fi
    added+=("$target")
  else
    prepared+=("$target")
    echo "$target is prepared, but add-target.sh did not add it; its message above says what it needs."
    [[ -n $name ]] || echo "If it asks for a name, run this again for that machine alone with --name NAME."
    # The first line that is neither the values nor a note about kept variables.
    result=$(grep -vE '^(Using name=|[^ ]+: (retained|encrypted) )' "$work/enrollment" | head -n 1 || true)
    not_finished "prepared, but not added: $result"
  fi
done

echo
[[ ${#added[@]} -eq 0 ]] || echo "Prepared and in the inventory: ${added[*]}"
[[ ${#fresh[@]} -eq 0 ]] || echo "Added or trust repaired: ${fresh[*]}"
[[ ${#existing[@]} -eq 0 ]] || echo "Already present: ${existing[*]}"
[[ ${#prepared[@]} -eq 0 ]] || echo "Prepared only: ${prepared[*]}"
selection=0
if [[ ${#expected[@]} -gt 0 ]]; then
  echo 'Checking which machines Ping selects, which needs sudo here:'
  sudo python3.12 -I "$here/check-inventory.py" --lab-dir "${lab_dir:-/opt/ansible-lab}" "${expected[@]}" || selection=1
fi
if [[ $selection != 0 ]]; then
  echo 'Inventory and trust saved for the enrolled machines. Correct the Ping selection before running jobs.' >&2
  printf 'Recheck without repeating onboarding\n  sudo python3.12 -I %q --lab-dir %q' "$here/check-inventory.py" "${lab_dir:-/opt/ansible-lab}" >&2
  printf ' %q' "${expected[@]}" >&2
  printf '\n' >&2
fi
if [[ -n $prod && ${#added[@]} -gt 0 ]]; then
  echo 'These machines are in Lab now, so scheduled Lab jobs reach them from the next run on. Move one that is in use to Prod:'
  echo "  python3.12 -I controller/move-target.py$lab_option"
fi
if [[ ${#failed[@]} -gt 0 ]]; then
  printf 'Not finished: %s\n' "${failed[@]}"
  exit 1
fi
[[ $selection == 0 ]] || exit 1
echo "Next, only if Semaphore does not have the sudo password yet: sudo python3.12 controller/lab-sudo.py$lab_option"
echo 'Then run the Ping and Baseline preview templates.'
