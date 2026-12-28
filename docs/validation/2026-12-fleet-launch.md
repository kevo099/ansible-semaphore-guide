# Validation record: a full launch on a small fleet, December 2026

[Back to validation and limits](../VALIDATION.md)

On 25 December 2026 release `v1.16.0` was launched the way a new reader would,
on new VMs, and then used until something broke. Release `v1.17.0` repairs what
was found, and its final state ran on the same machines before it was
published. This record says what ran and what remains unverified.

## Where

Disposable VMs on one Proxmox VE node and, for RHEL, on AWS, deleted afterwards,
with up to ten targets in one inventory. The VMs on Proxmox were made through its
API with the settings of the setup page's `qm` commands.

| Role | Systems |
| --- | --- |
| Controllers | Ubuntu 24.04.5 and AlmaLinux 9.9 from the publishers' cloud images: installed by the first-boot file, from the setup page's seed ISO and by hand from Stage 1, and one that began as release `v1.13.0` |
| Targets | Ubuntu 24.04.5, AlmaLinux 9.9, Rocky Linux 9.9 and Oracle Linux 9.8 cloud images; a copy of an Ubuntu Pro machine; a copy of a RHEL 9.8 machine whose subscription no longer worked |
| On AWS, for an hour | Three RHEL 9.8 controllers, one that its first-boot file installed as release `v1.13.0`, a new one and a restored one; RHEL 9.8 targets and an Ubuntu Pro 24.04 target, from the vendors' own images. RHEL got its packages from Red Hat's update servers in the cloud, without a registration of its own, as pay-as-you-go images do elsewhere |

## What `v1.16.0` did as described

| Step | Result |
| --- | --- |
| The first-boot file as vendor data on new VMs, with the image's pending updates installed first | Ready 89 seconds after power-on on Ubuntu, 115 on AlmaLinux with HTTPS. |
| The setup page's seed ISO, built with its commands and attached to a new Ubuntu VM | Ready after 58 seconds. |
| `onboard-target.sh` with three machines in one command | 4.6 seconds. An unsupported system was refused with its reason. |
| `cloud-init.yaml` on four new VMs | Prepared 14 to 18 seconds after power-on. |

## Faults found on machines, and what `v1.17.0` does

| What happened on `v1.16.0` | With `v1.17.0`, on the same machines |
| --- | --- |
| **STIG apply locked Ansible out.** `svc_ansible`'s password was 75 days old. The fixes set a limit of 60 days, and the next login failed with `Password change required but no TTY available`. | The apply refused before the first fix. The command it prints renewed the password, and the next apply went through. |
| **A machine that went away held the job, and with it the queue,** for 980 seconds. | The job ended after 135 seconds, also for a machine that disappeared in the middle of a command. |
| **A PostgreSQL package update on an Ubuntu controller stopped Semaphore,** and nothing started it again. | Semaphore came back by itself, on a new controller and on one that the updater had repaired. On AlmaLinux it always had. |
| **One command-line run under umask `077` broke every later Semaphore job.** It left a folder of compiled Python that the service could not read. | The readiness check named the folder, the update opened it, and the same run did no harm afterwards. |
| **Ubuntu: Patch preview showed no change and Health report said `OK`** with 60 updates pending, 48 of them security updates, because the package lists were 12 days old. | The report said `unknown (package data 11 d 20 h old)`. The preview showed the 60, and the apply installed them. |
| **One machine that was off blocked Baseline and Patch** for all the others. | The job named it and the Limit to go on with; preview and apply passed with that Limit. |
| **Oracle Linux prepared itself through cloud-init** and was then refused by every playbook. | It is supported. New VMs with AlmaLinux 10.3 and Ubuntu 26.04.1 refused at first boot and printed nothing to paste. |
| **Health report did not count updates on RHEL with Microsoft's repository,** which the Entra login package brings. `dnf` asked `svc_ansible` to accept the key that signs the repository's data, and an account without sudo cannot. | It counts them: 217 on that machine. |

