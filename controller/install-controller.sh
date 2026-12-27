#!/usr/bin/env bash
# One-time bootstrap for a fresh Ubuntu 24.04 amd64 controller.
# No arguments or --plan: print the plan only. --apply: install on this VM.
set -euo pipefail
umask 077
# Not the locale that the administrator's workstation sent over SSH: this machine may not
# have it, and Ansible does not start without one it has.
export LC_ALL=C.UTF-8

usage() {
  cat <<'USAGE'
Usage: sudo bash controller/install-controller.sh [--plan | --apply [--editor USER] [--lab-dir DIR]
                                               [--expose https|http [--address IP_OR_NAME]]
                                               [--fapolicyd-ready]]

Creates a native Semaphore 2.19.21 / PostgreSQL 16 / Ansible 2.21.7 controller
on a fresh Ubuntu 24.04 amd64 VM, then seeds Semaphore with a project that runs
the guide playbooks from a local folder on this VM. It does not create VMs or
targets.

  --editor USER   Owner of the local lab folder (default: the sudo caller).
  --lab-dir DIR   Absolute path of the local lab folder (default: /opt/ansible-lab).
                  Not under /home, /root, /run/user, /tmp, /var/tmp or
                  /var/lib/semaphore, which the hardened service cannot read.
                  Pass the same --lab-dir to controller/add-target.sh.
  --expose MODE   Also make the UI reachable on this VM's address: https (nginx TLS on
                  port 443, recommended) or http (plain text on port 3000). Default: the UI
                  stays loopback-only for SSH tunnels; controller/expose-semaphore.sh can change it later.
  --address IP_OR_NAME
                  With --expose, the IP address or DNS name you browse to, which the certificate
                  and the printed URL name. Default: the address of this VM's default route,
                  which on a cloud VM behind NAT, as on Azure, is a private one.
  --fapolicyd-ready
                  Skip the check that stops the installation where fapolicyd is active
                  without this guide's four rules. For a site that allowed the same
                  paths another way; see chapter 9, "Harden the controller itself".

The default is a read-only plan. --apply requires root and refuses existing
Semaphore, PostgreSQL, lab-folder or /opt/ansible-venv state. It installs
software and starts services. It creates fresh secrets locally and never
prints them. Semaphore and PostgreSQL listen on loopback. Target host keys
and the automation public key must still be installed before a job can run;
see stages 2 to 4 in README.md, and controller/add-target.sh.
USAGE
}

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(cd -- "$script_dir/.." && pwd)
controller_family=deb
# shellcheck source=controller/controller-common.sh
source "$script_dir/controller-common.sh"
controller_parse_args "$@"

if [[ "$mode" == --plan ]]; then
  usage
  cat <<'PLAN'

Plan:
  1. Check for a fresh Ubuntu 24.04 VM, the architecture, the lab folder path
     and the absence of state.
  2. Install Python 3.12, Git and SSH client, then download and SHA-256-check
     the pinned Semaphore Community archive before any state is created.
  3. Create /opt/ansible-venv from requirements-controller.txt, which pins
     every package, then install PostgreSQL 16.
  4. Create the unprivileged semaphore service account.
  5. Generate /etc/semaphore/config.json and the initial admin password.
  6. Create a dedicated PostgreSQL role/database with local SCRAM authentication.
  7. Install the checksum-verified Semaphore binary.
  8. Run schema migrations and create the first admin account.
  9. Install the restricted systemd service and check loopback readiness.
 10. Generate the svc_ansible automation key pair (public key is printed as a path).
 11. Copy the guide playbooks, including the vendor STIG lessons, and the report
     summarizer into the local lab folder with an empty inventory. A .gitignore
     keeps inventories/, host_vars/ and group_vars/ out of the folder's Git
     history. Confirm the semaphore account can read the inventory.
 12. Seed Semaphore through its API: project, keys, local folder repository,
     file inventory, variable groups and the task templates, each with its own
     limit, on the tabs Checks, Baseline, Patching, Reboot, one STIG tab per
     system, and Examples.
 13. With --expose, publish the UI on this VM's address, or the one --address
     names (TLS proxy or plain HTTP). If only this step fails, the installer says
     so and prints the exposure command to run again.
PLAN
  exit 0
fi

[[ $(id -u) == 0 ]] || { echo 'Run --apply with sudo on the new controller VM.'; exit 1; }
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || { echo 'Requires Ubuntu 24.04.'; exit 1; }
[[ $(dpkg --print-architecture) == amd64 ]] || { echo 'The pinned binary requires amd64.'; exit 1; }
[[ -d /run/systemd/system ]] || { echo 'Requires a VM running systemd.'; exit 1; }

controller_validate_lab
controller_require_fresh_state /etc/postgresql /var/lib/postgresql
controller_check_sources semaphore.service
controller_check_fapolicyd
controller_check_ssh_client

# 2. Packages that create nothing the preflight refuses, then the pinned Semaphore archive.
#    A failed download or checksum leaves nothing that blocks a rerun. apt-get waits up
#    to ten minutes for the dpkg lock, which unattended-upgrades may hold on a new VM.
export DEBIAN_FRONTEND=noninteractive
controller_apt_update
apt-get -o DPkg::Lock::Timeout=600 install -y python3.12 python3.12-venv git curl tar openssh-client ca-certificates
# Fetch PostgreSQL now but install it after the runtime: installing it creates
# /etc/postgresql and /var/lib/postgresql, which the preflight refuses.
apt-get -o DPkg::Lock::Timeout=600 install -y --download-only postgresql-16
controller_download
controller_install_runtime
controller_apt_install_postgresql
[[ $(cat /var/lib/postgresql/16/main/PG_VERSION) == 16 ]] || { echo 'Expected PostgreSQL 16 main cluster.'; exit 1; }

controller_configure_account

# 6. PostgreSQL 16 on loopback with SCRAM
cat > /etc/postgresql/16/main/conf.d/ansible-guide.conf <<'EOF'
# Settings for the dedicated guide controller only.
listen_addresses = 'localhost'
password_encryption = 'scram-sha-256'
EOF
chmod 0644 /etc/postgresql/16/main/conf.d/ansible-guide.conf
# Prepend rules specific to this database and role; retain distribution defaults.
python3.12 -I - <<'PY'
from pathlib import Path
p=Path('/etc/postgresql/16/main/pg_hba.conf')
original=p.read_text()
p.write_text(
    '# Dedicated Semaphore TCP login\n'
    'host semaphore semaphore 127.0.0.1/32 scram-sha-256\n'
    'host semaphore semaphore ::1/128 scram-sha-256\n' + original
)
PY
systemctl enable --now postgresql postgresql@16-main
systemctl restart postgresql@16-main
python3.12 "$script_dir/create-database.py"

controller_start semaphore.service
controller_seed_lab
controller_finish
