# 11. Troubleshoot by layer

[Back to the guide](../README.md) · [Learning exercises](12-learning-path.md)

Start with the first failed layer: guest state → network → SSH trust → login
key → Python → sudo → module → application. Preserve the original error and
the exact code ref, inventory and execution context. Do not repeatedly reboot
or loosen security controls without understanding what failed.

## Common symptoms

| Symptom | Check first | Appropriate next step |
| --- | --- | --- |
| `add-target.sh` refuses a newly onboarded target's lines, or the target fails Ping or its first sudo task | Which onboarding step did not finish | Follow [when a step fails](stage-4-add-target-first-job.md#when-a-step-fails) in Stage 4; a failed script or cloud-init run has its own table at the end of [Stage 2](stage-2-existing-machines.md#when-it-fails) and [Stage 3](stage-3-new-vms-cloud-init.md#when-it-fails). |
| SSH times out | Correct guest/address, route, firewall and listening SSH service | Use the trusted console to verify networking and daemon state. |
| Neither a job nor SSH reaches a hardened Enterprise Linux machine that is running, and its console says that the root account is locked | Whether the file system with `/var/log/audit` was full | The audit service took the machine to single-user mode, and a restart ends the same way. Go back to the recovery point, then [make room](09-security-benchmarks.md#the-audit-log-needs-room). |
| Azure's Run Command fails on a machine in FIPS mode with `decrypting protected settings` and `unsupported` | `cat /proc/sys/crypto/fips_enabled` | [Opt the VM in](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets) once; the VM agent then encrypts in a way that FIPS mode allows. |
| Host-key mismatch | Was the guest rebuilt, rolled back, or replaced at the same address? | Verify the current fingerprint through a trusted independent path before updating only its matching pin. For a lab target, [the runbook for a changed host key](runbooks.md#a-target-was-rebuilt-or-shows-a-changed-host-key) has the steps. |
| Permission denied (publickey) | Login name, selected key, authorized-key permissions and algorithm policy | Compare the intended public key to the target's authorized key; inspect the SSH debug output privately. After a controller rebuild, see [the runbook](runbooks.md#the-controller-was-rebuilt). |
| CLI works, Semaphore fails | Service-user known-hosts, agent key, inventory and sudo credential | Reproduce in the service context; do not disable host checking. |
| Ansible cannot import `apt`/`dnf` | Target `/usr/bin/python3` and OS package bindings | Install the required target package through bootstrap; verify interpreter selection. |
| Missing sudo password | Inventory's sudo credential or CLI `-K` | Supply the intended credential, and verify `sudo -v` independently. For the lab inventory, `sudo python3.12 controller/lab-sudo.py` in the guide's folder, as [the runbook](runbooks.md#give-or-change-the-labs-sudo-password) shows. |
| Semaphore task fails with `Destination /etc not writable` or similar only when something must change | The sudo credential's Username | Leave it empty. Semaphore passes a username there as `--become-user`, so tasks become that user instead of root. |
| Semaphore cannot read a file (`Permission denied`) in a folder or bare repository it reads through the `semaphore` group | The file's group and mode, for example `find DIR ! -group semaphore` | Hand the file to the group with `sudo chgrp semaphore` and make it group-readable; do not add your account to that group or loosen the folder. |
| `requiretty` or sudo/PTY issue | Scoped sudoers settings and pipelining | Validate the intended service account's rule with `visudo`; preserve password-backed sudo. |
| Only earlier hosts appear or the job reports a partial inventory | Inventory source, `[lab:children]`, template Limit and CLI args | [Compare the inventory graph and the play's selected names](stage-4-add-target-first-job.md#check-which-hosts-ping-selects) as the service account. Fix any parse error first. |
| No hosts matched, or `Could not match supplied host pattern, ignoring: NAME` | The spelling in **Limit**, whether the machine is [in Prod](inventory-environments.md#run-jobs-on-prod), then the working directory, inventory path and `lab` group | Nothing ran. Correct the name or run the **Prod** job. Semaphore joins the entries of **Limit** with commas, so beside another entry write `!NAME`, not `lab:!NAME`. From a terminal, run `ansible-inventory --graph` and `--list-hosts` before applying anything. |
| Explicit limit rejected | Missing limit or literal `all`/`*` | Name one approved target or the intended lab group. |
| `No baseline preview was saved`, `No patch preview was saved` or `Missing or different ... preview` | Whether a preview ran since the last apply, which uses it up, also when it is refused; whether a selected machine was off; whether both had the same Limit | Run the preview again, then the apply with the same Limit. [Leave out a machine that is off](08-operations.md#when-one-machine-is-off) with the Limit that the message names, in both. |
| `Missing sudo password` only in **Prod ·** jobs | **Inventory → Prod** has no Sudo Credentials | [Choose the key there](inventory-environments.md#run-jobs-on-prod). |
| After **STIG apply** no other machine reaches an application, or its service fails at a restart with `Operation not permitted` | On the machine `sudo firewall-cmd --list-all` and `sudo ausearch -m fanotify -ts recent` | The fixes started `firewalld` and `fapolicyd`. [Open the port and trust the folder](09-security-benchmarks.md#a-machine-that-serves-an-application). |
| Reboot option rejected | Boolean versus string | Use JSON `{"allow_reboot":true}`: with `-e` in the terminal, and in Semaphore in the template's variable group, as **Allow required reboot** has it. |
| A launch through the API ends with HTTP 400, `variable "..." is not declared in the template survey` | The task's extra variables | Since 2.19.19 Semaphore accepts only the variables that the template's survey declares. Add the variable to the [survey](14-inputs-and-templates.md#do-collect-a-survey), or set it in a variable group. |
| A job stands still on one machine, and every job behind it waits | Whether that machine was switched off or lost its network during the job, or within a minute after the job before it | The SSH connection check ends the job after two minutes; a test measured 135 seconds, and 980 without it. A controller installed before `v1.17.0` gets it from [`update-runtime.sh`](controller-update.md#do-update-the-ansible-runtime-and-semaphores-ssh-settings). |
| An `ansible` command on the controller ends with `could not initialize the preferred locale` | `locale`: at login Ubuntu takes over the locale that your workstation sends, and the controller may not have it | Run `export LC_ALL=C.UTF-8` in that session, then the command again. |
| Check mode skipped work | A required package, directory or group is not installed yet | Read the explanation and verify the dependent task after the first real apply. |
| Package-manager lock | Another package update is active | On Ubuntu, the lessons, the STIG scan and onboarding wait up to ten minutes for the apt lock, so a run soon after a VM's first boot can pause while its first updates finish. On Enterprise Linux, dnf waits until the other package operation finishes. A lock error after that still means: wait for the owning operation; do not delete lock files or kill it blindly. |
| `sudo` fails for `svc_ansible` on a STIG-hardened host even with the right password | `pam_faillock` locked the account after three wrong passwords within 15 minutes; the vendor STIG sets no automatic unlock | `sudo faillock --user svc_ansible` shows the failures. Reset as root, from the console or Azure Run Command, with `faillock --user svc_ansible --reset`, then correct the password Ansible or Semaphore uses, as [the runbook](runbooks.md#svc_ansible-is-locked-out-after-hardening) shows. |
| Every job for a hardened machine fails, Ping included, with `Password change required but no TTY available` or `Your password has expired` | The STIG limits how many days a password lasts, and the one of `svc_ansible` is over; SSH then refuses its key as well | Set it again, the same one if you like, as [the runbook](runbooks.md#every-job-on-a-hardened-machine-fails-the-password-has-expired) shows. |
| Task appears finished but recap is incomplete | Output persistence and stream timing | Wait for the complete host recap, then inspect the actual failure. |
| Browser works but task is queued | Application concurrency and another running task | Check task state before launching duplicates. |
| Restored UI cannot decrypt keys | Matching database and access-key encryption configuration | Restore the matching private configuration; generating a new key will not decrypt the old records. |

## Semaphore feature symptoms

These come from the Semaphore Community 2.19.12 feature campaign; the linked
chapter explains each one.

| Symptom | Likely cause | Where to read |
| --- | --- | --- |
| A schedule ran hours early or late | Schedules use `schedule.timezone` (UTC by default), and a one-time `run_at` drops the offset you send | [Schedules](16-semaphore-operations.md#do-create-a-one-time-schedule) |
| A schedule stopped running after an API edit | A schedule `PUT` clears the fields you leave out, including **active** | [Schedule edits](16-semaphore-operations.md#concept-schedule-parameters-and-edits) |
| A task shows `stopped` but its play kept running | Stop ends the task record before every process has ended; a force-stopped queued task can still run | [Stop without trusting the badge](16-semaphore-operations.md#check-stop-without-trusting-the-badge) |
| A webhook returns 204 but no task starts | The receiver answers 204 even for a wrong secret or no match | [Prove dispatch](17-api-and-integrations.md#check-prove-dispatch-and-refusal) |
| An alert failed and the task log now shows a webhook URL | Failed deliveries are logged with their URL | [Recipients and delivery](16-semaphore-operations.md#check-recipients-and-delivery) |
| No password login works, not even the local admin | LDAP is enabled and its server is unreachable | [LDAP limitations](appendices/identity-providers.md#concept-ldap-limitations-in-21912) |
| A runner task waits forever | The only eligible runner is offline, or remote execution is on with no runner | [Runner availability](18-runners.md#check-execution-and-availability) |
| An imported project's tasks fail with `secret must be valid json in key` | Exports omit Key Store values; re-enter them privately | [Make the imported project runnable](appendices/maintenance.md#check-make-the-imported-project-runnable) |
| Tasks that use credentials fail with `illegal base64 data` after a downgrade | 2.18 cannot read credentials stored by 2.19 | [Why a downgrade is not a rollback](appendices/maintenance.md#concept-why-a-downgrade-is-not-a-rollback) |

## SSH identity selection

For your interactive controller terminal, this explicitly selects one key:

```bash
ssh -vv -i ~/.ssh/ansible_lab -o IdentitiesOnly=yes \
  svc_ansible@ubuntu.example.test
```

Keep debug output private; it can reveal usernames, addresses and paths.
Semaphore uses a per-task agent for its Key Store key. `IdentitiesOnly=yes`
without a matching `IdentityFile` can prevent that key from being offered.
The supplied service environment deliberately leaves that option out while
retaining strict host-key verification.

If the SSH client rejects permissions on a client configuration file, inspect
that file's ownership and mode. Correct the owning configuration rather than
turning off server identity checks.

## Errors after security hardening

Inspect the effective settings and audit evidence before changing policy:

```bash
sudo /usr/sbin/sshd -t
sudo /usr/sbin/sshd -T
sudo visudo -cf /etc/sudoers
systemctl --failed
sudo journalctl -u ssh --since today --no-pager
```

Use `sshd` as the journal unit on Enterprise Linux. If access is broken, perform these
checks through the guest console. Compare the result with the pre-hardening
record, including crypto policy and which host keys are currently offered.

### The controller after its own hardening

On a controller hardened to the DISA STIG, these come from `fapolicyd` or from
`umask 077`, not from an edit of yours. Chapter 9,
[Harden the controller itself](09-security-benchmarks.md#harden-the-controller-itself),
has the four rules and the two commands that end them.

| Symptom, as the administrator | Cause |
| --- | --- |
| `git clone` or `git init` ends with `cannot copy ... fsmonitor-watchman.sample: Operation not permitted` | `fapolicyd` denies one of Git's own sample hooks; add `--template=` after `git clone` or `git init`. |
| `git status` lists scripts you did not touch, `git checkout` or `git pull` refuses, `update-controller.sh` reports that Git is not allowed to read a file | `fapolicyd` denies scripts that no package installed. |
| `Operation not permitted` from `python3 scripts/summarize_xccdf.py` or `/opt/ansible-venv/bin/ansible` | The same. |
| The installer stops at once and prints four rules | The same, caught before anything changed. |
| The installer stops at once: the rules are written, but the running `fapolicyd` does not apply them yet | The rules were written and not loaded, or loaded seconds ago; run `sudo fagenrules --load`, wait a few seconds and run the installer again. |
| The installer stops at once: a rule cannot name a path with a space in it | The lab folder or the guide's folder has a space in its path; move it. |
| A template for a playbook you just created fails with `Permission denied` | `umask 077` made the file `-rw-------`. |
| Every Semaphore job ends at once with `Unexpected Exception, this is probably a bug: cannot access local variable 'full_paths'` | You ran a playbook in the lab folder under `umask 077`, so Python made `playbooks/callback_plugins/__pycache__` for you alone, and Ansible stops where it cannot list a folder beside its plugins. `sudo python3.12 controller/check-controller.py` names the folder and prints the two commands that open it. An installation or update from `v1.17.0` on makes the folder beforehand, and then it stays open. |
| Semaphore does not start after `allow_filesystem_mark = 1`: `Failed to execute /usr/local/bin/semaphore` | `fapolicyd` now watches the service and the rules are missing. |

### Every job is unreachable on an Ubuntu machine hardened with `usg`

The task log says `Can't open user config file
/etc/ssh/ssh_config.d/00-cipher-list.conf: Permission denied` and
`/etc/ssh/ssh_config: terminating, 1 bad configuration options`, and your own
`ssh` command ends the same way. The readiness check reports
`"service_can_start_ssh": false`. `usg` writes those files for root only;
chapter 9, [An Ubuntu controller](09-security-benchmarks.md#an-ubuntu-controller),
has the cause. Make them readable again:

```bash
sudo chmod 0644 /etc/ssh/ssh_config.d/*.conf
```

### A job ends while it installs packages on the controller itself

The task stops without a result, and `journalctl -u semaphore` shows
`Stopping semaphore.service` in the middle of it. The package change stopped
Semaphore, which runs the job:

- **A library that Semaphore uses, on Ubuntu.** `needrestart` restarts the
  services that use an updated library. The guide's **Patch** and **STIG
  apply** playbooks suspend it where the target is the controller the run
  comes from. In a playbook of your own that installs or upgrades packages on
  the controller, give that task `environment: {NEEDRESTART_SUSPEND: "1"}`,
  and run `sudo needrestart` from the controller's terminal afterwards.
  Enterprise Linux has no such automatic restart.
- **PostgreSQL, on either system.** Semaphore needs it and goes down with it,
  and nothing suspends that. When PostgreSQL is among the updates that **Patch
  preview** lists for the controller, install them from its own terminal while
  no job runs, with `sudo apt-get upgrade` or `sudo dnf upgrade`.

### Semaphore stays stopped after Ubuntu updated PostgreSQL

Ubuntu installs security updates by itself, usually between 6 and 7 in the
morning. To update PostgreSQL it stops the database, and Semaphore stops with
it. On a controller installed before `v1.17.0` only the database starts again:
the UI does not answer and schedules do not run. Start Semaphore, then let
PostgreSQL's unit start it from now on:

```bash
sudo systemctl start semaphore
sudo bash controller/update-runtime.sh
sudo bash controller/update-runtime.sh --apply
```

The plan names it `Semaphore's start after a PostgreSQL update`, beside whatever
else is older than this copy of the guide. On Enterprise Linux an update
restarts the database, and Semaphore with it.

### Application allowlisting and temporary modules

Ansible may fail when an application allowlisting policy rejects a transferred
temporary Python module. SSH pipelining can avoid that transfer-and-execute
path; the supplied `ansible.cfg` enables it, for the targets and for tasks that
run on the controller. A task with `async` still writes its module to a file.
A task of your own that runs on the controller with `become` gets no terminal,
as over SSH. Validate sudo/TTY compatibility and preserve the host's intended
allowlisting policy.

For native RHEL SSG playbook execution, a root-owned private directory such as
`/var/tmp/ansible-benchmark` can be selected with `ANSIBLE_REMOTE_TMP`. Inspect
SELinux denials and file labels if configuration validation fails. Do not
remove `validate` or switch SELinux off to bypass the underlying failure.

### Structured output contaminated by diagnostics

Ansible's `script` action can use a PTY. Login/PAM diagnostics may become mixed
with a helper's JSON output. A suitable alternative is `command` with an
explicit argument list and script input on stdin, keeping stdout and stderr
separate. Parse the result and retain failures. Retrying a deterministic
formatting problem will not fix it.

See [Ansible SSH connection options](https://docs.ansible.com/projects/ansible/latest/collections/ansible/builtin/ssh_connection.html)
and [the command module](https://docs.ansible.com/projects/ansible/latest/collections/ansible/builtin/command_module.html).

## Controller checks

```bash
sudo python3 controller/check-controller.py
sudo systemctl status semaphore postgresql@16-main --no-pager  # Ubuntu
sudo systemctl status semaphore postgresql --no-pager          # Enterprise Linux
sudo journalctl -u semaphore -n 100 --no-pager
sudo ss -lntp
free -h
df -h
```

`port_3000_listening` or `port_5432_listening` false means Semaphore or
PostgreSQL is not listening at all, so read that unit's status and journal;
`port_3000_only_loopback` or `port_5432_only_loopback` false means it listens
beyond loopback. On Ubuntu, `postgresql_is_active` checks the cluster unit
`postgresql@16-main`, because the `postgresql` unit is a wrapper that stays
active while the cluster is down. `service_can_read_playbooks` false means that
something below the lab folder's `playbooks/` is closed to the `semaphore`
account; the lines below the report name it and the commands that open it.

Read logs locally and sanitize them before sharing. A successful `/api/ping`
response verifies an HTTP endpoint; follow it with an authenticated login and
an actual task. If a configured proxy is involved, verify its loopback bind,
upstream, original Host header and WebSocket forwarding. The direct SSH tunnel
does not require a reverse proxy.

## The admin password is lost

`/etc/semaphore/initial-admin-password` holds only the first password. When the
one you set in the UI is lost, or the only administrator has left, set a new
one with Semaphore's own command. It asks for the password, so that `sudo` does
not write it into the system's log. **Where: the controller, as your
administrator.**

```bash
sudo bash -c 'cd / && read -rsp "New password: " new && echo && [[ -n $new ]] &&
  runuser -u semaphore -- /usr/local/bin/semaphore user change-by-login \
    --login admin --password "$new" --config /etc/semaphore/config.json'
```

It answers `User admin <admin@example.test> changed!`, and the login works
without a restart. The password is in the process list while the command runs,
where the controller's other accounts can read it, so choose a temporary one
and change it in the UI at once. If the account also has a second factor and
that is lost too, remove it:

```bash
sudo bash -c 'cd / && runuser -u semaphore -- /usr/local/bin/semaphore user totp disable \
  --login admin --config /etc/semaphore/config.json'
```

`semaphore user --help` lists both commands.

When somebody who could use `sudo` on the controller has left, a new password is not
enough: [the recipe](runbooks.md#an-administrator-leaves) replaces the service key and the
sudo password as well.

## Installer interrupted or failed

The installer is intentionally one-time and refuses existing state. Preserve
its error, then return to the clean snapshot, create the VM again, or
[start over](stage-1-controller.md#start-over-after-a-stop), which removes what
the stopped run made. On a controller that was finished and is in use, none of
these is the way; [chapter 10](10-recovery.md) is.

Both installers download and check the Semaphore archive, and build
`/opt/ansible-venv`, before they create any state they refuse on a rerun. A
checksum mismatch deletes the download, and a failed `pip install` removes the
new virtual environment; fix the cause and run `--apply` again. The Ubuntu
installer installs PostgreSQL 16 after the virtual environment. If that install
fails before it creates `/etc/postgresql` or `/var/lib/postgresql`, it also
removes the new `/opt/ansible-venv`, so fix the cause and run `--apply` again;
if it fails after creating either, it says that a rerun would be refused, and
you start over as above. With either installer, if the `semaphore` account
cannot read the lab folder, the installer stops before seeding and prints the
`seed-semaphore.py` command to run once the permissions are fixed.

On a new Ubuntu VM, unattended upgrades can hold apt's locks for minutes. The
Ubuntu installer and `expose-semaphore.sh` wait up to ten minutes for the
package lock and retry `apt-get update` every 10 seconds, up to 30 times,
printing `apt-get update failed; another apt process may hold its lock.
Retrying in 10 seconds.` Let them wait.

With `--expose`, the controller is installed and seeded before the exposure
step. If `expose-semaphore.sh` or the readiness check after it fails, the
installer still prints its next steps, then `Only the --expose MODE step
failed. Do not run the installer again` with the two commands to run once the
cause shown above them is fixed, and exits with status 1.

Do not change a release checksum to match an unexpected download. Verify the
release, architecture and authenticated source first.

## Controller update stopped

`controller/update-controller.sh` stops before changing anything it should not,
and its message names the fix:

| Message | Next step |
| --- | --- |
| `No lab folder at ...; pass the --lab-dir the installer used.` | Rerun with `--lab-dir` set to the folder the installer used. |
| `Plan only. Resolve the N problem(s) above before you run it with --apply.` | Each problem line above says what to do; the plan exits with status 1 while any remains. |
| An uncommitted change to a guide file | When `.guide-files.json` is among the files, an earlier update wrote them and stopped before its commit: commit them together. Otherwise commit your own edit, or discard what an interrupted update wrote. |
| `Writing the guide's files stopped ...` | The update put back what it had written. Fix the cause, such as a full disk or an editor saving the file, and run it again. |
| `The password was accepted, but Semaphore also wants a second factor` | Pass an administrator's API token as `SEMAPHORE_API_TOKEN`; see [update a controller](controller-update.md). |
| `... may not change the templates of project ...` | Use an administrator's login or token, or the project owner's or a manager's. |
| `The project keeps its name ...: this login may not rename a project.` | Everything else was updated. Run the update once more as an administrator or the project's owner, or rename the project under its settings. |
| `... this release moved it to ...` | You edited a playbook that now lives in its feature's folder. Run the update with `--replace-edited`, then make your change again in the new file; the message names the `git show` command that prints your version. |
| `playbooks/host_vars holds values that Ansible reads only for a playbook directly in playbooks/` | Move the folder to `inventories/host_vars`, or `playbooks/group_vars` to `inventories/group_vars`, as the folder's owner, and run the update again. |
| `Kept template ...: schedule ... runs it` | Move those schedules or integrations to the per-system templates, then run `--apply --remove-replaced` again. |
| `... failed with HTTP NNN: REASON` | The text after the colon is Semaphore's own reason. |

## Benchmark result surprises

A completed scan with failed or manual controls is a result to investigate,
not a parser failure. An error, unknown outcome, empty result set, or a result
in which every rule is `notselected` is an assessment-quality problem: for the
last, check the profile ID with `oscap info FILE` or `usg list`. When a scan
stops with `The vendor scanner produced no results`, on Ubuntu the message
gives `usg`'s exit code and the end of its output; if `usg` rejected the
profile, set `stig_usg_profile` to an ID that `usg list` shows, as
[the security baseline catalog](appendices/security-baselines.md) explains. New packages can make more rules applicable, and
one rule can contain many result instances. Use [the benchmark guide](09-security-benchmarks.md)
and the original XML instead of relying on a green job label or a simple ratio.

## Before asking for help

Prepare a sanitized description of the expected outcome, the exact command or
template, software versions, selected target/ref, and the first relevant error.
Share only the minimum necessary output. Never include a private key, password,
token, configuration dump, database backup or unsanitized inventory.
