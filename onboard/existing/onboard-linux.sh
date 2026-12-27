#!/bin/bash
# Onboard an existing Linux VM for the guide's automation account. Run it as
# root on the VM itself: sudo bash onboard-linux.sh over SSH or at the console,
# or paste it into Azure Run Command (RunShellScript), which needs no SSH. It
# does on the VM what onboard/existing/bootstrap-existing-vm.yml does from the
# controller, and is safe to run again. docs/stage-2-existing-machines.md shows
# each way.
#
# It creates or completes svc_ansible, authorizes exactly the public keys below,
# installs the Python bindings the lessons need, writes the sudoers rule and the
# SSH drop-in of docs/manual-access.md, and checks both before SSH reloads, including that
# AllowUsers, AllowGroups, DenyUsers and DenyGroups let the account in. It prints
# the host-key fingerprints to compare with ssh-keyscan from the controller, and
# the lines to paste into controller/add-target.sh --from-info there to add this VM.
#
# Supported: Ubuntu 24.04, AlmaLinux, Oracle Linux, Rocky Linux and RHEL 9.

# Run Command starts scripts with /bin/sh, which is dash on Ubuntu.
if [ -z "${BASH_VERSION:-}" ]; then exec /bin/bash "$0" "$@"; fi

# 1. Replace the placeholder line with the key Semaphore logs in with: on a
#    controller made by either installer, the output of
#    sudo cat /etc/semaphore/svc_ansible.pub; on one set up by hand,
#    ~/.ssh/ansible_lab.pub. These keys replace the account's authorized keys,
#    so list every key it needs; your CLI key, if you use one, goes on a further
#    line. Keep the two END_OF_KEYS lines as they are.
PUBLIC_KEYS=$(cat <<'END_OF_KEYS'
REPLACE_WITH_AUTOMATION_PUBLIC_KEY
END_OF_KEYS
)
#
# 2. Optional: the sudo password, as a SHA-512 hash, never the password itself.
#    Make it on the controller with: openssl passwd -6   (it prompts)
#    Left empty, an existing password is kept and a new account has none, so
#    its sudo waits until you set one; docs/stage-2-existing-machines.md shows how.
PASSWORD_HASH=''
#
# 3. Optional: the controller's address as this VM sees it, so the SSH check
#    also evaluates Match Address rules for it. Empty checks from loopback.
CONTROLLER_ADDRESS=''
#
# Environment variables of these names win over the three settings above, so
# the file needs no editing: ONBOARD_PUBLIC_KEYS, ONBOARD_PASSWORD_HASH and
# ONBOARD_CONTROLLER_ADDRESS. A managed Run Command passes its parameters that
# way, the hash as a protected one.
#
# From a terminal, options do the same and win over both:
#   sudo bash onboard-linux.sh --keys svc_ansible.pub --ask-password
# --keys FILE                 the public keys, one per line, in place of setting 1
# --ask-password              ask here for the sudo password and hash it
# --password-hash-file FILE   a file holding the hash; removed when the script ends
# --controller-address IP     setting 3
# controller/onboard-target.sh runs it this way for you from the controller.

set -euo pipefail
umask 022
export LC_ALL=C
PUBLIC_KEYS=${ONBOARD_PUBLIC_KEYS:-$PUBLIC_KEYS}
pasted_hash=$PASSWORD_HASH
PASSWORD_HASH=${ONBOARD_PASSWORD_HASH:-$PASSWORD_HASH}
CONTROLLER_ADDRESS=${ONBOARD_CONTROLLER_ADDRESS:-$CONTROLLER_ADDRESS}

account=svc_ansible
sudoers_file=/etc/sudoers.d/90-ansible-lab
ssh_dropin=/etc/ssh/sshd_config.d/70-ansible-lab.conf
log_file=/var/log/ansible-lab-onboard.log

