# Validation record: what the vendors' STIG content leaves open, December 2026

[Back to validation and limits](../VALIDATION.md)

On 28 December 2026 the question was what is still open after the vendors' own
fixes, and how much of it a job can close without changing their content. It
ran on seven new Proxmox VMs. Every job ran from Semaphore.

The controller had the candidate for release `v1.18.0`. That candidate also had
a job that set the boot loader's password. The job is not in the release: the
password stays with the machine's owner. Where it matters, this record says
whether a machine's boot loader had a password.

## Where

| Role | Systems |
| --- | --- |
| Controller | AlmaLinux 9.9, installed new from the candidate, Semaphore 2.19.21, ansible-core 2.21.7 |
| Targets that start with BIOS | RHEL 9.8 and Ubuntu Pro 24.04.5, both copies of registered machines; Oracle Linux 9.8, Oracle's image |
| Targets that start with UEFI | AlmaLinux 9.9, Oracle Linux 9.8 and Ubuntu 24.04.5, the publishers' cloud images |
| Content | `scap-security-guide` 0.1.82 on the three Enterprise Linux systems, `usg-benchmarks` 24.04.8 on Ubuntu Pro |

The RHEL copy had lost its registration and had no package repositories. Red
Hat's FIPS tool ran on it; a whole **STIG apply** did not. For that see
[the Azure record](2026-12-azure.md), where RHEL 9.9 ran it.

## FIPS mode in the same run

| What ran | Result |
| --- | --- |
| **STIG apply** on Ubuntu Pro with `stig_fips_mode` | `pro enable fips-updates` ran after the fixes; after the job's restart the kernel was `6.8.0-163-fips` and `UBTU-24-600030` passed. 391 seconds for the whole job. |
| **STIG apply** on hardened AlmaLinux 9.9 with `stig_fips_mode` | `fips-mode-setup --enable` ran; after the restart `RHEL-09-671010` passed and the rule about the crypto policy still passed. 176 seconds. |
| The same before the job looked at the kernel and at `/etc/system-fips` | Nothing was switched on. `fips-mode-setup --is-enabled` ends with 1, not with 2, on a machine whose crypto policy the fixes have set, so the first version of the step skipped itself. |
| Red Hat's `fips-mode-setup --enable` on RHEL 9.8 and a restart | 47 seconds; `/etc/system-fips` was there at once, the kernel said 1 after the restart, the system was `running`, and Red Hat's scanner passed `RHEL-09-671010`. |
| **STIG apply** on Oracle Linux 9.8 with `stig_fips_mode` | The step skipped itself: Oracle's own fix had switched FIPS mode on. |
| Ping and **Health report** on the machines in FIPS mode | Passed. |

## Fixes that ran and did not take

| System | Rule | Cause |
| --- | --- | --- |
| Ubuntu Pro 24.04 | Six rules about packages: the audit service and its plugins, chrony, `nss` and `pam` for SSSD, `opensc` | The package lists were from September. `apt` got `404 Not Found` for versions that the archive no longer has, and `usg` went on. After that apply the scan said that 99 rules did not apply and 118 passed. With the lists refreshed first, on the same machine from its snapshot: 8 did not apply and 209 passed. |
| Ubuntu Pro 24.04 | `UBTU-24-700010`, log file modes | `apt` sets `/var/log/apt/history.log` to 644 at every run. |
| Ubuntu Pro 24.04 | `UBTU-24-100660`, the SSSD service | The service is enabled and fails: it has no domain. |
| Oracle Linux 9.8 | `OL09-00-000300`, AIDE's database | The database was built. AIDE 0.19.2 names it `database_in` in `/etc/aide.conf`, and the content looks for `database`. |
| Oracle Linux 9.8 | `OL09-00-001080`, password hashes | Both accounts with a password have SHA-512 hashes. root is locked as `!!*`, which the check does not take for locked; with `!!` the rule passed. |

With a package source that does not answer, **STIG apply** ended after 110
seconds with "No fix was applied", before the first fix.

## The boot loader's password

The vendors' content has no fix for it, and the release has no job for it.

- **The vendor's `grub2-setpassword` does not run from a job.** Started under
  Ansible on RHEL 9.8, Oracle Linux 9.8 and AlmaLinux 9.9, it ended with code 1
  and wrote nothing. The script runs with `sh -e` and calls `stty`, which fails
  where there is no terminal.
- **The candidate's job** wrote the hash from `grub2-mkpasswd-pbkdf2`, on Ubuntu
  from `grub-mkpasswd-pbkdf2`, into the boot loader's settings. The vendors'
  scanners then passed `RHEL-09-212010` and `RHEL-09-212020` on RHEL 9.8 and
  AlmaLinux 9.9, `OL09-00-001115` and `OL09-00-000050` on Oracle Linux 9.8 and
  `UBTU-24-102000` on Ubuntu Pro, and every machine restarted without a
  question. That is how some machines below came to have the password.

## What one apply left open

Each row is one **STIG apply** with its restart.

| System, and what ran | Failing before | After | CAT I after | Time |
| --- | --- | --- | --- | --- |
| AlmaLinux 9.9, UEFI, no boot loader password: apply | 262 | 16 | 3: `RHEL-09-212010`, `RHEL-09-212020`, `RHEL-09-671010` | 196 seconds |
| The same machine, with a boot loader password by then: apply with the setting | 14 | 13 | 0 | 176 seconds |
| Oracle Linux 9.8, UEFI, no boot loader password: apply | 258 | 17 | 3: `OL09-00-000050`, `OL09-00-001115` and disk encryption | 401 seconds |
| Oracle Linux 9.8, BIOS, with a boot loader password: apply | 256 | 15 | 1, disk encryption | 314 seconds |
| Ubuntu Pro 24.04, BIOS, with a boot loader password: apply with the setting | 63 | 8 | 0 | 391 seconds |

On AlmaLinux the setting closed one rule, the one about FIPS mode, and opened
none. So with the setting, and without a boot loader password, what is
left in CAT I is the boot loader's rules, and on Oracle Linux disk encryption as
well. The apply's last message named the setting while the rule about FIPS mode
failed, and not afterwards.

## The update from `v1.17.0`

A second AlmaLinux 9.9 controller was installed from the public release
`v1.17.0` and updated to the candidate the way
[the update page](../controller-update.md) says.

| Step | Result |
| --- | --- |
| The plan of `update-controller.sh` | Three files to update, and the candidate's job to add as one file and one template. |
| `--apply` | "Updated to v1.18.0. The readiness check passed." |
| The plan again, and `update-runtime.sh` | Nothing to change; nothing to do. |
| **Health report** from that controller | Ran. |

## Not covered

- **The release as it was published, on a machine.** After these runs the job
  was taken out, with its line in **Health report** and its hint in the last
  message of **STIG apply**. Nothing else in the playbooks changed, and the
  release's tests ran.
- Azure's Oracle Linux image, on which six rules about kernel options stayed
  open after their fixes on 27 and 28 December. Oracle's own image passed all six
  here, with BIOS and with UEFI.
- A whole **STIG apply** with `stig_fips_mode` on RHEL itself.