A patch run on three Prod machines was given a first machine that installed its
updates and then refused new logins. The run stopped there, named the two
machines it had not started, and they still had all their updates pending.

## Installing, updating, recovering

| Step | Result |
| --- | --- |
| The final release by its own first-boot file on empty VMs, fetched from a Git server in the test network | Ubuntu 57 seconds after power-on, AlmaLinux with HTTPS 38 seconds, no SELinux denial. |
| Both installers by hand, with a locale sent along that the machines do not have | Ubuntu 49 seconds, AlmaLinux 20 seconds. |
| Installations killed while the database was set up, and later at the lab folder on Ubuntu and at Semaphore's configuration on AlmaLinux | Cleared with the commands of Stage 1, "Start over after a stop", and installed again. The commands refused beside a running installer and on a finished controller. |
| A controller from `v1.13.0` updated as [the update page](../controller-update.md) says | Both parts applied, the second run had nothing to do. Its own template, its schedule and a template whose Limit its owner had changed were kept; the schedule fired. With HTTPS set up by `v1.13.0`'s script, the UI answered over HTTPS before and after. |
| The same controller with groups of its own named `test` and `prod` in `lab.ini`, and template copies with those Limits | All Lab jobs and the copies ran after the update, each apply after a preview with its Limit. Then the groups were taken out and the `prod` machine moved to Prod as [the page](../inventory-environments.md#from-groups-of-your-own-in-labini) says: its jobs ran on the **Prod** tab, and the copies stopped before they reached a machine. |
| Files that were filled in with `v1.13.0`: `onboard-linux.sh`, and `cloud-init.yaml` on a new VM | The updated controller took the lines they printed, and **Ping** passed. |
| `update-runtime.sh` from Semaphore 2.19.12 to 2.19.21 | 2.7 seconds on Ubuntu, 11 on AlmaLinux. |
| The same with a release that does not start, one whose database step fails, a full disk, and an SSH session that died in the middle | After the first three, the earlier Semaphore ran with its templates and keys intact. After the lost session it ran as well, but ansible-core was missing until the update ran a second time. |
| Going back later with the page's commands | Semaphore 2.19.12 and ansible-core 2.21.4 with the saved database; readiness passed. |
| [Chapter 10](../10-recovery.md)'s capture and restore, Ubuntu to an empty Ubuntu VM | Readiness passed, the same 28 templates and 3 keys, and with the original switched off Ping and Baseline ran from the restored controller. |
| The same on RHEL 9.8 on AWS, with the commands that the chapter has now for Enterprise Linux | Readiness passed, 30 templates, 3 keys and 17 tasks as before, no SELinux denial. With the original switched off, Baseline and a **STIG apply** ran from the restored controller. |
| `install-controller-el9.sh --apply --expose https` on an empty RHEL 9.8 instance | 57 seconds, readiness passed, no SELinux denial. |
| The update page on a RHEL 9.8 controller that its `v1.13.0` first-boot file had installed in 132 seconds | Both parts applied, `update-runtime.sh` in 8 seconds, the second run had nothing to do. |
| On 28 December, the update in one jump against a local Semaphore 2.19.12 whose project the public `v1.13.0` seeder had filled, and again with `v1.16.0` | The plan listed one tab, one variable group, five templates to add and fourteen that get a Limit. It applied without an error, and a second run had nothing to change. The Prod setup and the next update added the **Prod** tab with 13 jobs. The same data then ran under Semaphore 2.19.21, and **Set the sudo password** got its two answers as environment variables under both versions. This was no controller: it had SQLite in place of PostgreSQL, and `update-runtime.sh` did not run. The same jump then ran on two RHEL 9.9 controllers, as [the Azure record](2026-12-azure.md#the-second-review-on-six-new-vms) shows. |
| A lost admin password, chapter 11 | The old one was refused, the new one worked without a restart. |

In the browser, Semaphore's Run dialog starts with the Limit `lab`. `!NAME`, added
beside it with **+**, left the machine that was off out of the preview and the
apply. A plain name beside `lab` was refused before a connection, and `lab`
changed to that name ran on that machine only.

On a controller updated from `v1.16.0`, **Ping** and **Health report** on ten
machines took 6 and 14 seconds. A second **Baseline apply** reported `changed=0`
on every machine that had the first one.

## Onboarding

On AWS the new-VM file is larger than the 16 KB that EC2 takes. Compressed with
`gzip` it prepared a RHEL 9.8 instance, and the one command from the controller
gave it its password and added it.

From an AlmaLinux controller to Ubuntu 24.04 and AlmaLinux 9.9 machines: an
`svc_ansible` that another tool uses kept its key and its rights when it was
refused; a batch named one reason per machine; machines with the same host
name, clones with the same host keys, a Prod machine under another address, a
port in the address, an expired password, a system account and an account from
outside `/etc/shadow` were refused or accepted as the pages say. A second
administrator whose home is closed to others onboarded, removed and added a
machine.

## STIG

Failing rules of the vendor's own profile, before and after one **STIG apply**
with a restart:

| System | Content | Before | After | Time |
| --- | --- | ---: | ---: | --- |
| AlmaLinux 9.9 | 0.1.82, V2R9 | 262 | 18 | 194 s |
| Oracle Linux 9.8 | 0.1.82, V1R6 | 258 | 18 | 286 s |
| Rocky Linux 9.9 | 0.1.83, V2R10 | 259 | 18 | 173 s |
| Ubuntu 24.04 with Ubuntu Pro | `usg` 24.04.9, V1R6 | 67 | 10 | 269 s |
| Ubuntu Pro 24.04 on AWS | `usg` 24.04.9, V1R6 | 69 | 11 | 540 s |
| RHEL 9.8 on AWS | 0.1.83, V2R10 | 257 | 17 | 358 s |
| RHEL 9.8 without a working subscription | 0.1.82, V2R9 | 266 | 37 | 226 s |

Without a subscription 26 of the 37 are rules whose fix installs a package, which
that copy could not. For this scan `openscap-engine-sce` came from AlmaLinux.

**Oracle Linux.** Oracle's cloud image has the kernel but not the package named
`kernel` or `kernel-uek`. The content asks for exactly those names to decide
whether kernel rules apply. Without them the audit skipped 385 of 484 rules and
reported 23 failures. The playbook now installs `kernel-uek` of the running
version.

**DISA's own files.** One **Prod · STIG audit, DISA SCAP file** read each
machine's benchmark: Oracle Linux V1R5 gave 147 pass, 230 fail and 21 not
applicable. The Ubuntu V1R6 scan of a machine with 1 GiB of memory was ended by
the kernel after 14 minutes; DISA's profile without its seven slow rules took 17
seconds.

**The administrator's sudo.** On an AlmaLinux 9.9 machine that was hardened
already, a password given through `svc_ansible` was not enough: the account was not
in `sudoers` any more. As a member of `wheel` it could use `sudo` again. On another
one the administrator got the password and the group before the apply, as
[chapter 9](../09-security-benchmarks.md#the-seeded-stig-templates) says, and kept
`sudo`.

**Exceptions file.** On AlmaLinux 9.9 an audit left out the rule that the file
names, and it named an ID that the content does not have. **STIG apply** refused
before the first fix because of that ID. No fixes ran with an exceptions file in
December.

### A machine that serves an application

An AlmaLinux 9.9 cloud image with nginx from its package and two programs in
`/opt`, each with its own port and service, checked from another machine.

| Run | Result |
| --- | --- |
| **STIG apply** with restart, without the check that `v1.17.0` has now | The job was green, 258 open rules became 18, and **no other machine reached any of the three**: the fixes had started `firewalld`. The services ran. After a restart the two in `/opt` failed, stopped by `fapolicyd`. |
| The same machine, **STIG apply** of `v1.17.0` | Refused after 29 seconds, before the first fix, with the three ports, both files and the commands to run first. |
| Those commands, then the apply | All three reachable after the apply, the restart and another restart of their services. |
| A controller with HTTPS, hardened by its own job | Refused because of port 443. Opened as the message says, the page answered over HTTPS after the apply and after the restart. |
| RHEL 9.8 with the same three applications and Microsoft's login packages, prepared as this chapter and the next section say | 253 open rules became 17. All three stayed reachable, also after 217 updates to RHEL 9.9 and another restart. |
| A new RHEL 9.8 controller with HTTPS, hardened by its own job, then restarted | Refused first because of port 443. Afterwards the page answered, and with chapter 9's four rules the administrator's Git and the update tools worked. |
| A machine with SSH only | Not refused. |

### Entra ID login

Microsoft's `aadsshlogin` was installed on Rocky Linux 9.9, without Azure
behind it. It edits the PAM files, the name service switch and `sshd_config`.

| Rocky Linux 9.9 | Open rules before | After STIG apply |
| --- | --- | --- |
| Without Entra ID login | 259 | 18 |
| With it | 258 | 32: fourteen fixes refused, because `authselect` did not manage the edited PAM files |
| With it, after [the custom profile](../09-security-benchmarks.md#machines-whose-pam-files-another-product-changed) | 257 | 18 |
| With it, the profile made after the first apply, then a second apply | 32 | 15, all without an automatic fix |

Entra's PAM lines, the name service switch and the SSH settings for Entra
accounts were still there. The rule in `/etc/sudoers.d/aad_admins`, which gives
Entra administrators `sudo` without a password, was commented out. **A real sign-in with an Entra account was not
tested.**

On an AlmaLinux 9.9 machine without Entra ID login a single line added to
`/etc/security/limits.conf` also made the fixes refuse: 31 open rules after the
apply, 13 of them refused. After `authselect select sssd --force` and a second
apply 16 were left, all without an automatic fix.

## Prod

[The Lab, Prod and All page](../inventory-environments.md) was followed on the
controller updated from `v1.13.0`, with the inventories made by hand. The one command
that makes them now ran on controllers in [Azure](2026-12-azure.md). Each side's jobs
reached only its own machines, a name from the other side failed before any connection, and a Prod
apply refused to run on a Lab preview. A patch run with restarts took three Prod
machines on three distributions one after the other in 361 seconds.

## A playbook from another team's repository

DISA's Ansible role for RHEL 9, release V2R10, ran from a private repository
over HTTPS with a read-only login. [The page](../team-playbooks.md) has the
steps.

| Run | Result |
| --- | --- |
| Wrong token | `Authentication failed`, before anything ran. |
| Right token, no collections named | `couldn't resolve module/action 'ini_file'`. |
| With `collections/requirements.yml` in the repository | Semaphore installed both collections; the check run passed in 167 seconds. The token was not in the log. |
| Real run on AlmaLinux 9.9, minimal image | 241 changes, then a stop at `service auditd restart`: the package `initscripts-service` was missing. |
| Real run on Rocky Linux 9.9 with Entra ID login | **SSH did not come back.** The role had added its settings inside the `Match` block that `aadsshlogin` puts at the end of `sshd_config`. The check run had been green. |
| The same machine, prepared with the page's commands | 246 changes, no failure, restarted, reachable. |
| An AlmaLinux 9.9 machine, prepared with `authselect select sssd --force` and the package | 248 changes, no failure. **STIG apply** on top of it went from 77 open rules to 16, on the Rocky Linux machine from 74 to 16. |
| A fresh RHEL 9.8 machine on AWS with Microsoft's login packages, prepared with the page's commands | 245 changes, no failure, restarted, reachable. **STIG apply** on top of it went from 73 open rules to 15. |
| The application server from the STIG section, prepared the same way and with its ports open and its folders trusted | 245 changes, no failure, and all three applications reachable after the role's restart and one of their services. |

## Not tested

- Azure, and a real sign-in with an Entra account. Both followed two days later:
  [the record for Azure](2026-12-azure.md).
- The update of a registered runner.