# Run Command returns only the last 4 KB, so the result line always comes last,
# also after an unexpected error: the ERR trap names the line of a failed
# command, and cleanup reports any other failed exit, such as one inside a
# function, where the ERR trap does not run.
reported=
keys_file='' hash_file='' ask_password=''
fail() { printf 'onboard: %s\n' "$*" >&2; reported=yes; printf 'RESULT: FAILED: %s\n' "$*"; exit 1; }
note() { printf '%s\n' "$*"; }
# Fingerprints of the host keys in the given files. In FIPS mode ssh-keygen refuses an
# Ed25519 key, and sshd does not offer it either: such a file is named and left out.
host_key_fingerprints() {
  local pub line
  for pub in "$@"; do
    [ -f "$pub" ] || continue
    if line=$(ssh-keygen -lf "$pub" 2>/dev/null); then
      printf '%s\n' "$line" | awk '{print "  " $1, $2, $NF}'
    else
      note "  left out: $pub, which ssh-keygen cannot read on this system (an Ed25519 key in FIPS mode, for one)"
    fi
  done
}
trap 'reported=yes; printf "RESULT: FAILED: unexpected error at line %s; see the error output\n" "$LINENO"; exit 1' ERR
work=$(mktemp -d)
cleanup() {
  local status=$?
  rm -rf "$work"
  # A hash file was made for this run only.
  [ -z "$hash_file" ] || rm -f -- "$hash_file"
  # Action Run Command leaves a root-only copy of the script on the VM; drop
  # this run's copy when a hash was pasted into it.
  if [ -n "$pasted_hash" ] && [[ $0 == /var/lib/waagent/run-command/download/*/script.sh ]]; then
    rm -f -- "$0"
  fi
  if [ "$status" -ne 0 ] && [ -z "$reported" ]; then
    printf 'RESULT: FAILED: unexpected error; see the error output\n'
  fi
}
trap cleanup EXIT

# --- Options -------------------------------------------------------------------
while [ $# -gt 0 ]; do
  case "$1" in
    --keys|--password-hash-file|--controller-address)
      [ $# -ge 2 ] && [ -n "$2" ] || fail "$1 needs a value"
      case "$1" in
        --keys) keys_file=$2 ;;
        --password-hash-file) hash_file=$2 ;;
        --controller-address) CONTROLLER_ADDRESS=$2 ;;
      esac
      shift ;;
    --ask-password) ask_password=yes ;;
    -h|--help)
      printf '%s\n' 'Usage: sudo bash onboard-linux.sh [--keys FILE] [--ask-password | --password-hash-file FILE]' \
        '                                  [--controller-address IP]' \
        'Prepares this machine for the automation account svc_ansible; the comments at the top' \
        'of the file describe the settings, and docs/stage-2-existing-machines.md each way to run it.'
      reported=yes; exit 0 ;;
    *) fail "unknown option $1; the options are --keys FILE, --ask-password, --password-hash-file FILE and --controller-address IP" ;;
  esac
  shift
done

[ "$(id -u)" -eq 0 ] || fail "run as root, for example with: sudo bash onboard-linux.sh"

# --- Inputs given as options ---------------------------------------------------
if [ -n "$keys_file" ]; then
  [ -f "$keys_file" ] && [ -r "$keys_file" ] || fail "cannot read the key file $keys_file"
  PUBLIC_KEYS=$(cat -- "$keys_file")
fi
if [ -n "$hash_file" ]; then
  [ -z "$ask_password" ] || fail "give the password one way: --ask-password or --password-hash-file"
  [ -f "$hash_file" ] && [ -r "$hash_file" ] || fail "cannot read the hash file $hash_file"
  PASSWORD_HASH=$(sed -e 's/\r$//' -e '/^[[:space:]]*$/d' -- "$hash_file" | head -n 1)
  [ -n "$PASSWORD_HASH" ] || fail "the hash file $hash_file is empty"
fi
if [ -n "$ask_password" ]; then
  [ -t 0 ] || fail "--ask-password needs a terminal; without one, give a hash with --password-hash-file"
  command -v openssl >/dev/null 2>&1 ||
    fail "--ask-password needs openssl to hash the password; install it, or give a hash made on the controller"
  # The bootstrap playbook asks for the same length.
  IFS= read -rs -p "New sudo password for $account, 12 characters or more: " first || fail "no password was entered"
  printf '\n' >&2
  IFS= read -rs -p "The same password again: " second || fail "no password was entered"
  printf '\n' >&2
  [ "$first" = "$second" ] || fail "the two entries differ; nothing was changed, run it again"
  # Characters, not bytes, as the bootstrap playbook counts them.
  [ "$(printf '%s' "$first" | LC_ALL=C.UTF-8 wc -m)" -ge 12 ] || fail "the password has fewer than 12 characters; nothing was changed"
  # On standard input, so that it never appears in a command line.
  PASSWORD_HASH=$(printf '%s' "$first" | openssl passwd -6 -stdin) || fail "openssl could not hash the password"
  first='' second=''
fi

# --- Inputs, checked before anything changes -----------------------------------
key_pattern='^(ssh-rsa|ssh-ed25519|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/]+={0,3}( [^[:cntrl:]]*)?$'
printf '%s\n' "$PUBLIC_KEYS" | sed -e 's/\r$//' -e '/^[[:space:]]*$/d' > "$work/keys"
[ -s "$work/keys" ] || fail "no public key was given"
if grep -q 'REPLACE_WITH' "$work/keys"; then
  fail "replace REPLACE_WITH_AUTOMATION_PUBLIC_KEY with the controller's public key"
fi
while IFS= read -r key; do
  [[ $key =~ $key_pattern ]] || fail "not a single-line OpenSSH public key: ${key:0:30}..."
done < "$work/keys"

# SHA-512 crypt, with rounds only in the canonical range libcrypt accepts.
# shellcheck disable=SC2016  # a literal pattern, not an expansion
hash_pattern='^\$6\$(rounds=[1-9][0-9]{3,8}\$)?[./A-Za-z0-9]{1,16}\$[./A-Za-z0-9]{86}$'
if [ -n "$PASSWORD_HASH" ] && ! [[ $PASSWORD_HASH =~ $hash_pattern ]]; then
  fail "PASSWORD_HASH must be a SHA-512 crypt hash from openssl passwd -6"
fi
if [ -n "$CONTROLLER_ADDRESS" ] && ! [[ $CONTROLLER_ADDRESS =~ ^[0-9A-Fa-f:.]+$ ]]; then
  fail "CONTROLLER_ADDRESS must be an IP address"
fi

# --- System -----------------------------------------------------------------
# shellcheck source=/dev/null
. /etc/os-release
case "${ID:-}:${VERSION_ID:-}" in
  ubuntu:24.04) family=debian; ssh_unit=ssh ;;
  almalinux:9*|rocky:9*|rhel:9*|ol:9*) family=el; ssh_unit=sshd ;;
  *) fail "supported systems are Ubuntu 24.04 and AlmaLinux, Oracle Linux, Rocky Linux or RHEL 9, not ${PRETTY_NAME:-unknown}" ;;
esac

# apt-get update takes the package lists' lock, which DPkg::Lock::Timeout does not
# cover, and apt-daily can hold it for a while after boot, so retry for about five minutes.
apt_update() {
  local attempt
  for attempt in {1..30}; do
    apt-get update -q && return
    if [ "$attempt" -lt 30 ]; then
      echo "onboard: apt-get update failed; another apt process may hold its lock. Retrying in 10 seconds."
      sleep 10
    fi
  done
  echo "onboard: apt-get update failed 30 times, 10 seconds apart"
  return 1
}

# Package output goes to the log so Run Command's 4 KB result stays readable.
if [ "$family" = debian ]; then
  wanted=(python3 python3-apt sudo openssh-server)
  missing=()
  for pkg in "${wanted[@]}"; do
    dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q 'install ok installed' || missing+=("$pkg")
  done
  if [ "${#missing[@]}" -gt 0 ]; then
    apt_update >>"$log_file" 2>&1 || fail "apt-get update failed 30 times, 10 seconds apart; see $log_file"
    DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 install -y -q "${missing[@]}" \
      >>"$log_file" 2>&1 || fail "package installation failed; see $log_file"
  fi
  # ssh.service starts on the first connection; sshd -t and -T need its runtime directory.
  install -d -m 0755 /run/sshd
else
  wanted=(python3 python3-dnf python3-libselinux sudo openssh-server)
  missing=()
  for pkg in "${wanted[@]}"; do
    rpm -q "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
  done
  if [ "${#missing[@]}" -gt 0 ]; then
    dnf -y -q install "${missing[@]}" >>"$log_file" 2>&1 || fail "package installation failed; see $log_file"
  fi
fi
packages="present${missing[0]:+, installed ${missing[*]}}"

# --- Keys: readable, and at least one accepted by this SSH server -----------------
# Match rules that depend on where a client connects from are evaluated for one
# address only. Without the controller's, the check could not speak for it.
# The main file and every file it includes, as sshd reads them.
sshd_files() {
  local depth=$1 file pattern
  shift
  [ "$depth" -le 16 ] || return 0
  for file in "$@"; do
    [ -f "$file" ] || continue
    printf '%s\n' "$file"
    while read -r pattern; do
      [[ $pattern == /* ]] || pattern=/etc/ssh/$pattern
      # shellcheck disable=SC2086  # the Include pattern is a glob to expand
      sshd_files $((depth + 1)) $pattern
    done < <(awk 'tolower($1) == "include" {for (i = 2; i <= NF; i++) print $i}' "$file")
  done
}
mapfile -t config_files < <(sshd_files 1 /etc/ssh/sshd_config | sort -u)
address_rules=$(grep -hEi '^[[:space:]]*Match[[:space:]].*\b(Address|Host|LocalAddress|LocalPort|RDomain)\b' \
  "${config_files[@]}" 2>/dev/null) || address_rules=
if [ -n "$address_rules" ] && [ -z "$CONTROLLER_ADDRESS" ]; then
  fail "the SSH configuration has Match rules that depend on the client's address; set CONTROLLER_ADDRESS to the controller's address as this VM sees it"
fi
# The effective SSH settings for the account connecting from the controller.
# Every way the controller can arrive: each of this VM's addresses and SSH ports.
addr=${CONTROLLER_ADDRESS:-127.0.0.1}
read -r -a local_addresses <<<"$(hostname -I 2>/dev/null || true)"
[ "${#local_addresses[@]}" -gt 0 ] || local_addresses=(127.0.0.1)
mapfile -t ports < <(/usr/sbin/sshd -T 2>/dev/null | awk '$1 == "port" {print $2}')
[ "${#ports[@]}" -gt 0 ] || ports=(22)
contexts=()
for laddr in "${local_addresses[@]}"; do
  for lport in "${ports[@]}"; do
    contexts+=("user=$account,host=$addr,addr=$addr,laddr=$laddr,lport=$lport")
  done
done
policy_before=$(/usr/sbin/sshd -T -C "${contexts[0]}" 2>/dev/null) || fail "sshd -T could not read the SSH configuration"
accepted=$(awk '$1 == "pubkeyacceptedalgorithms" {print $2}' <<<"$policy_before")
# OpenSSH 9.1 and later report RequiredRSASize; the guide never accepts less than 2048 bits.
min_rsa=$(awk '$1 == "requiredrsasize" {print $2}' <<<"$policy_before")
[ "${min_rsa:-0}" -ge 2048 ] || min_rsa=2048
usable=0
while IFS= read -r key; do
  printf '%s\n' "$key" > "$work/one.pub"
  bits=$(ssh-keygen -lf "$work/one.pub" 2>/dev/null | awk '{print $1}') || fail "ssh-keygen cannot read key: ${key:0:30}..."
  [ -n "$bits" ] || fail "ssh-keygen cannot read key: ${key:0:30}..."
  type=${key%% *}
  # The controller's SSH client signs with SHA-2 only, never with SHA-1 ssh-rsa.
  if [ "$type" = ssh-rsa ]; then
    algorithms='rsa-sha2-512 rsa-sha2-256'
    if [ "$bits" -lt "$min_rsa" ]; then
      note "warning: a $bits-bit RSA key is below this server's $min_rsa-bit minimum and cannot log in"
      continue
    fi
  else
    algorithms=$type
  fi
  for algorithm in $algorithms; do
    if [[ ,$accepted, == *,"$algorithm",* ]]; then usable=$((usable + 1)); continue 2; fi
  done
  note "warning: this SSH server does not accept $type keys (a FIPS or STIG crypto policy refuses Ed25519)"
done < "$work/keys"
[ "$usable" -gt 0 ] || fail "none of the keys can log in to this SSH server; use an RSA 4096 key"

# --- Account ------------------------------------------------------------------
# Another tool may use an account that is here already. Its shell, keys and password
# change last, once nothing below can refuse it any more.
if getent passwd "$account" >/dev/null; then
  account_state=present
  uid=$(id -u "$account")
  [ "$uid" -ge 1000 ] ||
    fail "$account exists with the system UID $uid, and a STIG allows system accounts no login shell. It was not changed. If nothing else uses it, delete it and its home folder with: sudo userdel -r $account; then run this again, which makes a new one"
  if ! getent shadow "$account" >/dev/null &&
     { [ -n "$PASSWORD_HASH" ] || [ "$(getent passwd "$account" | cut -d: -f7)" != /bin/bash ]; }; then
    fail "$account is not in this machine's /etc/shadow, as when it comes from a directory service such as Active Directory, so its password and shell cannot be set here. It was not changed. To use it with the password it has, give it the shell /bin/bash in that service and leave the password out: --keep-password in the one command"
  fi
else
  # useradd also makes a group of the same name, and stops if one exists already.
  useradd --create-home --shell /bin/bash "$account" ||
    fail "useradd could not create $account; if a group named $account exists already, resolve that by hand"
  account_state=created
fi
uid=$(id -u "$account")
home=$(getent passwd "$account" | cut -d: -f6)
[ -d "$home" ] || fail "$account has no home directory $home"
# sshd compares these with AllowGroups and DenyGroups.
groups=$(id -nG "$account") || fail "id could not list the groups of $account"

# --- sudo: the account's own password, never NOPASSWD -------------------------
cat > "$work/sudoers" <<'SUDOERS'
Defaults:svc_ansible !requiretty
svc_ansible ALL=(ALL:ALL) ALL
SUDOERS
visudo -cqf "$work/sudoers" || fail "the sudoers rule does not parse"
if [ -L "$sudoers_file" ] || { [ -e "$sudoers_file" ] && [ ! -f "$sudoers_file" ]; }; then
  fail "$sudoers_file is not a regular file; resolve that by hand"
fi
if cmp -s "$work/sudoers" "$sudoers_file"; then
  sudo_state=unchanged
else
  [ ! -e "$sudoers_file" ] || cp -p "$sudoers_file" "$work/sudoers.before"
  install -o root -g root -m 0440 "$work/sudoers" "$sudoers_file"
  sudo_state=written
fi
chown root:root "$sudoers_file"
chmod 0440 "$sudoers_file"
# A refusal takes the rule back: an account that stays another tool's gets no new rights, and
# read after that tool's passwordless rule, this one would end it.
refuse() {
  if [ "$sudo_state" = written ]; then
    if [ -e "$work/sudoers.before" ]; then cp -p "$work/sudoers.before" "$sudoers_file"; else rm -f "$sudoers_file"; fi
  fi
  fail "$*"
}
visudo -cq || refuse "the complete sudo configuration does not parse. The error is not in the guide's rule; sudo visudo -c names the file. Fix it and run this again"
rights=$(sudo -l -U "$account") || refuse "sudo -l -U $account failed, so its rights cannot be checked; see the error output"
grep -q '(ALL : ALL) ALL' <<<"$rights" || refuse "$account does not have the (ALL : ALL) ALL rule; check /etc/sudoers.d"
if grep -Eq 'NOPASSWD|!authenticate' <<<"$rights" || runuser -u "$account" -- sudo -k -n /usr/bin/true >/dev/null 2>&1; then
  refuse "$account can use sudo without its password, and another tool may rely on that. Its keys and password were not changed. If nothing else uses the account, find the rule with: sudo grep -rnE 'NOPASSWD|!authenticate' /etc/sudoers /etc/sudoers.d; remove it, or take $account out of the group it names, and run this again"
fi
if grep -Eq '(^|[[:space:],])(rootpw|targetpw|runaspw)([[:space:],]|$)' <<<"$rights"; then
  refuse "sudo asks for another account's password (rootpw, targetpw or runaspw), not $account's"
fi

# --- SSH: key only for this account, checked before any reload ---------------
grep -Eqi '^[[:space:]]*Include[[:space:]]+/etc/ssh/sshd_config\.d/\*\.conf' /etc/ssh/sshd_config ||
  refuse "/etc/ssh/sshd_config does not include sshd_config.d; add the drop-in by hand"
cat > "$work/dropin" <<'DROPIN'
Match User svc_ansible
    AuthenticationMethods publickey
    PasswordAuthentication no
    KbdInteractiveAuthentication no
Match all
DROPIN
if [ -L "$ssh_dropin" ] || { [ -e "$ssh_dropin" ] && [ ! -f "$ssh_dropin" ]; }; then
  refuse "$ssh_dropin is not a regular file; resolve that by hand"
fi
[ ! -e "$ssh_dropin" ] || cp -p "$ssh_dropin" "$work/dropin.before"
if cmp -s "$work/dropin" "$ssh_dropin"; then
  ssh_state=unchanged
else
  install -o root -g root -m 0600 "$work/dropin" "$ssh_dropin"
  ssh_state=written
fi
# Only root reads sshd's configuration; the DISA STIG asks for 0600 on its drop-ins.
chown root:root "$ssh_dropin"
chmod 0600 "$ssh_dropin"

restore_dropin() {
  if [ -e "$work/dropin.before" ]; then cp -p "$work/dropin.before" "$ssh_dropin"; else rm -f "$ssh_dropin"; fi
}
# Does the effective AuthorizedKeysFile include the file this script writes?
reads_key_file() {
  local entry path entries
  read -r -a entries <<<"$(awk '$1 == "authorizedkeysfile" {$1 = ""; print}' <<<"$1")"
  for entry in "${entries[@]}"; do
    path=${entry//%%/$'\001'}
    path=${path//%h/$home}
    path=${path//%u/$account}
    path=${path//%U/$uid}
    path=${path//$'\001'/%}
    [[ $path == /* ]] || path=$home/$path
    [ "$path" = "$home/.ssh/authorized_keys" ] && return 0
  done
  return 1
}
# Would DenyUsers, AllowUsers, DenyGroups or AllowGroups keep the account out?
# Arguments: sshd -T output, the account, its groups as id -nG lists them.
# Prints "refused: REASON" and "unsure: KEYWORD ENTRY" lines in the order sshd
# checks them. sshd compares an entry without * or ? exactly, and so does this.
# It only reports the entries it cannot judge: a pattern, the account with
# @host, two @ (OpenSSH 9.8 and earlier split at the first, later versions at
# the last), and a group name with a space, which id -nG cannot show.
sshd_access() {
  awk -v account="$2" -v groups="$3" '
    function verdict(keyword, value,   name, ats, i, n, list) {
      if (keyword ~ /groups$/) {
        if (value ~ /[*? ]/) return "unsure"
        n = split(groups, list, " ")
        for (i = 1; i <= n; i++) if (list[i] == value) return "yes"
        return "no"
      }
      ats = value
      if (gsub(/@/, "", ats) > 1) return "unsure"
      name = value
      sub(/@.*/, "", name)
      if (name ~ /[*?]/) return "unsure"
      if (name != account) return "no"
      return name == value ? "yes" : "unsure"
    }
    $1 ~ /^(deny|allow)(users|groups)$/ {
      value = substr($0, length($1) + 2)
      result = verdict($1, value)
      listed[$1] = 1
      if (result == "yes" && !($1 in matched)) matched[$1] = value
      if (result == "unsure") unsure[$1, ++count[$1]] = value
    }
    END {
      split("denyusers allowusers denygroups allowgroups", keywords, " ")
      split("DenyUsers AllowUsers DenyGroups AllowGroups", names, " ")
      for (k = 1; k <= 4; k++) {
        keyword = keywords[k]
        if (!(keyword in listed) || (keyword ~ /^allow/ && keyword in matched)) continue
        if (keyword == "denyusers" && keyword in matched) print "refused: DenyUsers lists " account
        if (keyword == "denygroups" && keyword in matched) print "refused: DenyGroups lists " account "\047s group " matched[keyword]
        for (i = 1; i <= count[keyword]; i++) print "unsure: " names[k] " " unsure[keyword, i]
        if (keyword == "allowusers" && !count[keyword]) print "refused: AllowUsers does not list " account
        if (keyword == "allowgroups" && !count[keyword]) print "refused: AllowGroups lists none of " account "\047s groups (" groups ")"
      }
    }' <<<"$1"
}
ssh_problem() {
  /usr/sbin/sshd -t >"$work/sshd-t" 2>&1 || { echo "sshd -t: $(head -c 300 "$work/sshd-t")"; return; }
  local context policy line
  for context in "${contexts[@]}"; do
    policy=$(/usr/sbin/sshd -T -C "$context" 2>&1) || { echo "sshd -T: ${policy:0:300}"; return; }
    for line in 'authenticationmethods publickey' 'passwordauthentication no' \
                'kbdinteractiveauthentication no' 'pubkeyauthentication yes'; do
      grep -qx "$line" <<<"$policy" || { echo "another setting overrides '$line' for $account (${context#*,})"; return; }
    done
    reads_key_file "$policy" || { echo "AuthorizedKeysFile does not include $home/.ssh/authorized_keys"; return; }
    while IFS= read -r line; do
      case "$line" in
        refused:*) echo "${line#refused: }; sshd would refuse the account, so allow $account there (${context#*,})"; return ;;
        unsure:*) printf '%s\n' "${line#unsure: }" >>"$work/unsure" ;;
      esac
    done <<<"$(sshd_access "$policy" "$account" "$groups")"
  done
}
: >"$work/unsure"
problem=$(ssh_problem)
if [ -n "$problem" ]; then
  [ "$ssh_state" = unchanged ] || restore_dropin
  refuse "$problem; the previous drop-in was restored and SSH was not reloaded"
