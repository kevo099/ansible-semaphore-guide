# 8. Patching and daily operation

[Previous: recovery](10-recovery.md) · [Next: security benchmarks](09-security-benchmarks.md)

## Goal

Operate the lab deliberately: know which hosts a job will touch, understand its
maintenance effects, and verify the result beyond the job's exit status.

## A normal practice session

1. Check the hypervisor's current guest state and capacity. Start only the lab
   guests you own, using your platform's normal controls.
2. Confirm the controller, database and private browser tunnel are ready.
3. Check Semaphore for running or queued tasks. Verify the selected repository
   ref, inventory, target limit and variable group.
4. Run a connectivity check before a configuration job.
5. Inspect the complete result, then verify the intended target behavior.
6. Finish jobs before stopping guests. Stop targets first, then the controller,
   using graceful shutdown rather than a forced power cut.

Use [**Checks → Health report**](task-tabs.md) to check every lab host at
the start of a session. It counts pending updates from the package data already
on the host, says how old that data is, and asks for attention once it is two
days old or missing. It also says when the password of `svc_ansible` expires.
[Two settings](settings.md#the-values-you-can-change) prepare it for a daily
schedule. With `report_attention_fails` the job ends in error when a host needs
attention, because Semaphore sends its alert only for a failed job. With
`report_update_limit` at `0` the updates that the weekly Patch installs anyway
do not count. [The runbook](runbooks.md#get-a-message-when-a-machine-needs-attention)
has the steps.
**Reboot → Reboot one target** restarts exactly one host after an explicit
choice in its Run dialog. [The runbooks](runbooks.md) show how to run and read
them, with the other day-to-day tasks: onboarding, retiring a target and
changing the sudo password.

An application service being enabled does not require its VM to run all day.
Keep VM power scheduling separate from package/service configuration and from
Semaphore's job schedules.

## Patching one target at a time

**Where: controller.** Establish a usable recovery point and a maintenance
window before package changes. Read [`patch.yml`](../playbooks/patching/patch.yml).

```bash
ansible-playbook playbooks/patching/patch.yml --limit lab-ubuntu --list-hosts
ansible-playbook playbooks/patching/patch.yml --limit lab-ubuntu \
  --private-key ~/.ssh/ansible_lab -K --check --diff
ansible-playbook playbooks/patching/patch.yml --limit lab-ubuntu \
  --private-key ~/.ssh/ansible_lab -K
```

The preview refreshes the package lists on the host first and names the packages
that an apply installs now. It changes no package.

The lesson performs normal repository upgrades. On Ubuntu, it refuses an
upgrade transaction requiring automatic removal. On Enterprise Linux, it checks DNF's
reboot-advice result and treats unexpected errors as errors. It also stops at a
machine without an enabled repository, such as one whose RHEL registration has
lapsed, because DNF would have nothing to do there. It is not labelled
“security-only”: that claim would require the repository metadata and package
manager's supported security-selection behavior.

`serial: 1` applies the play to one host at a time. The run ends at the first
host that fails, stops answering or refuses a new login after its updates, and
the hosts after it are not touched. It also ends there when a service that ran
before the updates has failed after them; the message names it. A service that
is only stopped, or that keeps starting again, does not count. With different
sudo passwords, the beginner path remains separate single-target jobs.

### When one machine is off

Baseline and Patch need every selected machine. With one switched off, the
preview ends, nothing is saved, and the apply for all the others is refused. The
last lines of the preview name the machine and the Limit that leaves it out:

```text
No patch preview was saved: app-rocky1 failed or did not answer, and the error above says why. Not started: web1, web2. Repair it, or, if the others do not have that problem, go on without it: run the preview and then the apply with Limit lab,!app-rocky1.
```

In Semaphore, start the preview again. In its Run dialog, click **+** beside
`lab` under **Limit** and add `!app-rocky1`. Do the same for the apply. Its
dialog starts with `lab` alone again, and an apply with another Limit than its
preview is refused. In the terminal, quote it: `--limit 'lab,!app-rocky1'`.

Once the machine is back, preview and apply it by itself: click `lab` under
**Limit** and change it to the machine's name. A name added beside `lab` is
refused, because that is still every machine in Lab.

**Health report** still reports the others, but the job ends in error. While you
keep a machine off on purpose, leave it out in the same way, also in the schedule
of the report.

On a controller updated from an earlier release, the update adds this **Limit**
field to the Health report, Baseline and Patch templates whose Ansible options you
have not changed. In one that you changed, turn on **Limit** under **Ansible
prompts** yourself. Without it, Semaphore ignores a Limit that is sent with a job,
and the job runs on every machine.

### Ubuntu also updates itself

Ubuntu installs security updates by itself every morning, in Prod as in Lab, and
restarts the services that use them, but not the machine. So Prod can get an
update before you saw it in Lab. If Lab has to come first, switch that off on the
Prod machines, and then patch Prod every week without fail:

```bash
echo 'APT::Periodic::Unattended-Upgrade "0";' | sudo tee /etc/apt/apt.conf.d/99-patched-by-ansible
```

### Reboot explicitly

On the target, record the current boot ID before the planned operation:

```bash
cat /proc/sys/kernel/random/boot_id
```

Then, from the controller:

```bash
ansible-playbook playbooks/patching/patch.yml --limit lab-ubuntu \
  --private-key ~/.ssh/ansible_lab -K --check --diff -e '{"allow_reboot":true}'
ansible-playbook playbooks/patching/patch.yml --limit lab-ubuntu \
  --private-key ~/.ssh/ansible_lab -K -e '{"allow_reboot":true}'
```

The playbook reboots only if the OS reports that a reboot is needed. If none is
needed, an unchanged boot ID is expected. For a deliberate forced reboot
exercise, write a separately named playbook, make the choice explicit, and
include connection and application checks. Do not hide power actions in a
connectivity or audit job.

**Check after a reboot, on the target:** reconnect to that target over SSH or
use its trusted console. Compare its boot ID with the value recorded above;
the commands below inspect the target, including its loopback-only web lesson.

```bash
cat /proc/sys/kernel/random/boot_id
systemctl --failed
systemctl is-active chrony
curl --fail http://127.0.0.1:8080/
```

Use `chronyd` on Enterprise Linux and run the HTTP check only if the web lesson is
installed. Check direct SSH, sudo and the managed service as appropriate.
Ansible reconnecting proves SSH returned; it does not prove an application is
ready for users.

### Patch the controller as a target

The controller is no target until you add it. Once you know the jobs, add it to
patch it like the others. **Where: controller**, in the guide's folder:

```bash
bash controller/onboard-target.sh ADMIN@CONTROLLER_ADDRESS --name controller
```

Give the address that the other machines reach it at, not `localhost`. Never run
**Examples → Webserver** against it: the example replaces the nginx
configuration, and with it the proxy that publishes Semaphore.

A run never reboots the controller it comes from: the reboot would stop the run
in the middle and leave the hosts after it unpatched. The report then says
`Reboot required and left alone`. Restart the controller from its own terminal,
with `sudo systemctl reboot`, when no task is running.

Two kinds of update touch Semaphore itself:

- **PostgreSQL.** Its update restarts the database, and Semaphore with it, which
  ends the running job. When the preview lists `postgresql-16` on Ubuntu or
  `postgresql-server` on Enterprise Linux, leave the controller out, with
  `lab,!controller`. Update it from its own terminal when no task is running,
  with `sudo apt update && sudo apt full-upgrade` or `sudo dnf upgrade`. Then
  check that Semaphore runs, with `systemctl is-active semaphore`, and start it
  if it does not: `sudo systemctl start semaphore`.
- **A library that Semaphore uses, on Ubuntu.** `needrestart` would restart
  Semaphore and end the run halfway. The run holds that back, and the report
  asks for `sudo needrestart` from the controller's terminal, or a reboot.

## Set or renew the sudo password

**Baseline → Set the sudo password** gives `svc_ansible` one sudo password on every
machine in Lab, and **Prod · Set the sudo password** does it in Prod. The Run dialog
asks for it twice, 15 characters or more.

- **The present password, typed again,** starts its days anew, and nothing else is
  to do. A [hardened machine](09-security-benchmarks.md#passwords-get-a-last-day)
  needs that before the password's last day, which the Health report names 14 days
  ahead. One with fewer than 15 characters is refused; take a new one then. One
  longer than 128 bytes is refused too: sudo takes 256 at most, and would refuse
  a longer one once it is set.
- **A new password** has to get into Semaphore as well, before the next job. Pause
  the schedules. Run the job for Lab, and for Prod too where both inventories have
  the same **Sudo Credentials**. Then store it on the controller, and resume the
  schedules:

  ```bash
  cd ~/ansible-semaphore-guide
  sudo python3.12 controller/lab-sudo.py --replace
  ```

  Where Prod has a key of its own, change that one under **Key Store**.

The job first looks at every machine. When one does not answer or has another
password, it ends there, and nothing is changed anywhere. Then it sets the password
on one machine after the other, tries it there with `sudo`, and says until which day
it lasts. If it stops half way, the last lines name the machines that have the
password you typed, and the **Limit** for the others.

It does not serve machines with
[a password of their own in a Vault file](stage-4-add-target-first-job.md#do-give-semaphore-the-sudo-password),
and refuses them. After the password's last day no job can log in any more; the
[runbook](runbooks.md#every-job-on-a-hardened-machine-fails-the-password-has-expired)
has the ways that are left.

## Introduce drift carefully

Choose one file owned by a lesson, such as `/etc/motd`. Save its expected
content, change it on a disposable target, then preview and apply the owning
playbook. Confirm that only the expected task changes and that the next run
converges.

A drift audit and a drift repair are different workflows. An audit should
collect evidence without applying configuration. A repair should name the
desired state and its owner. Do not automatically remediate every difference
from another machine; some differences are intentional.

Useful read-only checks for later exercises include:

- SSH public-key fingerprints and effective `sshd` policy.
- Listening sockets and their bound addresses.
- Privileged account/group membership.
- Certificate parsing, subject/issuer and expiration.
- Failed services and pending package/reboot state.

When you write an Ansible audit with `command`, set `changed_when: false` for
read-only commands and check their exit codes. Do not declare success merely
because a helper produced some text. Structured output should be parsed and
validated; diagnostics belong on stderr.

## Add scheduling only after manual qualification

For a scheduled task, record its timezone, frequency, inventory, code ref,
maintenance scope and retry behavior. Check that the VM will actually be
running, that another task cannot overlap it, and that credentials remain
valid. Test the task manually under the service account first.

Start with an audit or connectivity check. On a controller updated from
`v1.5.0` or `v1.6.x`, schedule the per-system STIG templates, such as
**RHEL 9 · STIG audit**, rather than the old ones, which
[`--remove-replaced`](controller-update.md)
removes once nothing runs them. Schedule patching only after its recovery and
application checks work. A missed schedule should not silently
reboot a target outside the intended maintenance window.

A scheduled Baseline apply or Patch job needs a fresh preview each time, because
every apply uses its preview up. Schedule the matching preview shortly before
it, with the same Limit. If a machine is off at that time, the preview saves
nothing, and the apply is refused and changes nothing.

The example controller permits one application task at a time. Increase
concurrency only after measuring CPU, available RAM, storage and per-job
behavior; free-looking memory during a ping does not size a fleet-wide scanner.

[Chapter 16](16-semaphore-operations.md) shows how to create, observe and
remove schedules in Semaphore, which time zone they use, how the
concurrency limits behave and what stopping a task does and does not end.

## Inspect resource and retention growth

**Where: controller.**

```bash
free -h
df -h / /var/lib/postgresql /var/lib/semaphore
sudo du -sh /var/lib/semaphore /var/lib/postgresql
sudo journalctl -u semaphore --since today --no-pager
```

On an Enterprise Linux controller, PostgreSQL's data is under `/var/lib/pgsql`
instead of `/var/lib/postgresql`.

STIG reports grow fastest: about 28 MB for each scan of an Enterprise Linux
machine and 11 MB for one of Ubuntu, more for an apply, on the controller and
again on the machine. Nothing removes them.
[Chapter 9](09-security-benchmarks.md#the-seeded-stig-templates) has the commands
that list and delete old runs on both.

Job logs and reports can contain operational data or accidentally echoed
secrets. Keep them private, define retention, and review them before sharing.
Use the application and database's supported retention procedures. Deleting
the database volume is not a password reset or a log cleanup procedure.

## Check

You can explain what ran, which hosts it affected, whether a reboot happened,
what changed, how application readiness was confirmed, and which recovery
point would be used if the change failed.

## Concept

Reliable automation includes the action and its evidence. Scope, maintenance,
error handling, repeatability and recovery are part of the workflow, not tasks
to add only after an incident.
