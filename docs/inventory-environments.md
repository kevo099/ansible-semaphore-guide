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

The installer and updater keep the original single inventory. To enable
the selector, run the optional setup once per project. The original **Ping**
still uses `lab.ini`. The separate **Ping by inventory** template lets you
choose which machines to check.

| Selection | Before moving a host | After moving one of two hosts to Prod |
| --- | --- | --- |
| Lab | Both hosts | The host that stayed in Lab |
| Prod | Empty, so Ping should stop | The host you moved |
| All | Both hosts | Both hosts, each once |

In a job’s **Limit** field, replace the default group with the desired
host names. The guide refuses universal selectors such as `all,app01` or
`*,app01`, which would otherwise include the whole environment. Use the
**All** inventory in **Ping by inventory** for a combined check.

Keep test machines in Lab. Move those that a Lab job must never reach to Prod.
They then need jobs of their own, which come on [a **Prod** tab](#run-jobs-on-prod).

## Set up once

Use a project created by the guide's installer. You can do this before
the first join or after machines have joined Lab. Pause project schedules,
let jobs finish and avoid other edits until you have checked the result.
On the controller, preview from a trusted copy of the updated guide that
the lab folder's owner can read.

```bash
sudo python3.12 -I controller/setup-inventories.py --plan
```

Preview is the default. Check the project name, ID and proposed changes.
The helper reads only the guide's own lines in `inventories/lab.ini`: the two
system groups, `[lab:children]`, `[lab:vars]`, and host lines of the form
`NAME ansible_host=ADDRESS`. At any other line it stops with
`Unsupported entry in inventories/lab.ini at line N` and changes nothing.
For a renamed project or duplicate project names, pass `--project-id` with
the numeric ID from the project URL. For a lab folder other than
`/opt/ansible-lab`, pass `--lab-dir` with its absolute path. Use the same
options on every run.

The helper uses Semaphore's loopback API with the installer's administrator
login. If prompted, enter your current Semaphore credentials at the terminal.
An API token in `SEMAPHORE_API_TOKEN` saves typing them on every run: use
`sudo --preserve-env=SEMAPHORE_API_TOKEN` in place of `sudo`.

If the plan matches your project, apply it once.

```bash
sudo python3.12 -I controller/setup-inventories.py --apply
```

The helper prepares the inventory files and installs the
[Ping playbook](../examples/semaphore/inventory-ping.yml) as the lab owner.
Before renaming the inventory, it saves the original entry and template
settings in a root-only file under `/root/ansible-lab-update/`.
It renames **Inventory file** to **Lab** in place, preserving its ID,
credentials and hosts. It registers **Prod** and **All** with the same
local repository and SSH key, leaving their sudo credentials empty. A new
Prod starts empty. Existing assignments stay in place. If you already
assigned a project sudo password to Prod, setup verifies its key type and
preserves the assignment. It refuses a sudo credential on All.

| Name | Path to inventory file | Membership |
| --- | --- | --- |
| Lab | `inventories/lab.ini` | Existing targets and every new join |
| Prod | `inventories/prod.ini` | Only the machines you move here |
| All | `inventories/all` | Lab and Prod together, read on each run |

All three use the **Target SSH key**. Leave **Sudo Credentials** empty on All,
which only Ping reads. Prod needs them for [its own jobs](#run-jobs-on-prod).

If you made an `inventories/prod.ini` yourself before, give it another name first,
also in Semaphore's inventory. Groups of your own in `lab.ini` come out first as
well, [as shown below](#from-groups-of-your-own-in-labini).

The helper also creates **Ping by inventory** with Lab as its default and
only the **Inventory** prompt enabled. It runs no jobs. The original
**Ping**, **Health report** and change templates stay scoped to Lab.

Repeat the preview. The setup is complete when it lists no Install, Keep,
Rename or Create line. After an interruption, preview again and apply the
remaining steps. Matching entries are reused.
If a name, file or setting conflicts, inspect it before retrying. Keep any
custom work and avoid creating a second copy of the inventory.

The All path is an [Ansible inventory directory](https://docs.ansible.com/projects/ansible/latest/inventory_guide/intro_inventory.html#organizing-inventory-in-a-directory).
Its links follow both INI files and their shared `host_vars` and `group_vars`
folders, including ones created later. Leave these links alone. Using the
whole `inventories/` directory could pick up unrelated files. Static copies
in Semaphore would miss later joins.

Prod has no jobs yet: do [Run jobs on Prod](#run-jobs-on-prod) next. The last lines
of `--apply` name what is left.

### From groups of your own in `lab.ini`

You may have marked machines yourself, with groups such as `[test]` and `[prod]`
at the end of `lab.ini` that repeat names from `[ubuntu]` or
`[enterprise_linux]`. Such groups keep working as a **Limit**, except in **Users**
and **Webserver**, which take one machine. They do not keep a Lab job away from
anything: every machine in them is in Lab too. And
`remove-target.sh` refuses a machine that one of them repeats, with `lists NAME on
2 lines`, until you take the name out of your group. To use Lab and Prod instead:

1. Write down which machines are in your `prod` group.
2. As the owner of the lab folder, keep a copy with
   `cp /opt/ansible-lab/inventories/lab.ini ~/lab.ini.before-groups`, then open
   `lab.ini`. If one of your groups is the only place that lists a machine, first move
   that line under `[ubuntu]` or `[enterprise_linux]`, and take the group's name out of `[lab:children]`. Then
   delete your own groups, each from its `[name]` line to its last machine, and
   leave the rest as it is.
3. Do the setup above, then [move](#move-one-machine) the machines you wrote
   down to Prod.
4. Once [the Prod jobs](#run-jobs-on-prod) are there, delete the templates that
   you made with those groups as Limit. They end with `Could not match supplied
   host pattern` from now on. A template's schedules and task history go with it:
   first make the schedules that you still need, those of `test` on the Lab
   templates and those of `prod` on the Prod templates, each preview shortly
   before its apply.

## Select an inventory in the UI

In **Ansible Automation → Inventory**, check the three file paths above.
Open **Task Templates → All → Ping by inventory → Run**. In **Inventory**,
choose a populated **Lab**, **Prod** or **All**. The **All** tab lists jobs.
The **All** inventory selects machines.

Check the selected source, counts and host recap in the output. An empty
selection fails before connecting. The check uses Ansible Ping without sudo.
Verify each populated selection before resuming schedules.

The selector offers the project's Ansible inventories. A failed lookup can
fall back to the saved default, so keep Lab as the default. Keep this prompt
off change jobs, so that a Lab job can only ever reach Lab. Prod has
[jobs of its own](#run-jobs-on-prod).

## Move one machine

Wait until no job runs, and do not move a machine between a scheduled preview
and its apply, which would then be refused. A move to Prod needs no paused
schedule. Before a move back to Lab, pause the Lab schedules: they reach the
machine from then on.

**If Prod has a sudo password of its own,** give it to the machine first. While
the machine is still in Lab, run
`bash controller/onboard-target.sh ADMIN@VM_ADDRESS` again and type the Prod
password. Then move it at once, because Lab jobs with sudo fail on it from now on.

As the inventory owner, without sudo, open the menu from the same guide folder.
For a custom lab folder, add `--lab-dir /path/to/folder` to each command. To
another administrator it prints the command that works for them.

```bash
python3.12 -I controller/move-target.py
```

Select a number and type the exact alias to confirm. Enter cancels.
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

Use the matching `onboard-target.sh`, `add-target.sh` and `remove-target.sh`
from this guide copy. Machines join through Lab only: the first two refuse one
that is in Prod before they change Lab or SSH trust, and print what to do when it
is gone and when it is the same machine. `remove-target.sh`
[retires a machine](runbooks.md#retire-a-target) from Lab or from Prod. Use the
same canonical address throughout. `add-target.sh` refuses a machine whose SSH
host key the inventory already has under another name or address. Review target
access separately.

The mover accepts the installer's standard groups and simple
`NAME ansible_host=ADDRESS` entries. Prod uses `prod_ubuntu` and
`prod_enterprise_linux` under `prod`. Values tied to the alias persist.
Group variables can change. Review both sets, especially credentials. Files
that Vault encrypts as a whole are named and not checked: make sure that they
set no address, port or SSH option. If Ansible cannot verify the destinations
otherwise, stop and review the configuration. Keep encryption and host checking enabled.

Check the list and run **Ping by inventory**. After a move to Prod, run
**Prod · Baseline preview** with `prod` under **Limit** changed to the machine's
name: it changes nothing and proves the sudo password.
The [original preflight](inventory-checks.md) checks the saved Lab Ping only.
Run a fresh preview before applying changes.

A schedule starts one template, so a machine that moved to Prod has left the
schedules of the Lab jobs. Make schedules for the Prod jobs you want regularly, at
least **Prod · Health report**: it names pending updates and the last day of the
password.

## Run jobs on Prod

Prod uses the same reviewed playbooks as Lab, through templates of its own.
Do this once, after the setup above.

1. Give Prod its sudo password. Open **Inventory → Prod** and choose **Target
   sudo password** as **Sudo Credentials** if the Prod machines have the same
   password as Lab. For another password, first create a key under **Key
   Store → New Key** with the type **Login with password** and leave its
   **Username empty**. Each machine gets that password
   [before it moves](#move-one-machine). To change it later, use
   [**Prod · Set the sudo password**](08-operations.md#set-or-renew-the-sudo-password).
   Machines whose
   [own passwords are in Vault](stage-4-add-target-first-job.md#do-give-semaphore-the-sudo-password)
   need none here.
2. Run the updater, also on a new controller, from this copy of the guide. The
   plan lists the tab **Prod**, 13 templates and the variable group **DISA SCAP
   file · Prod**.

   ```bash
   sudo bash controller/update-controller.sh
   ```

   When the plan lists them, apply it. If it lists none of them, the Prod entry
   does not read `inventories/prod.ini` from **Local playbooks**.

   ```bash
   sudo bash controller/update-controller.sh --apply
   ```

3. [Move a machine](#move-one-machine) to Prod: without one these jobs stop. Then
   open **Task Templates → Prod**. Run **Prod · Ping**, then **Prod · Health
   report**, and check that the recaps name your Prod machines only. Then run
   **Prod · Baseline preview**: it changes nothing and proves the sudo password.

Without Sudo Credentials only Ping and Health report work. Every other Prod job
ends with `Missing sudo password`, and the updater says that they are missing.

| | Lab jobs | Prod jobs |
| --- | --- | --- |
| Inventory file | `inventories/lab.ini` | `inventories/prod.ini` |
| Machines | Every machine in Lab, or those you enter | Every machine in Prod, or those you enter |
| A name from the other side in **Limit** | The job stops before it connects | The job stops before it connects |
| Preview for Baseline and Patch | Made in Lab | Made in Prod. A Lab preview does not count |
| STIG | One tab for each system | One template each for audit, apply, apply with reboot and DISA audit |

**Users** and **Webserver** exist for Lab only. This split prevents a mistake.
It is not a permission: whoever may run the project's jobs may run both kinds.

Try a change in Lab first and check the applications there. Then run the Prod
preview, read it and run the Prod apply. Limit starts as `prod`. While a
machine is off, use `prod,!NAME` for [both](08-operations.md#when-one-machine-is-off),
and in **Prod · Health report**. Ubuntu machines in Prod install security updates by
themselves, also before Lab had them; [chapter 8](08-operations.md#ubuntu-also-updates-itself)
has the switch.

The Prod STIG templates cover every system. Each machine is scanned with its own
vendor's content, and its reports go to the folder of its system. **Prod ·
STIG audit, DISA SCAP file** reads the benchmark in that system's folder, such as
`content/rhel/9/`. DISA publishes none for AlmaLinux and Rocky Linux. Such a
machine fails in that job with an explanation, and the others are still scanned.

An [exceptions file](09-security-benchmarks.md#leave-out-rules-you-have-an-accepted-exception-for)
belongs to a system, so `content/rhel/9/tailoring.xml` counts for RHEL 9 in Lab
and in Prod. If Prod needs other exceptions, put a second file named
`tailoring-prod.xml` into the folder of every system you have in Prod. Name it in
a variable group of your own, and add that group to **Prod · STIG audit** and the
two apply templates, beside the group they have. Leave out the DISA template,
because the file is made for the vendor's profile.

```json
{"stig_tailoring_file": "content/{{ stig_systems[stig_os_key].folder }}/tailoring-prod.xml"}
```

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
recheck the files with `python3.12 -I controller/move-target.py init --apply`,
then verify the list and each populated selection before resuming.