fi

# Reload a running server. On Ubuntu an active ssh.socket starts the server,
# with this configuration, on the next connection.
apply_ssh() {
  if systemctl is-active --quiet "$ssh_unit"; then
    systemctl reload "$ssh_unit"
  elif [ "$family" = debian ] && systemctl is-active --quiet ssh.socket; then
    true
  else
    systemctl start "$ssh_unit"
  fi
}
if ! apply_ssh >"$work/apply" 2>&1; then
  restore_dropin
  apply_ssh >/dev/null 2>&1 || true
  refuse "SSH did not apply the configuration: $(head -c 200 "$work/apply"); the previous drop-in was restored"
fi
# Report the settled state, not the moment of the reload.
for _ in 1 2 3 4 5 6 7 8 9 10; do
  [ "$(systemctl is-active "$ssh_unit" || true)" != reloading ] && break
  sleep 1
done
if [ "$family" = debian ]; then
  ssh_running="ssh.service $(systemctl is-active ssh.service || true), ssh.socket $(systemctl is-active ssh.socket || true)"
else
  ssh_running="sshd.service $(systemctl is-active sshd.service || true)"
fi

# --- Shell and keys -----------------------------------------------------------
if [ "$(getent passwd "$account" | cut -d: -f7)" != /bin/bash ]; then
  usermod -s /bin/bash "$account" || fail "usermod could not set $account's shell to /bin/bash; is it a local account?"
