# Settings and your own playbooks

[Back to the guide](../README.md) · [Chapter 6: Semaphore](06-semaphore.md) · [Runbooks](runbooks.md)

The guide's playbooks carry their own defaults, and the installer copies them
into the lab folder. This page lists the few values that are meant to be
changed, how to change one without editing a playbook, and where playbooks of
your own belong. Editing a guide playbook works too, but the
[update tool](controller-update.md#do-read-the-plan) then treats that file as
yours and stops when a release changes it as well.

## Where each kind of setting lives

| What | Where | Who changes it |
| --- | --- | --- |
| The Semaphore service: its address, database and SSH options | `/etc/semaphore/config.json`, readable by root and the service | The installer, `expose-semaphore.sh` and `update-runtime.sh` |
| How Ansible behaves in a run | `ansible.cfg` in the lab folder | The guide; an edit of yours is kept by updates |
| The machines and their groups | `inventories/lab.ini` in the lab folder, and `inventories/prod.ini` once you use [Lab, Prod and All](inventory-environments.md) | `add-target.sh`, `onboard-target.sh`, `remove-target.sh` and `move-target.py` |
| The SSH key and the sudo password | Semaphore's Key Store: **Target SSH key** and **Target sudo password** | The installer and `lab-sudo.py` |
| A playbook's values, below | The playbook itself, overridden by a variable group | You, in Semaphore |

## The values you can change

| Variable | Default | Playbook | Meaning |
| --- | --- | --- | --- |
| `allow_reboot` | `false` | Patch, STIG apply | Patch reboots a target when the system asks for it; STIG apply always reboots it once after the fixes. The seeded variable group **Allow required reboot** sets it. |
| `report_disk_limit` | `90` | Health report | Percent in use of the fullest local file system, from which a host needs attention. |
| `report_memory_limit` | `90` | Health report | Percent of memory in use from which a host needs attention. |
| `report_update_limit` | `1` | Health report | Number of pending updates from which a host needs attention. With weekly patching, `0` keeps them out of the last line; the count stays in the list above it. |
| `report_package_days` | `2` | Health report | Age of the package data, in days, from which a host needs attention, also with `report_update_limit` at `0`. Where only the weekly Patch refreshes the data, take `8`. |
| `report_password_days` | `14` | Health report | Days left until the password of `svc_ansible` expires, from which a host needs attention. |
| `report_units_shown` | `5` | Health report | How many failed units the report names. |
| `report_attention_fails` | `false` | Health report | End the job in error when a host needs attention, after every host's report. Semaphore sends [its e-mail](16-semaphore-operations.md#check-recipients-and-delivery) only for a job that failed. |
| `stig_fips_mode` | `false` | STIG apply | With `true`, the job also switches FIPS mode on with the vendor's own tool, after the fixes and before its restart. The content leaves that to you, except on Oracle Linux. [Chapter 9](09-security-benchmarks.md#what-the-content-leaves-to-you) says what to know first. |
| `stig_profile_el` | `xccdf_org.ssgproject.content_profile_stig` | STIG audit and apply | The vendor profile on Enterprise Linux. |
| `stig_usg_profile` | empty | STIG audit and apply | The profile `usg` uses on Ubuntu. Empty takes the STIG release that `usg list` shows, its latest; `stig-v1r1` stays with the first. |
| `stig_content_file`, `stig_content_profile` | empty | STIG audit | A DISA SCAP benchmark from the lab folder's `content/` folder and its profile. The seeded **DISA SCAP file ·** groups set both. |
| `stig_tailoring_file` | empty | STIG audit and apply | An exceptions file; without it, `tailoring-NAME.xml` or else `tailoring.xml` in `content/<system>/<version>/` is used when it exists. |
| `stig_fetch_remote_resources` | `false` | STIG audit and apply | Let `oscap` download what the content refers to: one check on AlmaLinux and Oracle Linux, none on RHEL 9 and Rocky Linux. |
| `lab_example_users` | `lab_alice`, `lab_bob` | Users | The example accounts; each name starts with `lab_`. |
| `lab_web_message` | `I deployed this page with Ansible.` | Webserver | The sentence on the example page. |

[Chapter 9](09-security-benchmarks.md) explains the STIG values, and
[the runbooks](runbooks.md#check-every-machines-health) the report's.

## Do: change a value with a variable group

**Where: Semaphore, as its administrator.** A variable group's **Extra
variables** reach the playbook as `--extra-vars`, which outrank the playbook's
own values. A file under `inventories/group_vars/` cannot change these:
Ansible ranks a play's variables above the inventory's.

1. Open **Variable Groups → New Group**, and name the group after what it
   does, for example `Health report at 80 percent`.
2. Switch **Extra variables** from **Table** to **JSON**, and replace the
   editor's `{}` with the values:

   ```json
   {
     "report_disk_limit": 80,
     "report_memory_limit": 80
   }
   ```

3. Open the template, here **Health report**, and choose that group under
   **Variable Groups** in place of **Defaults**. To keep the seeded template
   as it is, copy it first and change the copy. With Prod in use, choose the
   group in the template of the same name on the **Prod** tab too: each template
   has its own groups.

**Check:** run the template; the report now names a host from 80 percent on.

## Your own playbooks

The lab folder has one folder per feature under `playbooks/`: `baseline/`,
`patching/`, `operations/`, `stig/` and `examples/`. `tasks/` and `vars/` hold
what those playbooks share.

Put playbooks of your own in `playbooks/site/`, and name the path, such as
`playbooks/site/my-playbook.yml`, as the **Path to playbook file** of a template
on a tab of your own. The update tool never changes a file it did not put
there. One folder below `playbooks/`, a playbook imports the guide's checks of
the limit and the operating system like this:

```yaml
- name: My play
  hosts: lab
  gather_facts: false
  pre_tasks:
    - name: Check scope and supported operating system
      ansible.builtin.import_tasks: ../tasks/preflight.yml
      tags: always
```

Keep values that belong to your machines, not to a playbook, such as a
`site_backup_folder` of your own, in `inventories/group_vars/` or
`inventories/host_vars/` in the lab folder. Ansible reads those two folders
beside the inventory for every playbook, whichever folder the playbook is in; it
does not read a `group_vars/` at the top of the lab folder. The lab folder's
`.gitignore` keeps `inventories/` out of its Git history.

Do not set `ansible_host`, `ansible_port` or `ansible_connection` there. The
guide reaches a machine at its inventory address on port 22, and its scripts
refuse one whose variables say otherwise.
