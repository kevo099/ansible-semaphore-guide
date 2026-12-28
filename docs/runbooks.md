# Runbooks: common tasks

[Back to the guide](../README.md) · [The whole path as one flowchart](ONBOARDING.md)

Short recipes for the tasks that come up once the lab runs. Each one says when
to use it, what to do, how to check it, and how to undo it or what comes next,
and links to the page that explains it. They assume an installed controller
from [Stage 1](stage-1-controller.md), the guide's folder
`~/ansible-semaphore-guide`
([rename yours](controller-update.md#do-get-the-newer-copy-of-the-guide) if it has
another name), the lab folder `/opt/ansible-lab` and one shared
sudo password for the lab targets. Commands on the controller run as your
administrator account in the guide's folder; add `--lab-dir DIR` where you
installed with it.

**A machine in Prod** needs a round trip for every recipe that onboards or adds it:
those scripts change Lab only, and refuse it before they change anything on the
controller. ([Retiring it](#retire-a-target) works from Prod as well.) Pause the Lab
schedules and, as the account that owns the lab folder, move the machine to Lab:

```bash
cd ~/ansible-semaphore-guide
python3.12 -I controller/move-target.py move NAME --to lab --apply
```

Follow the recipe, then move it back:

```bash
python3.12 -I controller/move-target.py move NAME --to prod --apply
```

For a recipe that runs a job, run the job of the same name on the **Prod** tab for
the machines in Prod, such as **Prod · Health report**.
[Lab, Prod and All](inventory-environments.md) explains the two inventories.

Before a rollout, [check controller readiness and the exact saved Ping
selection](inventory-checks.md#check-readiness-before-the-first-ping) in
one read-only command.

## Take a new Azure VM to Prod

**When:** you made a VM in the Azure portal, and people will use it later. Before the
first one, [set up Lab, Prod and All, and the jobs on Prod](inventory-environments.md#set-up-once)
once.

**Do:**

1. **Portal.** Create the VM and leave **Custom data** empty. Note its private address, and
   read its host key with **Operations → Run command → RunShellScript**:
   `ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub`.
2. **Controller,** logged in with `ssh -A`. If you log in with Entra ID only,
   [bring a certificate](platform-azure.md#when-the-vm-already-exists).

   ```bash
   cd ~/ansible-semaphore-guide
   bash controller/onboard-target.sh ADMIN@VM_ADDRESS
   ```

   Compare the host key, and type the shared password that Semaphore already has. The line
   `NAME: selected` shows the machine's name.
3. **Semaphore,** each with `lab` under **Limit** changed to NAME: **Baseline preview**, which
   proves the password, **Baseline apply**, **Patch preview**, and **Patch, allow required
   reboot**. A fresh image can have dozens of updates waiting. On a server that is in use
   already, leave out **Baseline apply** and patch it in its maintenance window. RHEL and
   Oracle Linux on a size with an AMD processor have a service that fails from the first
   start, and Oracle Linux can have a second one.
   [Switch them off](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets),
   or the Health report names them every day.
4. Install the application, and [harden the machine](#harden-machines-with-the-vendors-stig)
   if it has to be. In Azure's RHEL image `/opt` is part of `/`, which has only 2 GB:
   `sudo lvextend -r -L +10G /dev/rootvg/rootlv` gives it 10 more.
5. **Controller:** `python3.12 -I controller/move-target.py`, and choose the machine.
6. **Semaphore,** tab **Prod**: **Prod · Baseline preview** with `prod` under **Limit** changed
   to NAME, then **Prod · Health report**.

**Check:** both recaps name the machine with `failed=0`, and the report says `NAME: OK`.

**Undo or next:** Lab's schedules no longer reach it, and Prod has none until you
[make them](16-semaphore-operations.md#do-create-and-stop-a-recurring-schedule), at least
one for **Prod · Health report**. When the VM is deleted one day,
[retire it](#retire-a-target) as well: Azure gives its address to the next new VM.

## Onboard one existing machine

**When:** a supported Linux machine runs, and the controller can log in to it
over SSH as its administrator.

**Do:** on the controller,

```bash
cd ~/ansible-semaphore-guide
bash controller/onboard-target.sh ADMIN@VM_ADDRESS
sudo python3.12 controller/lab-sudo.py
```

Type the shared sudo password when the first command asks, and compare the
host key with the machine's console before you answer SSH's question. The
second command is needed once for the lab: skip it when Semaphore already holds
that password. Then, in Semaphore, run **Checks → Ping**, **Baseline → Baseline
preview** and **Checks → Health report**. [Find the tabs on an older controller](task-tabs.md).
On a lab that has machines already, run Baseline for the new one alone: click `lab` under
**Limit** and change it to the new name. A server that is in use belongs in
[Prod](inventory-environments.md#move-one-machine), before a scheduled Lab job reaches it.
[Stage 2](stage-2-existing-machines.md#do-onboard-it-in-one-command-from-the-controller)
explains every prompt. The command makes the controller's service key the
account's only login; to log in as `svc_ansible` with your own key too, for
the command-line lessons, add `--extra-key ~/.ssh/ansible_lab.pub`, on every
run for that machine.

**Check:** the command ends with `Prepared and in the inventory: ADMIN@VM_ADDRESS`;
Ping and Baseline preview show `failed=0` for the new host; the Health report
ends with `NAME: OK`.

**Undo or next:** [retire the target](#retire-a-target). Without SSH from the
controller, use [the console way](stage-2-existing-machines.md#do-run-the-onboarding-script-from-the-console)
and [add it with `add-target.sh`](stage-4-add-target-first-job.md#do-add-the-target-with-add-targetsh).

## Onboard several machines at once

**When:** several running machines share the lab's sudo password, and the
controller can log in to each one as its administrator.

**Do:** name them all in one run; the password is asked once:

```bash
cd ~/ansible-semaphore-guide
bash controller/onboard-target.sh ADMIN@VM_ADDRESS_1 ADMIN@VM_ADDRESS_2 ADMIN@VM_ADDRESS_3
```

Each machine asks its own host-key question. A machine whose hostname the
inventory reserves, or already has for another machine, needs a run of its own
with `--name NAME`.

**Check:** the last lines list `Prepared and in the inventory:` and, for each
machine that failed, `Not finished: ADMIN@VM_ADDRESS: REASON`; the run then
exits with status 1. Run **Ping** once: it covers every host in `lab`.

**Undo or next:** fix what the reason names, and run the command again for those
machines, as
[Stage 2](stage-2-existing-machines.md#do-onboard-it-in-one-command-from-the-controller)
shows. A run again for a finished machine is safe.

## Pre-deploy a batch of VMs on Proxmox from a template

**When:** you will create several new VMs on Proxmox and want each one ready
at its first boot.

**Do:**

1. On the controller, make the filled cloud-init file, with the password's
   hash so that the VMs need no step after boot, as
   [Stage 3](stage-3-new-vms-cloud-init.md#optional-let-the-file-set-the-sudo-password)
   explains the trade-off:

   ```bash
   cd ~/ansible-semaphore-guide
   (umask 077 && bash onboard/new-vm/fill-cloud-init.sh --with-password ~/svc_ansible.pub > ~/onboard-new-vm.yaml)
   ```

   Leave out `--with-password` for a file without a secret; then set each
   VM's password after its boot.
2. Copy it to the node's snippets and make it private there, as
   [Stage 3, step 2](stage-3-new-vms-cloud-init.md#do-on-proxmox-attach-the-file-to-a-new-vm)
   shows; on the node, `chmod 600 /var/lib/vz/snippets/onboard-new-vm.yaml`.
3. On the node, build one VM as Stage 3, steps 3 to 5, show, with the file as
   vendor data, **do not start it**, and turn it into a template:

   ```bash
   qm template TEMPLATE_VMID
   ```

4. For each new VM, clone the template, give the clone its own name (and its
   own address with `qm set NEW_VMID --ipconfig0 ...` if you use fixed ones),
   start it and watch its console; Ctrl-O leaves the console:

   ```bash
   qm clone TEMPLATE_VMID NEW_VMID --name NAME
   qm start NEW_VMID
   qm terminal NEW_VMID
   ```

5. On the controller, add each VM from the `onboard:` lines its console
   printed, one VM per run, pasting at the prompt and pressing Ctrl-D:

   ```bash
   sudo bash controller/add-target.sh --from-info
   ```

6. Give Semaphore the shared password once, if it does not hold it yet:
   `sudo python3.12 controller/lab-sudo.py`.

**Check:** each console shows
`onboard: svc_ansible is ready, with its sudo password set` (without the hash:
`... ready; set its sudo password next`); each `add-target.sh` run says
`Added NAME ...`; **Ping**, **Baseline preview** and **Health report** pass
for every new host.

**Undo or next:** [retire](#retire-a-target) a clone you no longer want, then
delete it in Proxmox. Without the hash, set each VM's password as
[Stage 3](stage-3-new-vms-cloud-init.md#do-set-the-sudo-password) shows, or,
when the VM's administrator accepts a key of the controller's, run
`bash controller/onboard-target.sh ADMIN@VM_ADDRESS` for it, which sets the
password and adds it in one step.

## Give or change the lab's sudo password

**When:** Semaphore does not hold the targets' sudo password yet, or you want
a new shared password for every target.

**Do:** to give Semaphore the password the targets already have:

```bash
cd ~/ansible-semaphore-guide
sudo python3.12 controller/lab-sudo.py
```

To change it, first pause every [schedule](16-semaphore-operations.md) and start no
other job until step 3 is done: the targets and Semaphore disagree in between, and on
a STIG-hardened target three wrong sudo passwords lock the account.

1. In Semaphore, run **Baseline → Set the sudo password** and type the new password
   twice, 15 characters or more and at most 128. The job looks at every machine
   first and changes nothing when one is off or has another password. If it stops
   later, its last lines name the machines that have the new password, and the
   **Limit** for the others. Run it again with that before you go on.
2. When the Prod inventory has the same key as its **Sudo Credentials**, run
   **Prod · Set the sudo password** with the same password.
3. Store it in Semaphore, on the controller:

   ```bash
   cd ~/ansible-semaphore-guide
   sudo python3.12 controller/lab-sudo.py --replace
   ```

   Where Prod has a key of its own, change that one under **Key Store**.

Save the new password in your password manager, and resume the schedules.

**A machine that the job cannot reach** gets the new password from the one command,
`bash controller/onboard-target.sh ADMIN@VM_ADDRESS`, once it answers its administrator
again. Give the `--extra-key FILE` you gave it before: the command sets the account's
keys anew each time. At its console it is `sudo passwd svc_ansible`.

**Check:** `lab-sudo.py` says `Stored the new password in the key 'Target sudo password'
(ID N), with an empty Username`; **Baseline preview** passes for every host.

**Undo or next:** the same steps with the old password.
[Chapter 8](08-operations.md#set-or-renew-the-sudo-password) explains the job, and
[Stage 4](stage-4-add-target-first-job.md#do-give-semaphore-the-sudo-password) the key.

## Check every machine's health

**When:** at the start of a session, before patching, after a reboot, or
whenever a target seems slow or full.

**Do:** in Semaphore, on the **Checks** tab, run **Health report**. It
runs on every host in `lab`, or on those you enter under **Limit**, uses no sudo,
changes nothing (its recap always shows `changed=0`), and needs no sudo password in
Semaphore. The machines in Prod have **Prod · Health report**. The controller itself is
in the report only once you have
[added it as a target](08-operations.md#patch-the-controller-as-a-target). Do that early:
its disk holds Semaphore's database and every STIG report, and nothing else watches it.

**Check:** it gives two outputs per host. The first is a list of lines:

- the inventory name, system and version, kernel, and uptime;
- the use and free space of the fullest local file system, and memory use and
  available memory, in MiB. A data disk below a folder that `svc_ansible` may not
  enter is not seen;
- `Failed systemd units:` the count and up to five names, or `unknown` when
  `systemctl` could not list them;
- `Reboot pending: no`, `yes` or `unknown`. Ubuntu reports the
  `/var/run/reboot-required` marker. Enterprise Linux compares only the kernel, the
  running one with the newest installed one, on Oracle Linux of the same kind, and
  names both when they differ. When other core packages changed, only the last line
  of **Patch** asks for a restart;
- `Time:` `synchronized`, `not synchronized` with the state of the time
  service, or `unknown`;
- `Pending package updates:` `none` or a number, then the age of the package
  data it was counted from, such as `none (package data 0 d 5 h old)`. The
  report downloads nothing. Once that data is two days old, or when there is
  none, it says `unknown` instead of `none`, and `at least 3` instead of `3`; **Patch preview**
  refreshes it. Data that cannot be read gives `not checked` and the reason;
- `Password of svc_ansible:` `never expires`, or the day and the days left. A
  STIG gives [the password](#every-job-on-a-hardened-machine-fails-the-password-has-expired)
  such a day.

The second is one line, `NAME: OK`, or `NAME: needs attention:` followed by
every reason: that file system or memory at 90 % or more, failed units,
a pending or unknown reboot, a clock that is not synchronized, pending
updates, package data of two days or older, or a password that ends within 14
days. [Settings](settings.md#the-values-you-can-change) move these limits.

**When the job ends red,** it could not read a machine, or one needs attention and
[you asked for a message](#get-a-message-when-a-machine-needs-attention). The others still
report. For the first, search the log for `UNREACHABLE!`: SSH's own words stand in that
line, and [the table in chapter 11](11-troubleshooting.md#common-symptoms) has the next step
for each.

**Undo or next:** nothing to undo. Act on what it names:
[patching](08-operations.md#patching-one-target-at-a-time) for updates and a
pending reboot, or [reboot one target](#reboot-one-target-safely). For a failed unit run
`systemctl status UNIT` on the machine. Some fail on machines that are fine: `mcelog` and
`NetworkManager-wait-online` in
[Azure's images](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets), and
`sssd` and `rngd` [after a STIG](09-security-benchmarks.md#interpret-results-and-preserve-evidence).

## Patch every week: Lab, then Prod

**When:** once a week, in the maintenance window of the machines.

**Do:** in Semaphore,

1. Take the recovery points, [on Azure](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets)
   as snapshots or with Azure Backup.
2. Tab **Patching**: **Patch preview**. Read the packages of each machine.
3. **Patch, allow required reboot**, with the same **Limit**. It takes one machine after the
   other and restarts one only when its system asks for it. **Patch, no reboot** leaves the
   restarts to you: later the preview and **Patch, allow required reboot** again restart only
   the machines that still wait.
4. Tab **Checks**: **Health report**. Then use your applications in Lab for some days.
5. The same on the tab **Prod**, with recovery points of that day first: **Prod · Patch
   preview**, **Prod · Patch, allow required reboot**, **Prod · Health report**.

Prod gets what the repositories hold on that day, not what Lab got. Compare the two
previews: a package that Lab did not have is untested.

**Check:** the last recap has `failed=0`, and the report says `NAME: OK` for every machine.

**Undo or next:** the way back is the recovery point. For schedules and for a machine that
is off, see [chapter 8](08-operations.md#when-one-machine-is-off).

## Get a message when a machine needs attention

**When:** you want to hear of a full disk, a failed service or a password that ends
soon without opening Semaphore. Semaphore sends an e-mail only for a job that
failed, and the Health report ends green unless you ask for more.

**Do:**

1. Run **Health report** and clear what it names, or the message comes every day. On
   Azure's RHEL and Oracle Linux `mcelog.service` can fail at every start, and
   [another service](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets)
   on Oracle Linux. When `mcelog` is in the list, run this on that machine:

   ```bash
   sudo systemctl disable --now mcelog; sudo systemctl reset-failed mcelog
   ```

2. Open **Variable Groups → New Group**, name it `Health report with a message`,
   switch **Extra variables** to **JSON**, and enter:

   ```json
   {
     "report_update_limit": 0,
     "report_attention_fails": true
   }
   ```

   The first line leaves out the updates that your weekly Patch installs anyway; drop
   it if you do not patch every week. The age of the package data still counts. Where
   only the weekly Patch refreshes that data, put `"report_package_days": 8,` above it.
3. Choose this group under **Variable Groups** in place of **Defaults**, in the
   template **Health report** and in **Prod · Health report**.
4. Give Semaphore a receiver, as
   [chapter 16](16-semaphore-operations.md#do-deliver-a-practice-notification) shows:
   the mail server in `/etc/semaphore/config.json`, then **Allow alerts for this
   project** in the project's settings and **Send alerts** on your own account. The link
   in the message is only a path. Where you open Semaphore through the
   [tunnel](appendices/browser-access.md#private-tunnel), `"web_host": "http://127.0.0.1:3000"`
   in the same file makes it a link to the job.
5. Open **Schedule → New Schedule → Cron**, choose **Health report**, and enter
   `0 6 * * *`. The time is UTC; `CRON_TZ=Europe/Berlin 0 6 * * *` takes another zone.
   Make a second one for **Prod · Health report**. A machine that is off on purpose you
   leave out under **Limit**, with `lab,!NAME` or `prod,!NAME`.

**Check:** put `"report_disk_limit": 1,` at the top of the group and run **Health
report**. The job ends in error and the message arrives. It has only the job's name and
a link; the reasons are at the end of the log, above the recap. Take that line out of
the group again.

**Undo or next:** choose **Defaults** in both templates again, and delete the schedules.
No message is no proof that all is well: Semaphore sends nothing while it is down
itself.

## Reboot one target safely

**When:** a target must restart, for example after the Health report says
`reboot pending`, and nobody depends on it for the next minutes.

**Do:** in Semaphore, on the **Reboot** tab, run **Reboot one target**.
In the Run dialog, type exactly one inventory host in **Limit**, such as
`lab-alma`, and choose `REBOOT NOW - restart this one target`. Turn on **Dry
Run** first for a preview: it reads the target, reports its boot ID, uptime
and failed units, and reboots nothing. It needs **Target sudo password**. From the
terminal, set up as [chapter 5](05-cli-lessons.md#establish-the-command-line-environment)
shows and with a key of your own authorized for `svc_ansible`, the same is
`ansible-playbook playbooks/operations/reboot.yml --limit lab-alma --private-key ~/.ssh/ansible_lab -K -e '{"reboot_confirm": true}'`.

**Check:** the log ends with the target's boot ID before and now, which must
say `changed`, its uptime, its system state, and its failed units now and
before the reboot. It waits up to 15 minutes for the target to answer again.
A Limit with several hosts, or no choice in the dialog, is refused with
`Nothing was changed.` So is the controller itself, should it be in the
inventory: its reboot would stop Semaphore in the middle of the task, so
restart it from its own terminal when no task runs.

**Undo or next:** a reboot cannot be undone. If the target does not answer
again, open its console. Run **Health report** afterwards;
[chapter 8](08-operations.md#reboot-explicitly) has the checks of the
applications themselves.

## Retire a target

**When:** a target is gone for good, or its address goes to another VM.

**Do:** on the controller,

```bash
cd ~/ansible-semaphore-guide
sudo bash controller/remove-target.sh --name NAME
ssh-keygen -R VM_ADDRESS
```

The first command takes a machine out of Lab or Prod, wherever it is. The second forgets
its key in your own account, so that another machine can have the address.

**Check:** it says `Removed NAME ansible_host=ADDRESS from ...`, names the
backup of the inventory and the host-key lines it removed, and says
`Only the controller changed: ...`. **Ping** no longer lists the host.

**Undo or next:** the inventory as it was is beside it, in
`lab.ini.before-remove-NAME.YYYYmmddTHHMMSS.bak` or `prod.ini.before-remove-...`;
each removal leaves one such file, which you can delete later. To bring the
target back, onboard it again. The machine keeps `svc_ansible`, its keys, its
sudo rule and its SSH drop-in; to remove them by hand, see
[Stage 4](stage-4-add-target-first-job.md#do-rebuild-or-retire-a-target).

## A target was rebuilt or shows a changed host key

**When:** **Ping** fails with `Host key verification failed`, `add-target.sh`
says that known-hosts holds a different key, or SSH says
`REMOTE HOST IDENTIFICATION HAS CHANGED`, after a rebuild, a restore or a
change to a VM's cloud-init settings.

**Do:** first confirm at the machine's console why the key changed, with
`sudo ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub`. A change you cannot
explain means another machine may answer at that address: stop there. When
you know why, on the controller:

```bash
cd ~/ansible-semaphore-guide
ssh-keygen -R VM_ADDRESS
sudo bash controller/remove-target.sh --name NAME
bash controller/onboard-target.sh ADMIN@VM_ADDRESS --name NAME
```

Give the name it had. Without `--name` it gets its host name, and Limits, schedules and
variables with the old name no longer find it. One that was in Prod is in Lab now:
[move it back](inventory-environments.md#move-one-machine).

**Check:** the last command ends with `Prepared and in the inventory:`, and
**Ping** passes for the host.

**Undo or next:** [Stage 4](stage-4-add-target-first-job.md#do-rebuild-or-retire-a-target)
shows the same with `add-target.sh`, for a VM that cloud-init prepared again.

## The controller was rebuilt

**When:** the controller was reinstalled, so it has a new service key, and the
targets refuse it with `Permission denied (publickey)`.

**Do:** either restore the old controller's files from your capture, as
[chapter 10](10-recovery.md#restore-first-into-an-isolated-replacement)
shows, which keeps the old key and needs nothing on the targets; or give every
target the new key and add it again:

```bash
cd ~/ansible-semaphore-guide
bash controller/onboard-target.sh ADMIN@VM_ADDRESS_1 ADMIN@VM_ADDRESS_2
sudo python3.12 controller/lab-sudo.py
```

Type the lab's sudo password when the first command asks, or pass
`--keep-password` to keep each account's own.

The new controller has every machine in Lab. When some were in Prod,
[set up Prod](inventory-environments.md#set-up-once) again and move them there
before you run a job that changes machines or resume a schedule.

**Check:** **Ping**, **Baseline preview** and **Health report** pass for
every host.

**Undo or next:** [Stage 4](stage-4-add-target-first-job.md#do-rebuild-or-retire-a-target)
explains why every target needs the new key.

## An administrator leaves

**When:** somebody who could use `sudo` on the controller leaves. That person could read
the service key, which logs in to every machine, and use the sudo password that Semaphore
holds.

**Do:**

1. In Semaphore, open the account menu at the bottom left, then **Users**, and delete the
   person's account. If the person knew the password of `admin`, set a new one, and delete
   the entries under **API Tokens** of that account.
2. Close the person's own ways in, on the controller first, because whoever has `sudo`
   there can read the new key as well. In Azure take away the role **Virtual Machine
   Administrator Login** and the right to use Run Command. Lock a local account with
   `sudo usermod --lock --expiredate 1 NAME`, and delete the person's key from
   `~/.ssh/authorized_keys` of an account that several people share. Do the same on the
   machines, and change the password of a local administrator that the person knew.
3. `stat -c %U /opt/ansible-lab` says who owns the lab folder. If it is this person, or
   `UNKNOWN` because the account is gone, give it to somebody who stays:
   `sudo chown -Rh NEW_ADMIN /opt/ansible-lab`.
4. Pause the schedules, and make a new service key. The old one stays as the way back, and
   the last line renews the copy that cloud-init, Run Command and the ways by hand use:

   ```bash
   sudo mv /etc/semaphore/svc_ansible /etc/semaphore/svc_ansible.old
   sudo mv /etc/semaphore/svc_ansible.pub /etc/semaphore/svc_ansible.pub.old
   sudo ssh-keygen -q -t rsa -b 4096 -N '' -C ansible-automation -f /etc/semaphore/svc_ansible
   sudo chmod 0644 /etc/semaphore/svc_ansible.pub
   sudo cat /etc/semaphore/svc_ansible.pub > ~/svc_ansible.pub
   ```

   Renew a copy on your workstation too, and make every file again that you filled in with
   the key, such as `~/onboard-new-vm.yaml` or an `onboard-linux.sh`: a VM made with the old
   one lets the old key in.
5. Give every machine the new key and a new sudo password, those in Prod with the round
   trip at the top of this page. One run takes several machines:

   ```bash
   cd ~/ansible-semaphore-guide
   bash controller/onboard-target.sh ADMIN@VM_ADDRESS_1 ADMIN@VM_ADDRESS_2
   ```

   Where no administrator has `sudo` on a hardened Azure VM, it takes both through
   [Run Command](platform-azure.md#set-the-sudo-password-without-ssh) with the new
   `~/svc_ansible.pub`, and stays in Prod meanwhile.
6. Store both in Semaphore. **Key Store**, the pencil at **Target SSH key**, tick
   **Override**, enter `svc_ansible` as **Username**, and paste what
   `sudo cat /etc/semaphore/svc_ansible` prints under **Private Key**. For the password:
   `sudo python3.12 controller/lab-sudo.py --replace`. Where Prod has a key of its own for
   the password, change that one in **Key Store** too.

**Check:** **Ping** and **Baseline preview** pass, on the **Prod** tab as well. Then delete the
two `.old` files and resume the schedules. Until step 6 every job fails with
`Permission denied (publickey)`.

**Undo or next:** while the `.old` files are there, move them back and repeat steps 5 and 6.

## Update the controller to a new release

**When:** a newer release of the guide is out, and the controller was made by
one of its installers.

**Do:** on the controller, as [update a controller](controller-update.md)
explains:

```bash
cd ~/ansible-semaphore-guide
git status --short
git fetch --tags origin
git checkout RELEASE_TAG
sudo bash controller/update-controller.sh
```

Read the plan. When it is what you expect, apply it:

```bash
sudo bash controller/update-controller.sh --apply
```

When its last lines name the Ansible runtime, Semaphore or its settings, as they do for `v1.18.0` on every controller installed before `v1.17.0`,
update those while no task runs:

```bash
sudo bash controller/update-runtime.sh
sudo bash controller/update-runtime.sh --apply
```

To bring machines you added with an earlier release to today's account
standard, under the names they already have:

```bash
bash controller/onboard-target.sh ADMIN@VM_ADDRESS ADMIN@OTHER_ADDRESS --keep-password
```

**Check:** the update ends with `Updated to RELEASE_TAG. The readiness check
passed.`, the runtime update with `Updated. The readiness check passed.`, the
onboarding with `Already present as NAME` for each machine, and **Ping** still
succeeds.

**Undo or next:** `git revert HEAD` in the lab folder undoes the files, not
the Semaphore changes, as
[the update page](controller-update.md#do-apply-the-update) explains.

## The Semaphore admin password is lost

Set a new one on the controller, as
[chapter 11](11-troubleshooting.md#the-admin-password-is-lost) shows.

## Get a target's values again

**When:** you need a prepared machine's `name=`, `address=`, `group=` and
`fingerprint=` lines again, for example to add it with `add-target.sh`.

**Do:** copy [`onboard/inventory-info.sh`](../onboard/inventory-info.sh) to the
machine and run it there with root rights, then delete it:

```bash
cd ~/ansible-semaphore-guide
scp onboard/inventory-info.sh ADMIN@VM_ADDRESS:
ssh -t ADMIN@VM_ADDRESS 'sudo sh inventory-info.sh; rm inventory-info.sh'
```

**Check:** it prints the four lines after a short summary, or stops with
`INFO FAILED:` and names the constant at its top to fill in.

**Undo or next:** it changes nothing. Without SSH, run it at the console as
[Stage 2](stage-2-existing-machines.md#do-read-a-prepared-vms-values-again)
shows.

## Harden machines with the vendor's STIG

**When:** machines have to follow the DISA STIG. Begin with one machine of each system in
Lab and use its applications for some days. Then do the others, and Prod last.

**Do:** in Semaphore, on the tab of the system, in Prod on the **Prod** tab:

1. [Patch the machine](08-operations.md#patching-one-target-at-a-time) and restart it. The
   newest STIG content comes with the updates.
2. Run **STIG audit**. Its last lines say what to prepare on each machine, with the
   commands. Do that on the machine, then run the audit again with its name in **Limit**,
   until it says `Nothing has to be done before STIG apply`.
3. Take the recovery point now, so that it holds step 2:
   [on Azure](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets) as
   snapshots or with Azure Backup, on Proxmox as a snapshot of the VM.
4. Run **STIG apply, allow required reboot** with the machine's name in **Limit**. It took
   4 to 13 minutes in the tests, and the log stands still for some of them. Do not stop it.
5. In a new session log in and use `sudo`; where people sign in with Entra ID, after
   `su - LOCAL_ADMIN`. Open each application from another machine, and run **Health
   report**. Only then begin with the next machine.
6. Run the apply once more when its last message says so.

**Check:** the audit's last lines, one for each machine, show what is left and what changed
since the scan before. Decide once for all machines of a system about
[the rules that stay open](09-security-benchmarks.md#what-each-open-rule-needs-next).

**Undo or next:** the way back is the recovery point. On Enterprise Linux note
[the day the password of `svc_ansible` ends](#every-job-on-a-hardened-machine-fails-the-password-has-expired).
[Chapter 9](09-security-benchmarks.md#the-seeded-stig-templates) explains every step.

## `svc_ansible` is locked out after hardening

**When:** after a vendor STIG, sudo for `svc_ansible` fails even with the right
password, or tasks say `Incorrect sudo password` until the account locks:
`pam_faillock` locks it after three wrong passwords within 15 minutes, and
the STIG sets no automatic unlock. When jobs say `Password change required but
no TTY available` instead, the account is not locked:
[its password has expired](#every-job-on-a-hardened-machine-fails-the-password-has-expired).

**Do:** on the target, at its console or over SSH as its administrator, see
the failures and reset the lock:

```bash
sudo faillock --user svc_ansible
sudo faillock --user svc_ansible --reset
```

Then make the target and Semaphore agree, before the next task. When you are
not sure which password the target has, set the shared one again there, as an
administrator who can still use `sudo` or at a root console:

```bash
sudo passwd svc_ansible
```

When Semaphore holds the wrong one, store the right one, on the controller:

```bash
cd ~/ansible-semaphore-guide
sudo python3.12 controller/lab-sudo.py --replace
```

`controller/onboard-target.sh` sets the password too, but only while the
target's administrator can still log in over SSH and use `sudo`; a vendor STIG
can take both away, as [chapter 9](09-security-benchmarks.md) describes, and
then the console is the way in.

**Check:** `sudo faillock --user svc_ansible` on the target lists no recent
failures, and **Baseline preview** passes for the host.

**Undo or next:** [troubleshooting](11-troubleshooting.md#errors-after-security-hardening)
covers the other errors a hardened target can show. On Azure, run the reset
through Run Command, as [the Azure page](platform-azure.md) shows.

## Every job on a hardened machine fails: the password has expired

**When:** every job for a machine with a vendor STIG fails, Ping included, with
`Your password has expired` and `Password change required but no TTY available`.
The STIG limits how many days a password lasts, counted from the day it was set.
The vendor's content has the number. With the package `scap-security-guide` it is
60 in version 0.1.82, which AlmaLinux and Oracle Linux had in December 2026, and
180 in version 0.1.83, which RHEL and Rocky Linux had; `rpm -q scap-security-guide` on the
machine shows yours. On Ubuntu it is 60 and holds only for accounts made after
the hardening. Once the days are over, SSH
refuses the account's key as well. Ping can still pass for a minute after another
job, over the connection that job left open.

**Before that day,** run **Baseline → Set the sudo password** in Semaphore, for the
machines in Prod **Prod · Set the sudo password**, and type the **same** shared password
twice. The days start again on every machine, the log says until when, and Semaphore
needs no change. The Health report names the day 14 days ahead. Do it before a STIG
apply as well: **STIG apply** starts no fix when the password is within a week of the
limit or older.

**After that day** no job can log in any more. Run the one command again for every such
machine, and type the same shared password. A machine that has a key of yours needs its
`--extra-key FILE` again:

```bash
cd ~/ansible-semaphore-guide
bash controller/onboard-target.sh ADMIN@VM_ADDRESS_1 ADMIN@VM_ADDRESS_2
```

`--keep-password` keeps the old date, and so does the bootstrap playbook when it
set the same password before. The command needs an administrator who can use `sudo` on
the machine, such as the one you prepared for the apply. The other ways, which also leave
a machine in Prod where it is:

- **On Azure,** `onboard-linux.sh` through Run Command with a hash of the
  password, as [the Azure page](platform-azure.md#set-the-sudo-password-without-ssh)
  shows.
- **Before that day,** from the controller as `svc_ansible` itself, whose own
  `sudo` still works:

  ```bash
  sudo ssh -t -i /etc/semaphore/svc_ansible -o UserKnownHostsFile=/etc/semaphore/known_hosts \
    svc_ansible@VM_ADDRESS sudo passwd svc_ansible
  ```

- **At the console,** as root or as an administrator who can still use `sudo`, on
  Enterprise Linux with a password and in the group `wheel`:
  `sudo passwd svc_ansible`.

On hardened Enterprise Linux `passwd` takes only 15 characters or more, with
upper and lower case letters, a digit and a symbol, and no more than four of
one kind in a row. The job asks for 15 characters too. If your shared password is
shorter, choose a new one for **every** machine, as
[the recipe for it](#give-or-change-the-labs-sudo-password) shows: Semaphore holds
one password for all of them. Without any of these ways in, the recovery point
from before the STIG is what is left.

**Check:** `sudo chage -l svc_ansible` on the machine shows a later `Password
expires` date, and **Ping** and **Baseline preview** pass.

**Undo or next:** nothing to undo. Note the next date where you keep your
maintenance dates: a password set on one day expires on one day, on every
machine that got it.
[Chapter 9](09-security-benchmarks.md) has the rest of what a STIG changes.
