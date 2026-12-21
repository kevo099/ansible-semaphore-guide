# Choose Lab, Prod or All

Use **Run → Inventory** in Semaphore for a connectivity check. To move a
machine, use the controller's numbered menu. It lists the current environment,
alias and address and asks you to confirm the alias. There is no additional
service or plugin.

Use this option for machines that can share a trusted controller, project
and SSH identity. **Inventory names do not isolate permissions.** Keep separate
projects, credentials and runners where production requires separate access.
Moving a name cannot grant or revoke SSH or sudo, provision a machine or move
a VM between networks.

The installer and updater leave this feature optional. Complete the two
setup steps below once per project. The original **Ping** template still
uses `lab.ini`. The separate **Ping by inventory** template lets you choose
which machines to check. The **All** tab in Task Templates lists jobs.

| Selection | Before moving a host | After moving one of two hosts to Prod |
| --- | --- | --- |
| Lab | Both hosts | The host that stayed in Lab |
| Prod | Empty, so Ping should stop | The host you moved |
| All | Both hosts | Both hosts, each once |

## Set up once

Pause affected schedules and let running jobs finish. From this copy of the
guide on the controller, run as the editor who owns the lab folder, without sudo.

```bash
python3.12 -I controller/move-target.py
```

Review the plan. Type `SETUP` to keep every existing host in Lab and create
an empty Prod. Press Enter at the host list to exit. The default folder is
`/opt/ansible-lab`. For a different installation add `--lab-dir /path/to/folder`.

In **Ansible Automation → Inventory**, keep the existing **Inventory file**
entry. You can rename it **Lab** in place. Keep its credentials and ID.
Use **New Inventory → Ansible Inventory** twice for Prod and All.
Use **Type → File** and **Repository → Local playbooks** for all three.

| Name | Path to inventory file | Membership |
| --- | --- | --- |
| Lab | `inventories/lab.ini` | Existing targets and every new join |
| Prod | `inventories/prod.ini` | Only the machines you move here |
| All | `inventories/all` | Lab and Prod together, read on each run |

Use the approved **Target SSH key** for **User Credentials** if it can reach
both sets. Leave **Sudo Credentials** empty on Prod and All. All takes one
SSH identity. Skip that combined job if the environments require different keys.

The All path is an [Ansible inventory directory](https://docs.ansible.com/projects/ansible/latest/inventory_guide/intro_inventory.html#organizing-inventory-in-a-directory).
Its links follow both INI files and their shared `host_vars` and `group_vars`
folders, including ones created later. Leave these links alone. Using the
whole `inventories/` directory could pick up unrelated files. Static copies
in Semaphore would miss later joins.

## Select an inventory in the UI

The original **Ping**, **Health report** and change templates stay scoped to Lab.
Keep their existing settings. To check other inventories, install the
[optional Ping example](../examples/semaphore/inventory-ping.yml) once as
the editor. This example uses the default lab folder and refuses to overwrite
an existing playbook.

```bash
(
  set -eC
  umask 027
  site=/opt/ansible-lab/playbooks/site
  mkdir -p "$site"
  cat examples/semaphore/inventory-ping.yml > "$site/inventory-ping.yml"
)
```

1. Choose **Task Templates → New template → Ansible Playbook**. Name it
   **Ping by inventory**. Leave it on the built-in **All** tab or use a
   tab of your own.
2. Set **Repository** to **Local playbooks**, **Path to playbook file** to
   `playbooks/site/inventory-ping.yml`, and **Inventory** to Lab.
   Use the unchanged **Defaults** variable group. Leave Limit and CLI args
   empty. Leave privilege escalation off.
3. Under [**Prompts**](https://semaphoreui.com/docs/user-guide/task-templates)
   enable only **Inventory**. Save, click **Run** and choose a populated
   inventory. Read the selected source and counts in the output, then the host
   recap. An empty selection fails. The check uses Ansible Ping without sudo.

The selector offers the project's Ansible inventories. A failed lookup can
fall back to the saved default, so keep Lab as the default. Keep this prompt
off change jobs. A different inventory does not replace the play's host
pattern or a saved Limit.

## Move one machine

Wait for jobs to finish and pause schedules before moving hosts. Run the menu
again, select a number and type the exact alias to confirm. Enter cancels.
All updates automatically. For scripts, preview before adding `--apply`.

```bash
python3.12 -I controller/move-target.py list
python3.12 -I controller/move-target.py move lab-ubuntu --to prod
python3.12 -I controller/move-target.py move lab-ubuntu --to prod --apply
```

To reverse that move, use the same alias.

```bash
python3.12 -I controller/move-target.py move lab-ubuntu --to lab --apply
```

For noninteractive setup, `init` previews and `init --apply` creates the files.
Use the matching `onboard-target.sh`, `add-target.sh` and `remove-target.sh`
from this guide copy. They check for Prod entries before changing Lab or SSH
trust. Use the same canonical address throughout. A different DNS name or IP
can still point at the same machine. To retire a Prod machine, keep jobs
paused while moving it to Lab and [removing it](runbooks.md#retire-a-target). Review target
access separately.

The mover accepts the installer's standard groups and simple
`NAME ansible_host=ADDRESS` entries. Prod uses `prod_ubuntu` and
`prod_enterprise_linux` under `prod`. Values tied to the alias persist.
Group variables can change. Review both sets, especially credentials. If
Ansible cannot verify the destinations, including unreadable Vault data,
stop and review the configuration. Keep encryption and host checking enabled.

Check the list and run **Ping by inventory** before resuming schedules.
The [original preflight](inventory-checks.md) checks the saved Lab Ping only.
Run a fresh preview before applying changes. Returning a host to Lab makes
it eligible for scheduled Lab jobs again.

## Recover an interrupted move

Each file is replaced separately, source first. The helper locks out the
other inventory scripts, but running jobs and manual edits can still see an
intermediate state. Each completed move saves both previous files under
`inventories/.before-move-*`. Protect these copies like the inventory itself.

If `inventories/.move-pending` remains, keep jobs paused. The helpers stop
until you review both current files against the two originals there. Preserve
any unrelated edits. Reconcile the files as their owner, keeping the
inventory group and mode `0640`. Each alias and address should appear in
exactly one inventory. Move the pending folder aside into private storage,
run `init --apply` to recheck the configured files, then verify the list
and each populated selection before resuming.