fi
# The account writes its own key file, so a link it planted cannot redirect root.
if runuser -u "$account" -- cmp -s - "$home/.ssh/authorized_keys" < "$work/keys" 2>/dev/null; then
  keys_state=unchanged
else
  # Whoever holds a key that goes now is locked out, so the report names it. A link the account
  # planted here could have no end, so read 64 KiB at most.
  runuser -u "$account" -- head -c 65536 "$home/.ssh/authorized_keys" >"$work/keys.before" 2>/dev/null || true
  # shellcheck disable=SC2016  # expanded by the account's own shell
  runuser -u "$account" -- /bin/bash -c '
    set -euo pipefail
    umask 077
    mkdir -p "$1/.ssh"
    chmod 0700 "$1/.ssh"
    [ ! -d "$1/.ssh/authorized_keys" ] || { echo "authorized_keys is a directory" >&2; exit 1; }
    staged=$(mktemp "$1/.ssh/.authorized_keys.XXXXXX")
    cat > "$staged"
    chmod 0600 "$staged"
    mv -f "$staged" "$1/.ssh/authorized_keys"' _ "$home" < "$work/keys" ||
    fail "could not write $home/.ssh/authorized_keys as $account"
  keys_state=replaced
fi
# SSH's StrictModes ignores keys in a writable home, .ssh or key file, so
# enforce the modes even when the keys were already right.
chmod go-w "$home"
if ! { runuser -u "$account" -- chmod 0700 "$home/.ssh" &&
        runuser -u "$account" -- chmod 0600 "$home/.ssh/authorized_keys"; }; then
  fail "could not set the modes of $home/.ssh as $account; check who owns it"
