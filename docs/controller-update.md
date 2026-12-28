# Update a controller to a newer guide release

[Back to the guide](../README.md) · [Stage 1: install the controller](stage-1-controller.md)

**Where: the controller, as its administrator.** A controller whose installer
seeded the guide's project takes a newer release of the guide without being
reinstalled: any Enterprise Linux controller, and an Ubuntu controller
installed from release `v1.5.0` on. The installers refuse to run a second time;
[`controller/update-controller.sh`](../controller/update-controller.sh) is the
way. An Ubuntu controller from an earlier release, or one built
[by hand](manual-controller-ubuntu.md), has no seeded project, and the tool
refuses it with `This controller was not set up by an installer that seeds
Semaphore; there is nothing to update.`; build its project by hand as
[chapter 6](06-semaphore.md) describes.

For a menu change alone, [organize the Task Templates tabs](task-tabs.md#organize-an-existing-project).
This works independently of a playbook or runtime update.

The whole upgrade is at most five steps, each described below:

1. [Get the newer copy](#do-get-the-newer-copy-of-the-guide) and
   [read the plan](#do-read-the-plan).
2. [Apply the update](#do-apply-the-update) to the lab folder and the
   Semaphore project.
3. [Update Ansible, Semaphore and its settings](#do-update-the-ansible-runtime-and-semaphores-ssh-settings),
   when the last lines of the plan name them. For `v1.18.0` they do on every
   controller installed before `v1.17.0`.
4. If you like, [bring machines you added earlier to the current
   standard](#do-bring-earlier-machines-to-the-current-standard).
5. If you like, [move the jobs to the tabs that the pages name](task-tabs.md#organize-an-existing-project).
   The update keeps your layout: on a controller from before `v1.14.0` **Ping** stays on
   **Baseline**, and **Health report** and **Reboot one target** on **Operations**, where
   the pages say **Checks** and **Reboot**. A tab that the update adds, **STIG · Oracle
   Linux 9**, comes after your last one.

A controller from a release before `v1.12.0` also gets new names, tabs and
paths; [the last section](#coming-from-a-release-before-v1120) is for that one.

## Before enabling scheduled jobs after an update

Review any scheduled Baseline and Patch jobs. Each apply needs a fresh,
successful preview with the same runner and selection. That holds for your own
copies of those templates as well: run the preview with the **Limit** that the
copy has. Run the
[selection check](inventory-checks.md) on an enrolled host and test the preview
and apply sequence on a disposable target before resuming scheduled changes.

The update leaves your inventory as it is, and every template setting that you
changed. Groups of your own in `lab.ini` keep working as a **Limit**, except in
**Users** and **Webserver**, which take one machine per run now.

**For Lab, Prod and All,** run the
[one-time inventory setup](inventory-environments.md#set-up-once) from the new
copy after the update. It reuses what you set up by hand in `v1.16.0`. Then run the
updater once more, as [Run jobs on Prod](inventory-environments.md#run-jobs-on-prod)
shows. Use the new copy for onboarding and removal from then on, so that the
helpers check Prod membership.

## Do: get the newer copy of the guide

Let GitHub tell you when there is one: on the page of
[this repository](https://github.com/kevo099/ansible-semaphore-guide) choose
**Watch → Custom → Releases**. A security fix of Semaphore reaches your controller through
a release of this guide, which pins the version.

**Where: the controller, in the guide's folder, as your administrator.** Every page
of this guide expects that folder as `~/ansible-semaphore-guide`. If yours has
another name, such as `~/guide-v1.8.0`, rename it once:

```bash
mv -T ~/guide-v1.8.0 ~/ansible-semaphore-guide
```

If `mv` refuses with `File exists` or `Directory not empty`, an earlier copy has
that name: move it aside first. On a controller with
[the four `fapolicyd` rules](09-security-benchmarks.md#harden-the-controller-itself),
write them again afterwards, because one of them names the folder.

Replace `RELEASE_TAG` with the tag of the release you want, as the repository's
releases page names it; `git tag --list` shows the tags you have after the
fetch:

```bash
cd ~/ansible-semaphore-guide
git status --short
git fetch --tags origin
git checkout RELEASE_TAG
```

`git status --short` should print nothing. If it lists a guide file you edited,
such as an `onboard-linux.sh` that you filled in, copy it aside, then put the
guide's version back with `git checkout -- FILE`. Until then the last command
refuses with `Your local changes to the following files would be overwritten by
checkout`, and the folder stays on the old release. Git warns that the checkout is a "detached HEAD";
that is expected for a release tag. Run every command on this page from this
folder, and run `add-target.sh` from it too.

## Do: read the plan

```bash
sudo bash controller/update-controller.sh
```

Without options it only shows its plan, and it exits with status 1 while the
plan lists a problem, ending with `Plan only. Resolve the N problem(s) above
before you run it with --apply.` For each guide file in the lab folder
(`playbooks/`, `ansible.cfg` and the report summarizer) it compares three
versions: yours, the guide's version you last installed, and the new one.

- A file only the new release changed is updated, and a file it no longer
  ships is removed if you never changed it.
- A file only you changed is kept as it is.
- A guide file you deleted stays deleted, unless the release changed it.
- Anything both changed stops the update: a file you and the release both
  changed, a file you changed that the release removes, a guide file you
  deleted that the release changed, or a file of yours at a path the release
  now uses. Compare them and decide; `--replace-edited` takes the release's
  version, and the folder's Git history keeps yours. For a playbook that the
  release moved to its feature's folder, the message names the new path and
  the `git show` command that prints your version: the seeded templates run
  the new file, so make your change again there after the update.
- Other files you added are never touched.

The plan also lists the `content/` folders it would create for SCAP files you
supply, the Semaphore variable groups, template tabs and templates it would
add, the seeded templates it would put on a tab or give a **Limit** in the Run
dialog, and the seeded objects that this release replaces. It names `playbooks/callback_plugins/__pycache__` when
that folder has to be made, or opened to the `semaphore` account again: a run
under `umask 077` leaves it closed, and then every job fails. It shows whether
the readiness check passes before the update. Its last lines name the Ansible
runtime, Semaphore and its settings when those are older than this copy;
[their section](#do-update-the-ansible-runtime-and-semaphores-ssh-settings)
updates them.

To keep the plan, add `| tee ~/update-plan.txt` to the command. When the tool
asks for a Semaphore login, the question appears on the terminal and stays out
of the saved file.

## Do: apply the update

When the plan is what you expect, apply it:

```bash
sudo bash controller/update-controller.sh --apply
```

It changes nothing when the lab folder has staged changes, uncommitted changes
to guide files, a link where a guide file or folder belongs, files that both
changed, or no `.guide-files.json` after an earlier update; it then says how to
restore that file from Git, or how to apply a reverted update again. Each
uncommitted guide file comes with advice: when `.guide-files.json` is among
them, an earlier update wrote every file and stopped before its commit, so
commit them together; otherwise commit your own edit, or discard what an
interrupted update wrote. It also refuses to run twice at once, to run while
`semaphore.service` is stopped, and to update a lab folder that belongs to
root. It finds the installer's first commit on any local branch, so a folder
whose history was re-rooted as [the Git migration appendix](appendices/git-migration.md)
shows updates normally while the old history is kept on a local branch.

It then logs in to Semaphore and checks the project before changing anything.
Only templates bound to the lab folder's repository and inventory count as
seeded, so a template of yours with the same name is left alone. In Semaphore it
adds what the project lacks, and puts a seeded template that has no tab on its
tab. Releases before `v1.17.0` seeded **Health report**, Baseline, Patch, the STIG
audits, **Users** and **Webserver** without a **Limit** in the Run dialog. The
update adds it where you have not changed the template's Ansible options, so that
a job can [leave out a machine that is off](08-operations.md#when-one-machine-is-off).
**Users** and **Webserver** now take one machine per run, also in copies of
yours. When all your seeded templates use the same vault password, as the
per-target sudo option in
[Stage 4](stage-4-add-target-first-job.md#do-give-semaphore-the-sudo-password)
sets up, the new templates get it too. Before it edits any template, it saves
every template to a root-only file under `/root/ansible-lab-update/`, and it
confirms each template it edits, putting it back if Semaphore changed any other
setting. If it cannot confirm an edit, it leaves a `pending-template-ID.json`
record there, and later runs stop until you have checked that template in the
UI and deleted the record. It never changes Semaphore itself, the database,
Ansible, the machines in the inventory, a key's secret, a template's variable
groups, or a tab you chose, and it deletes nothing unless you ask.

Last, it checks that the lab folder is exactly as planned; if you edited a
guide file meanwhile, it stops without touching the folder, and a second run
picks up from there. If writing the files fails part way, for example on a
full disk or Ctrl-C, it puts back the files it had written, says that nothing
in the folder changed while Semaphore is already updated, and stops; run it
again once the cause is fixed. If you save a file in the very moment it is
replaced, the swap is undone, your version stays, and the update stops. It
writes the files as the lab folder's owner, so the `semaphore` group can still
read them, restores SELinux labels on Enterprise Linux, and commits them in the
folder's Git history with `.guide-files.json`, the record of the guide's own
versions that the next update compares with. A second run reports nothing to
do, and the plan then ends with `Plan only. There is nothing to change.`

`git revert HEAD` in the folder undoes that commit's files, not the Semaphore
changes: the tabs and templates the update added stay and need those files,
and templates removed with `--remove-replaced` stay removed. If that update
was the folder's first, which created `.guide-files.json`, the next update
stops and names the revert commit; to apply the update again, revert that
commit with `git revert COMMIT` as the folder's owner and run the update. After
a later update, the revert restores the previous record, so the next update
plans the same changes again; check its plan before `--apply`.

## Options and logins

With a different lab folder, add the same `--lab-dir DIR` the installer used;
without it, the update stops with `No lab folder at /opt/ansible-lab; pass the
--lab-dir the installer used.` If several projects share the seeded project's
name, pass `--project-id` with its ID.

If you changed the administrator's password in the UI, as Stage 1 asks, the
stored installer password no longer works, and the update asks for a Semaphore
administrator's login and password at the terminal. A password login cannot
pass a second factor, so when the administrator uses one, as
[chapter 15](15-identity.md) sets up, use a token. For a token, or an
unattended run, create an API token for a Semaphore administrator, or for the
project's owner or a manager, as
[chapter 17](17-api-and-integrations.md#do-inspect-swagger-and-token-access)
shows, pass it as `SEMAPHORE_API_TOKEN` with
`sudo --preserve-env=SEMAPHORE_API_TOKEN`, and delete the token afterwards.

## Readiness before and after

The update tool runs the readiness check before and after the update. A check
that already failed before is listed with its fix, and the update still
completes; only a check that newly fails ends it with an error. On a controller
whose UI was exposed over HTTPS before 24 September 2026, expect
`nginx_listens_only_where_expected`: the exposure script then left nginx's
default site on port 80. Run it again from the new copy, which removes that site
and keeps your certificate, so the browser's fingerprint does not change:

```bash
sudo bash controller/expose-semaphore.sh --mode https
```

On a controller already exposed over HTTPS, or on loopback, this does not
restart Semaphore, so running tasks continue.

## Do: update the Ansible runtime and Semaphore's SSH settings

Ansible, the Semaphore program, its settings and its systemd unit live outside
the lab folder and the project, so the update tool leaves them alone and only
names them. [`controller/update-runtime.sh`](../controller/update-runtime.sh)
updates them, on Ubuntu and Enterprise Linux alike. Without options it shows
its plan and changes nothing:

```bash
sudo bash controller/update-runtime.sh
```

On an Ubuntu controller installed from `v1.16.0`:

```text
This copy of the guide -> the controller's Ansible runtime, Semaphore and its settings
  Ansible runtime /opt/ansible-venv, packages to install at the pinned version: 6
    ansible-core 2.21.4 -> 2.21.7
    cryptography 50.0.1 -> 50.0.2
    MarkupSafe 3.0.3 -> 3.0.4
    packaging 26.3 -> 26.4
    pycparser 3.0 -> 3.12
    PyYAML 6.0.3 -> 6.0.5
  Semaphore 2.19.12 -> 2.19.21; its database is saved first.
  SSH connection reuse for Semaphore jobs: already set.
  SSH connection check for Semaphore jobs: to add to ANSIBLE_SSH_ARGS in /etc/semaphore/config.json.
  Semaphore's start after a PostgreSQL update: to add to postgresql@16-main.service; without it Semaphore stays stopped.
Plan only. Run again with --apply to make these changes; Semaphore stops while they are made.
```

| Part | What it is for |
| --- | --- |
| Ansible runtime | The versions that [`requirements-controller.txt`](../requirements-controller.txt) pins, installed in place. Packages you added are kept. |
| Semaphore | The Community release this copy pins, downloaded and checked against its SHA-256 before anything stops. |
| SSH connection reuse | A job logs in to a machine once instead of once per task. Controllers installed before `v1.8.0` lack it. |
| SSH connection check | A job ends two minutes after a machine stops answering. In a test with a machine switched off it ended after 135 seconds; without the check it took 980, and every queued job waited with it. |
| Start after a PostgreSQL update | On Ubuntu only: a [PostgreSQL update](11-troubleshooting.md#semaphore-stays-stopped-after-ubuntu-updated-postgresql) stops Semaphore, and until now nothing started it again. |

**Why update Semaphore.** Two advisories of medium severity have been published
since 2.19.12. With either, somebody with the manager role in one project can
change something in another: a template's vault entry
([GHSA-ffp6-w57q-758q](https://github.com/semaphoreui/semaphore/security/advisories/GHSA-ffp6-w57q-758q),
fixed in 2.19.20), or its list of repositories
([GHSA-q9cq-8j9q-r93m](https://github.com/semaphoreui/semaphore/security/advisories/GHSA-q9cq-8j9q-r93m),
fixed in 2.19.22). On December 25, 2026 there was no Community download of
2.19.22, so 2.19.21 does not have the second fix yet. Until a release of the
guide does, give the manager role only to people you trust with every project
on the controller.

While no task runs, apply the plan:

```bash
sudo bash controller/update-runtime.sh --apply
```

It ends with `Updated. The readiness check passed.` On an Ubuntu controller
the run that took Semaphore from 2.19.12 to 2.19.21 lasted 2.7 seconds. While
a Semaphore task runs, it stops before it changes anything, because stopping
Semaphore ends that task; `--force` goes ahead anyway. The start after a
PostgreSQL update needs no stop. It downloads from GitHub and PyPI; name
[an outbound proxy](stage-1-controller.md#behind-an-outbound-proxy) on its
command line as you did for the installer. A second run reports `Nothing to do:
all of it matches this copy of the guide.`

A registered [runner](18-runners.md#do-install-the-runtime) is an installation
of its own and needs the same Semaphore release as the controller. Update it
right afterwards, as chapter 18 describes.

### If it fails, or you want to go back

Before it changes a part, it saves that part as it was, for root only, under
`/root/ansible-lab-update/`, with the time in each name:

| File | Holds |
| --- | --- |
| `ansible-venv-before-TIME.txt` | The list of installed packages |
| `semaphore-config-before-TIME.json` | Semaphore's configuration, with its secrets |
| `semaphore-VERSION-TIME` | The earlier Semaphore program |
| `semaphore-db-before-TIME.dump` | Semaphore's database, with its secrets |

If the packages do not install, it installs the earlier ones again. If the new
Semaphore cannot be installed, cannot prepare the database or does not answer,
it puts the earlier program and the saved database back and says so; the last
two cases were tried on a controller, and its templates and keys were intact
afterwards. When it ends early for another reason, such as a full disk or a
closed SSH session, it starts Semaphore again; run it once more when the cause
is gone.

To go back later, open a root shell on the controller with `sudo -i`, stop
Semaphore while no task runs, take back the parts you want, and start it again.
The earlier program belongs to the earlier database: never put one back without
the other.

```bash
cd /
systemctl stop semaphore

# Ansible
/opt/ansible-venv/bin/pip install --requirement /root/ansible-lab-update/ansible-venv-before-TIME.txt
chmod -R go+rX /opt/ansible-venv

# Semaphore's configuration
install -m 0640 -o root -g semaphore /root/ansible-lab-update/semaphore-config-before-TIME.json /etc/semaphore/config.json

# Semaphore and its database: what was changed or run in Semaphore since then is lost
install -m 0755 /root/ansible-lab-update/semaphore-VERSION-TIME /usr/local/bin/semaphore
if command -v restorecon >/dev/null; then restorecon -F /usr/local/bin/semaphore; fi
runuser -u postgres -- dropdb --if-exists semaphore
runuser -u postgres -- createdb -T template0 -O semaphore semaphore
runuser -u postgres -- pg_restore --exit-on-error --dbname semaphore < /root/ansible-lab-update/semaphore-db-before-TIME.dump

systemctl start semaphore
```

## Do: bring earlier machines to the current standard

Machines you added with an earlier release keep working. The update changes
nothing on them, and their inventory lines and trusted host keys stay. A
machine that was prepared by hand, or by an earlier copy of the onboarding
files, can still differ from what the onboarding script sets up today: the
sudo rule in `/etc/sudoers.d/90-ansible-lab`, the SSH drop-in that keeps
`svc_ansible` key-only, and authorized keys that are exactly the service key.
To bring such machines in line, run the one command of
[Stage 2](stage-2-existing-machines.md) for them. `--keep-password` leaves each
account's sudo password as it is:

```bash
bash controller/onboard-target.sh ADMIN@VM_ADDRESS ADMIN@OTHER_ADDRESS --keep-password
```

For a machine that the inventory lists under the name you gave it at the time,
it says `Already present as NAME: ...; nothing changed.` and keeps that name,
and the run ends with `Prepared and in the inventory: ...`. The account's
authorized keys become exactly the service key, so pass `--extra-key FILE` for
a key of your own that must stay. Afterwards
`sudo python3.12 controller/lab-sudo.py` reports that the lab inventory already
uses your **Target sudo password** key, and **Ping** and **Baseline preview** pass as
before.

**Files that you filled in** with an earlier release, `~/onboard-new-vm.yaml` for
new VMs or an `onboard-linux.sh` with your key, still prepare a machine that the
updated controller accepts. Make them again from this copy of the guide, so that
new machines get the checks of today:
[the file for new VMs](stage-3-new-vms-cloud-init.md#do-put-the-service-key-into-cloud-inityaml),
[the script](stage-2-existing-machines.md#alternative-environment-variables-or-edited-constants).

## What `v1.18.0` changes in the STIG jobs

- **STIG apply** can switch FIPS mode on in the same run, with
  [`stig_fips_mode`](09-security-benchmarks.md#what-the-content-leaves-to-you) in
  its variable group. Without it nothing changes, and its last message names the
  setting while the rule about FIPS mode fails.
- **STIG apply on Ubuntu** refreshes the package lists before the fixes, and
  applies no fix when it cannot. With old lists the fixes installed no package
  and said nothing.

The update adds no job and no tab.

## What `v1.17.0` changes in the day-to-day jobs

- **Set the sudo password** is new, on the **Baseline** tab and, once you use Prod,
  on **Prod**. It [sets or renews the password](08-operations.md#set-or-renew-the-sudo-password)
  of `svc_ansible` on every machine.
- **Health report** measures every local file system. Before, it looked at `/` and
  `/var` only, so a full `/boot` or data disk can ask for attention now. With
  [a setting](settings.md#the-values-you-can-change) it ends in error for a machine
  that needs attention, and Semaphore sends its alert.
- **Patch** stops before the next machine when a service that ran before the updates
  has failed after them.

## What `v1.17.0` changes in the STIG jobs

- **STIG audit ends with what has to be done before an apply** on each machine, and
  **STIG apply refuses before its first fix** until that is done. It also refuses when
  the scan before the fixes skipped most of its rules, or when the exceptions file names
  a rule that the content does not have.
  [Chapter 9](09-security-benchmarks.md#the-seeded-stig-templates) has the list.
- **STIG apply runs the fixes twice on Enterprise Linux,** so one job does what took two.
  Its last message says whether another one would close more.
- **STIG audit takes a Limit,** so one machine can be scanned again without the others. Its
  last lines are an overview, one line for each machine, with what opened and closed since
  the scan before.
- **On Ubuntu the jobs install `usg` themselves** where Ubuntu Pro is attached.
- **Ubuntu is scanned with the latest STIG that `usg` lists,** V1R6 with `usg`
  24.04.9, so the counts differ from earlier reports. Set `stig_usg_profile` to
  `stig-v1r1` to keep the earlier one.
- **The findings file** has a new last column, `next_step`. Its first column is
  headed `vendor_category`, and `category` only after a scan with DISA's file.
- **`playbooks/stig/audit.yml` and `apply.yml`, run directly,** now write to
  `stig-reports/<system>/<version>/STAMP/` and use
  `content/<system>/<version>/tailoring.xml` when it exists. Before, they did
  neither.
- **On Enterprise Linux** a scan also installs `openscap-engine-sce`, and on
  Oracle Linux the kernel package its content looks for.

## Check

The update ends with `Updated to RELEASE_TAG. The readiness check passed.`, with a
`Note:` after it for anything that is left for you to do, or
with the readiness checks that already failed before it. The **Task Templates**
page keeps your existing layout. Check that **Ping** succeeds under **All**.
[Find the jobs by tab](task-tabs.md) if you organized the project. After
`update-runtime.sh --apply`, `/usr/local/bin/semaphore version` and
`/opt/ansible-venv/bin/ansible --version` name the pinned releases, and its
plan reports nothing to do.

## When it fails

Every stop names its fix; [controller update
stopped](11-troubleshooting.md#controller-update-stopped) lists the messages
and next steps.

## Coming from a release before v1.12.0

### The tools' earlier paths

Releases up to `v1.8.0` kept the controller tools in the guide's `scripts/`
folder; now they are in `controller/`. `scripts/update-controller.sh` and
`scripts/add-target.sh`, which VMs prepared with an earlier copy still print,
remain as wrappers that pass their options on.

### The Operations tab

A controller from before this tab existed gets it after its existing tabs,
with **Health report** and **Reboot one target**. The controller tools that
came with the same release run from the guide's folder and need nothing from
the update; only the copy of the service key that Stage 3 uses is yours to
make, as [Stage 1](stage-1-controller.md#do-save-the-service-key) shows.

### Feature names, tabs and folders

Release `v1.12.0` names what the installer seeds after its feature, gives each
feature a tab, and keeps each feature's playbooks in a folder of their own. An
update brings a controller of an earlier release to the same, in place:

| Earlier | From `v1.12.0` |
| --- | --- |
| Project **Ansible Practice** | **Ansible Automation** |
| Administrator **Lab Administrator**; its login stays `admin` | **Ansible Admin** |
| Key **Practice target SSH** | **Target SSH key** |
| Key **Lab sudo** | **Target sudo password** |
| Repository **Local lab folder** | **Local playbooks** |
| Inventory **Lab inventory file** | **Inventory file** |
| Variable group **Practice defaults** | **Defaults** |
| Tab **Lessons** | **Baseline**; **Users** and **Webserver** move to a new last tab, **Examples** |
| `playbooks/ping.yml`, `playbooks/baseline.yml` | `playbooks/baseline/` |
| `playbooks/patch.yml` | `playbooks/patching/patch.yml` |
| `playbooks/report.yml`, `playbooks/reboot.yml` | `playbooks/operations/` |
| `playbooks/stig-audit.yml`, `playbooks/stig-apply.yml` | `playbooks/stig/audit.yml`, `playbooks/stig/apply.yml` |
| `playbooks/users.yml`, `playbooks/webserver.yml`, `playbooks/templates/` | `playbooks/examples/` |
| Variable `lab_practice_users` of **Users** | `lab_example_users` |
| STIG results on a target under `/var/log/stig-practice/` | `/var/log/stig-scans/` |

- **Renames.** The plan lists each one under `To rename`. An object is renamed
  only while it still has its earlier name, so one you renamed keeps yours.
  The keys keep their secrets, the inventory keeps its sudo credential, and
  the templates keep their task history. When something of yours already has
  one of the new names, the plan reports it as a problem and nothing is
  changed until you rename yours. The same holds when two variable groups or
  two tabs have the earlier name, because the update cannot tell which one the
  installer made. A project you renamed is found with `--project-id`.
- **Tabs.** The two example templates move to **Examples** unless you gave
  them another tab. Every tab also moves one place up, once: the earlier
  releases put their first tab at the place of Semaphore's own **All** tab,
  and a tab saved there would come before it.
- **Paths.** The seeded templates are pointed at the new paths after the lab
  folder holds them. A thin playbook at each earlier path still runs the moved
  one, so a template of yours, or a command you typed, that names an earlier
  path keeps working. The plan lists such templates under `Templates of yours
  that name a playbook's earlier path`; change their **Path to playbook file**,
  because a later release will remove the thin playbooks.
- **Logins.** Semaphore lets only an administrator or the project's owner
  rename the project, and only an administrator rename a user. With another
  login the plan says which of those names it leaves, and updates everything
  else.
- **Your own playbooks.** [`playbooks/site/`](settings.md#your-own-playbooks)
  is the folder for them. One you keep directly in `playbooks/` goes on
  working as it is.
- **Values beside the playbooks.** Ansible reads `group_vars/` and
  `host_vars/` beside the playbook that runs, and the guide's playbooks now run
  one folder further down. If the lab folder has `playbooks/group_vars` or
  `playbooks/host_vars`, the plan of this update stops and asks you to move it
  to `inventories/`, where Ansible reads it for every playbook.
- **On your targets.** Nothing changes until a template runs. The next
  **Baseline apply** reports the login banner as changed, because its first
  line now reads `Managed by Ansible:`. The next **Users** and **Webserver**
  runs report the accounts' comment and the page's title as changed. STIG runs
  write to `/var/log/stig-scans/`; the results of earlier runs stay in
  `/var/log/stig-practice/` until you remove them. A variable group of yours
  that sets `lab_practice_users` stops **Users** with a message that names the
  new variable.

What does not change: the lab folder `/opt/ansible-lab`, the `lab` inventory
group, the `svc_ansible` account and what the onboarding put on your targets.
The service key of a controller installed earlier keeps its comment,
`ansible-practice`, where a new one has `ansible-automation`; the key is the
same either way. Before it changes anything, the update saves the renamed
objects and every template as they were under `/root/ansible-lab-update/`.

Do not undo this one update with `git revert` alone: the revert takes the
playbooks' new folders out of the lab folder, while the seeded templates go on
naming them and fail. Get the files back as [above](#do-apply-the-update),
after the folder's first update by reverting the revert commit, otherwise by
running the update again.

### From one STIG tab to one per system

Release `v1.7.0` replaced the single **STIG** tab with one tab per system and
version. An update adds the new tabs and templates and keeps what they replace,
which goes on working: up to four STIG templates, the **STIG** tab and the
**Local SCAP content** variable group, depending on the release. The plan lists
them as replaced. If you scanned with a SCAP file of your own, move it into its
system's folder in `/opt/ansible-lab/content/`, such as `rhel/9/`, as the
folder's owner; the playbook scans with the one benchmark there. Once you have
checked the new tabs, delete the old objects with:

```bash
sudo bash controller/update-controller.sh --apply --remove-replaced
```

It deletes them only after the lab folder holds the new playbooks, and first
saves their settings, schedules and integrations to a root-only file under
`/root/ansible-lab-update/`. A template's task history goes with it, so keep
any output you need. A template that a schedule or an integration still runs is
kept, and the plan names those, for example `schedule 'nightly audit' (ID 1)
runs it`: recreate them on the per-system templates, such as **RHEL 9 · STIG
audit**, delete them from the old one, and run the command again. The tab and
the variable group go only when no other template uses them, and a **Local SCAP
content** group that you filled in is kept with your values; delete it in the
UI once you have copied them.

STIG reports from `v1.8.0` on go to one folder per run, named after the
controller's UTC start time, such as `20261019T061020Z`.
