# Find a playbook in Semaphore

Open **Ansible Automation → Task Templates**. **All** lists every template.
Start with **Checks** to see what answers before you make changes. On a
narrow screen, use the arrows beside the tabs to see the rest.

| Tab | What to run |
| --- | --- |
| **Checks** | **Ping** checks SSH and Python. **Health report** reads system health without sudo. |
| **Baseline** | Review **Baseline preview** before **Baseline apply**. **Set the sudo password** gives every machine [the same new password](08-operations.md#set-or-renew-the-sudo-password), or renews the present one. |
| **Patching** | Start with **Patch preview**. Choose **Patch, no reboot** or explicitly allow a required reboot. |
| **Reboot** | **Reboot one target** requires a single host and confirmation. |
| **STIG · RHEL 9** | Audit or apply to RHEL 9. A second audit accepts a DISA SCAP file. |
| **STIG · AlmaLinux 9** | Audit or apply to AlmaLinux 9. |
| **STIG · Rocky Linux 9** | Audit or apply to Rocky Linux 9. |
| **STIG · Oracle Linux 9** | Audit or apply to Oracle Linux 9. A second audit accepts a DISA SCAP file. |
| **STIG · Ubuntu 24.04** | Audit or apply to Ubuntu 24.04. A second audit accepts a DISA SCAP file. |
| **Examples** | **Users** and **Webserver** ask for the one machine to change. **Webserver** replaces its whole nginx configuration. |
| **Prod** | Only once you [set up jobs for Prod](inventory-environments.md#run-jobs-on-prod): the checks, Baseline, Patch, reboot, sudo password and STIG jobs for the machines in Prod. |

The 29 templates on a new controller have one feature tab each, ten tabs in
all. **Prod** adds an eleventh with 13 templates. A tab only organizes the list.
Check **Inventory**, **Limit** and the reboot option before starting a job.
Tabs do not restrict permissions or select hosts. While a machine is off, leave
it out of a Health report, Baseline or Patch job with
[`!NAME` beside `lab` in **Limit**](08-operations.md#when-one-machine-is-off).

For **Lab**, **Prod** or **All** machines, [set up Ping by inventory](inventory-environments.md).
Choose **Run → Inventory** on that template. The **All** tab above always
lists templates, regardless of the inventory you chose.

A template you delete comes back with the next update, because the project
lacks it. To get one out of sight, move it to a tab of your own with its **View**
field; updates leave it there.

## Organize an existing project

Earlier guides put **Ping** under **Baseline** or **Lessons** and **Health
report** under **Operations** when present. You can always find them in **All**.
A normal controller update retains the previous layout. To adopt the new one
without upgrading the controller, use this guide's `controller/organize-tabs.py`
and `controller/seed-semaphore.py` together in a separate directory.

From this copy of the guide on the controller, run the preview while nobody
is editing tabs or templates. It uses Semaphore's loopback API and your
installer's admin login, or the same `SEMAPHORE_API_TOKEN` as the updater.

```bash
sudo python3.12 -I controller/organize-tabs.py --plan
```

Check the printed project name, ID, tab positions and proposed template moves.
For a renamed project or duplicate project names, supply `--project-id` with
the numeric ID from the project URL. For a different local playbook folder,
supply `--lab-dir` with its absolute path. Use the same options for every run.
With an API token in your environment, use
`sudo --preserve-env=SEMAPHORE_API_TOKEN` in place of `sudo`.

If the plan matches your project, take a current controller backup, then run
the following commands.

```bash
sudo python3.12 -I controller/organize-tabs.py --apply
sudo python3.12 -I controller/organize-tabs.py --plan
```

The second command should report `No tab changes needed.` Refresh **Task
Templates** and check **Checks**. The script adds no jobs or templates,
runs no playbooks and leaves inventory, credentials, schedules and the **Prod**
tab alone, which can then stand before **Examples**. A tab that an update added
at the end, such as **STIG · Oracle Linux 9**, moves to its place.
It reuses existing tab IDs when renaming **Operations** to **Reboot** or
**Lessons** to **Baseline**. An older project with only 12 templates keeps
its single **STIG** tab. Only existing jobs are grouped.

The script recognizes guide templates by name, Ansible playbook path,
repository and file inventory. It leaves templates on personal tabs in
place. If it reports a shared, filtered, hidden or duplicate tab, review it
in the UI. For a manual project, use the pencil by **All** to manage tabs
and the **View** field on each template to assign one.

## Review or undo a change

The first write saves the previous views and full templates in a private
`semaphore-tabs-*.json` file under `/root/ansible-lab-update`. Treat the file
as sensitive. Changes are verified individually. An interrupted run can leave
some changes in place. If a `pending-template-*.json` record exists, compare
that template with its saved settings and restore any missing settings before
clearing the record. Then review a new plan.

To undo the layout manually, use the pencil to restore the original titles
and order from the saved **views**. Match each template's saved **view_id**
to that list and restore its **View**. Remove only newly created, empty tabs.
Keep the original templates so their history and schedule links survive.