fi
if [ "$(stat -Lc '%U %a' "$home/.ssh")" != "$account 700" ] ||
   [ "$(stat -Lc '%U %a' "$home/.ssh/authorized_keys")" != "$account 600" ]; then
  fail "$home/.ssh or its authorized_keys is not owned by $account; resolve that by hand"
fi
if command -v selinuxenabled >/dev/null 2>&1 && selinuxenabled; then
  restorecon -RF "$home/.ssh" || fail "restorecon could not restore the SELinux labels of $home/.ssh"
fi

# --- Password ----------------------------------------------------------------
if [ -n "$PASSWORD_HASH" ]; then
  # Also when it is the hash the account has: that restarts the days a STIG lets a password last.
  printf '%s:%s\n' "$account" "$PASSWORD_HASH" | chpasswd -e ||
    fail "chpasswd could not set $account's password; is it a local account in /etc/shadow?"
  password_state="set from PASSWORD_HASH"
elif ! getent shadow "$account" >/dev/null; then
  password_state="kept, in the directory service the account comes from"
elif [[ $(getent shadow "$account" | cut -d: -f2) == '$'* ]]; then
  password_state="kept"
else
  password_state="NOT SET: sudo for $account will not work until you set it"
fi
# Once the password has expired, SSH refuses the account's key too, and every job here fails.
expires=$({ chage --iso8601 -l "$account" 2>/dev/null || true; } | sed -n 's/^Password expires[[:space:]]*: //p')
if [ -n "$expires" ] && [ "$expires" != never ]; then
  if [[ $expires != [0-9]* || $expires < $(date -u +%F) ]]; then
    fail "the password of $account has expired, so it cannot log in, even with its key. Run this again and give the password, the same one if you like: that restarts its days"
  fi
  password_state+=", expires $expires"
fi

# --- Report -----------------------------------------------------------------
note "host: $(hostname) (${PRETTY_NAME})"
note "packages: $packages"
note "account: $account $account_state; authorized keys $keys_state:"
ssh-keygen -lf "$home/.ssh/authorized_keys" | cut -c1-110 | sed 's/^/  /'
if [ -s "$work/keys.before" ]; then
  awk 'NR == FNR {kept[$2]; next} !($2 in kept) {print "  removed: " substr($0, 1, 110)}' \
    <(ssh-keygen -lf "$work/keys") <(ssh-keygen -lf "$work/keys.before" 2>/dev/null)
fi
note "password: $password_state"
note "sudo: $sudoers_file $sudo_state; $account's own password is required"
note "ssh: $ssh_dropin $ssh_state; $ssh_running; key only for $account, checked from $addr to ${#contexts[@]} local address and port pair(s)"
[[ " ${ports[*]} " == *" 22 "* ]] ||
  note "warning: SSH listens on port ${ports[*]} here, not on 22, the only port the guide's controller uses"
while IFS= read -r entry; do
  note "warning: this check cannot evaluate \"$entry\"; make sure sshd lets $account in"
done < <(awk '!seen[$0]++' "$work/unsure")
note "host keys to compare with ssh-keyscan from the controller:"
host_key_fingerprints /etc/ssh/ssh_host_*_key.pub
# The values add-target.sh --from-info reads on the controller. They are data, not
# a command: the controller does not trust this VM, so only its own reviewed code
# acts on them. A value that cannot be read here is left out, and the option that
# supplies it on the controller is named instead.
inventory_group=enterprise_linux
[ "$family" = debian ] && inventory_group=ubuntu
inventory_name=$(hostname -s 2>/dev/null || true)
target_address=
if [ -n "$CONTROLLER_ADDRESS" ]; then
  target_address=$({ ip -o route get "$CONTROLLER_ADDRESS" 2>/dev/null || true; } \
    | sed -n 's/.* src \([0-9A-Fa-f.:]*\).*/\1/p' | head -n 1)
fi
if [ -z "$target_address" ]; then
  mapfile -t global_addresses < <(ip -o -4 addr show scope global 2>/dev/null | awk '{sub(/\/.*/, "", $4); print $4}')
  [ "${#global_addresses[@]}" -eq 1 ] && target_address=${global_addresses[0]}
fi
rsa_fingerprint=$({ ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub 2>/dev/null || true; } | awk '{print $2}')
info=() options=()
# Leave out the controller and group names reserved by add-target.sh.
reserved='^(localhost|127[.]0[.]0[.]1|all|ungrouped|lab|ubuntu|enterprise_linux|prod|prod_ubuntu|prod_enterprise_linux)[.]*$'
if [[ $inventory_name =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && ! ${inventory_name,,} =~ $reserved ]]; then
  info+=("name=$inventory_name")
else
  options+=("--name with the name the inventory should use")
fi
if [[ "$target_address" =~ ^[0-9A-Fa-f.:]+$ ]]; then
  info+=("address=$target_address")
else
  options+=("--address with the address the controller reaches")
fi
info+=("group=$inventory_group")
if [[ "$rsa_fingerprint" =~ ^SHA256:[A-Za-z0-9+/]+$ ]]; then
  info+=("fingerprint=$rsa_fingerprint")
else
  options+=("--fingerprint with the RSA host key's fingerprint, read from the console")
fi
note "Add this VM on the controller: in the guide's folder, run"
note "  sudo bash controller/add-target.sh --from-info"
for option in "${options[@]}"; do
  note "and add $option,"
done
note "then paste these lines and press Ctrl-D:"
printf '%s\n' "${info[@]}"
note "RESULT: OK"
