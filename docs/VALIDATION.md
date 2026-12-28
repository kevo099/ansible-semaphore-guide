# Validation and limits

[Back to the guide](../README.md)

This page says what the current release has been verified to do, what it has
not, and how to repeat the checks. The dated records keep the details of each
run; this page only summarizes them.

## Current baseline

| Component | Tested version |
| --- | --- |
| Semaphore | Community 2.19.21, checksum-verified native binary |
| Ansible Core | 2.21.7, with every Python dependency pinned in [`requirements-controller.txt`](../requirements-controller.txt) |
| Controller | Ubuntu Server 24.04, AlmaLinux 9.9 and RHEL 9.9, each with its seeded installer; Rocky Linux 9.8 with earlier releases of this guide |
| Database | PostgreSQL 16 |
| Targets | Ubuntu 24.04, RHEL 9.9, AlmaLinux 9.9, Oracle Linux 9.8 and Rocky Linux 9.9 |

## What has been verified

| Scope | Result | Record |
| --- | --- | --- |
| A full launch on a small fleet | `v1.16.0` was launched on new Proxmox VMs and used with up to ten targets on four systems, Lab and Prod, vendor STIG, Entra ID login packages, Oracle Linux and a playbook from another team's repository. The faults it showed are repaired in this release, and the repairs ran on the same machines. | [December launch record](validation/2026-12-fleet-launch.md) |
| Hardened machines with Entra ID login on Azure | One **STIG apply** took RHEL 9.9 from 258 failing rules to 11, Oracle Linux 9.8 from 267 to 25 and Ubuntu Pro 24.04 from 68 to 9. Real accounts signed in with `az ssh vm` afterwards, also in FIPS mode. Run Command needs a setting of the VM in FIPS mode. Azure Backup went on. Nine machines in Lab and Prod got a new sudo password by job, and Patch stopped at a machine whose service had failed. A controller that began as `v1.1.0` was updated release by release. | [Azure, December 2026](validation/2026-12-azure.md) |
| What the vendors' STIG content leaves open | With `stig_fips_mode` one **STIG apply** switched FIPS mode on with the vendor's tool on AlmaLinux 9.9 and on Ubuntu Pro 24.04, and its rule passed after the job's restart. On Ubuntu the apply refreshes the package lists first: with old ones the fixes had installed nothing and said nothing. What stays open afterwards is listed rule by rule, with two findings on Oracle Linux 9.8 that are no fault of the machine. | [Open rules, December 2026](validation/2026-12-open-rules.md) |
| Adding targets between jobs | A RHEL 9.8 controller running the public v1.13.0 release picked up Ubuntu 24.04 on the next Ping. Tested the changes below with both onboarding helpers and the same Semaphore templates. | [Inventory checks](#adding-targets-between-jobs) |
| Core guide on fresh VMs (chapters 2 to 10) | Three fresh controllers (Ubuntu installer, Ubuntu manual, seeded AlmaLinux), two fresh targets, all five lessons, the UI templates, Git and Vault, and an isolated restore, on ansible-core 2.20.8; rechecks on registered RHEL and Ubuntu Pro guests and on Rocky Linux 9.8, then on 2.20.9. | [September 2026 core verification](validation/2026-09-baseline.md) |
| ansible-core 2.21.4 | Both installers resolved exactly the pinned set and passed readiness. A seeded RHEL 9.8 controller then seeded eleven templates and ran ten of them against an Ubuntu 24.04 Ubuntu Pro target, including `changed=0` repeats and a STIG apply with the approved reboot. | [2.21.4 requalification](validation/2026-09-community.md#ansible-core-2214-requalification) |
| Semaphore Community features (chapters 14 to 18 and the appendices) | Each capability is classified as working, paid only or not present in 2.19.12, with its live result and limits. | [Community coverage](COMMUNITY-COVERAGE.md) and [the campaign record](validation/2026-09-community.md) |
| New chapters as written | Each new chapter's example files and command blocks were run as written on the campaign controller: inputs, other apps, identity, operations, API and webhooks, task identity, runners, export and syslog. Key rotation, identity providers and the upgrade drill rely on the feature tests. | [Rehearsal](validation/2026-09-community.md#rehearsal-of-the-new-chapters) |
| Azure (chapter 13) | The example playbooks created a controller and two cloud-init targets; a one-shot playbook prepared a third VM created outside Ansible; all lessons, a Semaphore run, reboots, stop and start, and removal passed, with `changed=0` repeats. A review's fixes were retested on a second lab. | [Azure record](validation/2026-09-azure.md) |
| Onboarding, STIG and seeded controllers on Azure | The universal cloud-init file and the Run Command script prepared Ubuntu 24.04, AlmaLinux 9.8 and RHEL 9.8 VMs, including existing VMs without SSH, and refused the unsafe inputs and configurations two reviews raised. The vendor STIG with reboot hardened Ubuntu Pro, AlmaLinux and RHEL targets, after which the lessons still repeated with `changed=0`. Both seeded installers, including all Ubuntu exposure modes, ran on Azure, and the local SCAP content template scanned with DISA's RHEL 9 and Ubuntu 24.04 benchmarks. | [Onboarding and STIG record](validation/2026-09-onboard-stig.md) |
| From a VM to an onboarded target | Every way of preparing a VM in [the onboarding map](ONBOARDING.md) ran on Azure in October, the console path over SSH, first from `v1.7.1` and then with this release, on RHEL, AlmaLinux and Rocky Linux 9.8 and Ubuntu 24.04 targets, with an AlmaLinux controller and then a fresh Ubuntu one. The review's fixes were checked live, including the bootstrap playbook's key-path fix, Rocky Linux's Marketplace plan, kept scheduled templates and SSH connection reuse. The vendor STIG with reboot ran on all four systems, Rocky Linux for the first time. | [October onboarding record](validation/2026-10-onboarding.md) |
| The five stages on Proxmox | The stage pages were followed on Proxmox VE 9.2 in November: an Ubuntu controller and an AlmaLinux controller from `controller/`, a `v1.8.0` controller updated in place, `onboard-linux.sh` and the bootstrap playbook on machines that existed, `cloud-init.yaml` as vendor data on new Ubuntu 24.04, AlmaLinux 9.8 and Rocky Linux 9.8 VMs and on a clone, a NoCloud seed, and `add-target.sh --from-info` with console-stamped lines; Ping and Baseline passed on all three systems. RHEL as a controller, Azure and a browser walk through Semaphore were not rerun. | [Record](validation/2026-11-workflow-proxmox.md) |
| The shorter path on Proxmox | The one-command onboarding, `lab-sudo.py`, `remove-target.sh`, the opt-in sudo password in the cloud-init file, the **Operations** tab's two templates and the runbooks were run as written on Proxmox VE 9.2 in November: two machines onboarded in one run from an Ubuntu controller, new AlmaLinux 9.8, Rocky Linux 9.8 and Ubuntu 24.04 VMs and a template's clone that reached a passing Baseline preview without a login on the VM, a `v1.9.0` controller updated in place, a rebuilt controller, and a changed sudo password. After two reviews, the corrected scripts ran once more on an Ubuntu controller with a RHEL 9.8 target, including the reboot template and its refusal of the controller itself. Once the RHEL guest was registered again, a RHEL 9.8 controller was installed from `v1.10.0`, prepared itself as its one target through cloud-init with the sudo password, and passed Ping, Baseline and the Health report; `remove-target.sh` ran there with SELinux enforcing. Azure, a STIG-hardened machine under the one command and a browser walk through Semaphore were not run. | [Record](validation/2026-11-shorter-path.md) |
| Inventory info-grabber and `add-target.sh --from-info` | Offline tests cover address selection, the printed values and how `add-target.sh --from-info` reads them, duplicate/conflict refusal, SSH fingerprint verification and the Azure output limit. Live: the lines VMs printed through Run Command, cloud-init's log and `inventory-info.sh`, pasted at the prompt in an SSH terminal or piped in, added three VMs, and the command the bootstrap playbook printed added a fourth; a late remainder never reached the shell, Ctrl-C cancelled, hostile values were refused with nothing changed, and a rebuilt VM's new key was trusted after the two commands its refusal printed. | [Usage and limits](platform-azure.md#do-read-a-vms-values-for-the-controller), [the record](validation/2026-10-onboarding.md#a-fresh-ubuntu-controller-and-the-data-handoff), `tests/test_inventory_info.py` and `tests/test_add_target.py` |
| Upgrading an old controller on RHEL, end to end | A RHEL 9.8 controller installed from `v1.1.0`, with two machines added by hand, a changed administrator password and its own job history, was brought to this release without a rebuild: the update tool with `--remove-replaced` left the 24 templates and seven tabs of a fresh installation, `controller/update-runtime.sh` moved ansible-core from 2.20.8 to 2.21.4 and added SSH connection reuse with Semaphore down for 2.5 seconds, and the one-command onboarding accepted both machines under their earlier names. Ping, Baseline, Health report, Patch preview, a real patch run and the reboot template then ran from the RHEL controller against an Ubuntu and a RHEL machine. The run added the runtime script, the earlier-name case, the login question on standard error and the patch playbook's refusal to restart its own controller. | [Record](validation/2026-11-controller-upgrade.md) |
| STIG content against DISA's October releases | The vendors' packaged `stig` profiles, SCAP Security Guide 0.1.82, were compared by STIG ID with DISA's releases of 30 September: Red Hat's own RHEL 9 profile states V2R9 and covers 439 of V2R10's 445 rules, AlmaLinux's and Rocky Linux's are the RHEL 9 STIG, and Ubuntu Security Guide 24.04.8 still supplies V1R1. The STIG playbooks now name the release a scan measured, list the open rules by DISA category and STIG ID, take an exceptions file, and find DISA's benchmark in the system's content folder. All of it ran from a RHEL 9.8 controller against itself and an Ubuntu 24.04 target with Ubuntu Pro: vendor audits, DISA's V2R10 and V1R6 benchmarks, exceptions files made with `autotailor` and `usg generate-tailoring`, and the vendor's fixes with those files on both systems, where the rules left out stayed as they were. **STIG apply** left the restart of its own controller alone, and the hardened RHEL controller kept running jobs after its restart. AlmaLinux and Rocky Linux were not scanned with these changes. | [STIG content record](validation/2026-11-stig-content.md) |
| A STIG-hardened controller: RHEL 9.8 and Ubuntu 24.04 | A RHEL 9.8 controller was run under the vendor's `stig` profile in both orders. Installed first and hardened afterwards, Semaphore and its jobs kept running, while `fapolicyd` kept the administrator's Git, the update tool and the CLI from reading the guide's scripts, and `umask 077` made a new playbook unreadable to Semaphore. Installed on a machine hardened first, the installer stopped halfway and could not be run again. Both installers now stop before they change anything and print four `fapolicyd` rules; with them, a new installation, the one-command onboarding, the update tools and the templates passed on a hardened machine, also with `fapolicyd` watching the service. The SSH drop-in for `svc_ansible` is now `0600`. After an independent review, the corrected check, chapter 9's commands as printed and the update tool's message ran on a machine hardened once more. With FIPS mode enabled as well, in both orders, the jobs, the update tools and a browser walk of the UI passed, through the tunnel and over HTTPS by address; the one-command onboarding failed in FIPS mode and was corrected. An Ubuntu 24.04 controller hardened with `usg`, in both orders, passed the same walks after two corrections: `needrestart` no longer ends a run that updates the controller's own packages, and the SSH client's files that `usg` leaves for root only are made readable again. AlmaLinux and Rocky Linux controllers were not hardened. | [Hardened-controller record](validation/2026-11-hardened-controller.md) |
| Feature names, tabs and folders | Release `v1.12.0` names what the installer seeds after its feature, gives each feature a tab and each feature's playbooks a folder. A RHEL 9.8 controller installed from `v1.11.0` and one from `v1.6.1` were updated in place: the seeded objects renamed with their secrets and history kept, the tabs renamed, renumbered and added, the templates pointed at the new paths, and the jobs, the reader's own template on an earlier path and a browser walk passed afterwards. New installations on RHEL 9.8 and Ubuntu 24.04 passed the same jobs and walk. The update was not run on Azure or on an Ubuntu or hardened controller. | [Feature-names record](validation/2026-11-feature-names.md) |
| The controller at first boot, and the setup page | Release `v1.13.0` adds a cloud-init file that installs the controller at a new VM's first boot and a web page that fills it in and lists a reader's steps. The first boot was replayed on existing Ubuntu 24.04 and RHEL 9.8 machines, with the page's file as user data and as vendor data: the controller installed itself, the readiness check passed, the jobs and a browser walk passed afterwards, and a forgotten value, a refused address and an HTTPS step finished by a second run behaved as documented. The page passed a browser walk over HTTP, HTTPS and from a file. New VMs from cloud images ran it on Proxmox in [December](validation/2026-12-fleet-launch.md), and new RHEL 9.9 VMs on [Azure](validation/2026-12-azure.md). | [First-boot record](validation/2026-11-first-boot.md) |
| Updating a controller | Controllers installed from `v1.4.0` were updated in place: three guide files updated, the operator's own playbook and a committed `ansible.cfg` change kept across repeated updates, the new variable group, template and tabs added with every template setting intact; Ping, the vendor STIG audit and the local SCAP content audit then ran. Unsafe lab-folder states were refused with nothing changed, a fresh install seeded the tabs, and repeat updates changed nothing. | [Update record](validation/2026-09-update.md) |
| STIG lessons per system | A controller installed from `v1.6.1` was updated to one STIG tab per system and version: per-system audits scanned only their own hosts and skipped the others, an audit with no host of its system and an apply on the wrong system stopped with explanations, both DISA SCAP file templates scanned from their system folders, and an AlmaLinux apply with reboot matched the earlier record. `--remove-replaced` deleted the old templates and tab after a backup, kept a variable group holding the operator's values, and took the old templates' task history with them. A fresh install seeded the same tabs. | [Per-system STIG record](validation/2026-10-stig-per-system.md) |
| Reorganized chapters | Chapter 3b's exposure, STIG and repository-migration sections moved to [browser access](appendices/browser-access.md), [chapter 9](09-security-benchmarks.md#the-seeded-stig-templates) and [the Git migration appendix](appendices/git-migration.md) with their commands unchanged. The moves passed the offline checks. | This page |

Records from before the stage reorganization name pages by their former
chapter numbers: chapters 1 and 2 are now Stage 0 and the Proxmox page, 3 and
3b Stage 1 and the by-hand controller page, 4 the by-hand access page, and 13
the Azure page.

## Not established

- FIPS mode on AlmaLinux and Rocky Linux targets. RHEL 9.9, Oracle Linux 9.8 and
  Ubuntu Pro 24.04 targets ran in it on [Azure](validation/2026-12-azure.md), and a
  RHEL 9.8 controller, as the row above says. The vendor STIG sets the crypto policy
  `FIPS:STIG` with version 0.1.82 of the content and `FIPS` with 0.1.83. Oracle Linux's
  fixes set `FIPS` with 0.1.82 as well, and only they switch FIPS mode itself on.
- Chapter 9's manual CIS remediation (the packaged RHEL playbook and `usg fix`
  with a CIS profile), its reboot and after-scan. Vendor STIG remediation was
  applied only through `stig/apply.yml`.
- Repeated remediation until no further rule changes, as a run of its own. **STIG apply**
  makes two passes on Enterprise Linux now. In December two passes left 11 rules open on
  RHEL 9.9 and, before that change, a second one left 15 without an automatic fix on Rocky
  Linux 9.9.
- Fresh installations on Enterprise Linux releases other than 9.8 and, on
  AlmaLinux and RHEL, 9.9. The EL9 installer's 9.4 minimum is where `python3.12` and
  the `postgresql:16` stream first appear.
- `sudo` through a browser code for an administrator with Entra ID, in a directory
  that allows it. The test's directory did not.
- The Ubuntu manual path as a whole; it last ran on ansible-core 2.20.x. On
  2.21.4 the lessons ran
  against Ubuntu 24.04, and, in
  [Azure](validation/2026-09-azure.md) and
  [October's onboarding run](validation/2026-10-onboarding.md), against
  AlmaLinux 9.8, Rocky Linux 9.8 and pay-as-you-go RHEL 9.8.
- The STIG playbooks' exceptions file on Rocky Linux and Oracle Linux. It ran
  on RHEL and Ubuntu in [November](validation/2026-11-stig-content.md) and, the
  audit only, on AlmaLinux in [December](validation/2026-12-fleet-launch.md).
- An AlmaLinux or Rocky Linux controller hardened to the STIG, an Ubuntu controller in
  FIPS mode, and the CLI lessons and
  `expose-semaphore.sh` run later on a hardened controller. RHEL 9.8 and
  Ubuntu 24.04 ran in both orders and in a browser, RHEL also in FIPS mode;
  [the record](validation/2026-11-hardened-controller.md#not-established)
  lists what is open.
- Offsite backup copies and high availability.
- Delivery to real Slack, Microsoft Teams, Rocket.Chat, DingTalk, Gotify,
  Telegram or e-mail providers. Notifications were received by local test
  receivers.
- Terraform (the HashiCorp binary) and PowerShell task templates; OpenTofu and
  Terragrunt were tested instead.
- Clicking every UI form. The feature campaign drove Semaphore through its API
  and command line, with the same request bodies the UI sends; the chapters name
  the UI labels of 2.19.12.
- The manual ISO installation of
  [the Proxmox page](platform-proxmox.md#do-build-a-vm-from-an-iso), editing
  through VS Code Remote SSH in chapter 7, and the troubleshooting chapter's
  diagnostics as a separate exercise. The Azure page's own limits are in
  [its record](validation/2026-09-azure.md#not-established) and the
  [onboarding and STIG record](validation/2026-09-onboard-stig.md#not-established).

## Adding targets between jobs

On December 11, 2026, a RHEL 9.8 test controller installed from `v1.13.0`
ran the seeded **Ping** against itself, then against itself and an Ubuntu
24.04 guest added with `controller/add-target.sh --from-info`. The second
job reached both without a service restart. The same two guests exercised
the changes in this checkout after an in-place update.

| Test | Public v1.13.0 | With the changes |
| --- | --- | --- |
| Remove one OS group from `[lab:children]` and repeat the add | Reported the host as present. Ping reached only the other host. | The helper refused the disconnected target and left both files intact. Ping counted one host outside `lab`. |
| Add an unreachable entry alongside two healthy hosts | Ping stopped before either healthy host reported its OS. | Both reported their OS. The unreachable entry still failed the job. |
| Reference an undefined child group at the end of the file | Ansible warned and the job passed on the earlier entries. | Inventory parsing failed the job before any tasks ran. |

After the update, removing and re-adding each host in turn changed the Ping
count from two to one and back to two. Repeating an add kept a single entry.
The file owner, group, permissions and SELinux context survived each change.
A single `controller/onboard-target.sh --keep-password` run recognized the
existing RHEL host and added Ubuntu again. Both hosts passed Baseline preview,
Patch preview and Health report. The checks used the seeded local repository
and file inventory. They did not apply patches or exercise a remote Git
inventory.

### Preview and inventory controls

A second test on December 11, 2026 installed the public release again on
RHEL 9.8 and updated the seeded local controller.
The 25 Semaphore tasks included deliberate failures to check the
[selection and preview controls](inventory-checks.md).

- After a preview on one host, onboarding an Ubuntu 24.04 machine expanded
  Ping to both. Baseline and Patch each refused the changed selection before
  the first task. A single-host Ping Limit was detected on a repeat add.
  A real alias outside the lab failed Ping when it selected zero lab hosts.
- The helpers rejected retained address and port overrides without changing
  either file. Repeating mixed enrollment and cycling both OS groups preserved
  ownership, permissions and SELinux labels.
- A fresh preview and apply changed the banner and managed time service.
  Repeating the pair reported zero changes. A further apply without a new
  preview failed. Both banners and time services were checked independently.
- A two-host Patch preview and the no-reboot apply completed in serial
  batches, including the update to RHEL 9.9. Both boot IDs stayed the same.
  Ping reached both hosts afterwards. Health showed zero failed systemd units
  and two pending reboots. The test did not start either new kernel.

The offline tests also exercise concurrent changes, interrupted writes, a
failed second batch, filtered tasks, code changes and a missing callback.
The live test used Semaphore Community 2.19.12, Ansible Core 2.21.4 and
PostgreSQL 16. Recheck the callback on runtime upgrades and qualify each
separate runner, checkout and controller before enabling scheduled changes.

### Four targets and the new tabs

On December 11, 2026 a fresh AlmaLinux 9.8 controller on Proxmox ran 35
Semaphore tasks against two Ubuntu 24.04 and two AlmaLinux 9 VMs. Of these,
31 succeeded and four intentionally stopped before the first task. Three
used an earlier Baseline preview after adding hosts and one tried to reuse
a preview.

- The same **Ping** template with Limit `lab` reached one, two and then four
  targets as `onboard-target.sh` added them. Repeating the batch kept four.
  After removing one target, Ping reached three. Adding it back twice with
  `add-target.sh --from-info` restored four without a service restart.
- Baseline, Users and Webserver reported zero changes on their second run.
  Patch updated the four guests serially. **Reboot one target** then restarted
  only the selected Ubuntu guest. Health report still showed three reboots due.
- After a Semaphore restart, all 24 templates retained their settings.
  **Checks → Ping** reached all four from the browser. The AlmaLinux audit
  selected only the two AlmaLinux guests and generated separate reports.
  Each failed 264 policy checks against the vendor's V2R9 profile.
- A separate migration test on a RHEL 9.8 controller from `v1.13.0` verified
  the [tab organizer](task-tabs.md) in the UI. It preserved template IDs,
  credentials, inventory and task history. A second run made no changes.

## Repeat the offline checks

**Where: your development working copy.** These checks parse source and run
unit tests; they do not install the controller or connect to managed hosts.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/validate.py
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/ansible-galaxy collection install -r platforms/azure/requirements.yml
for playbook in playbooks/*.yml playbooks/{baseline,patching,operations,examples,stig}/*.yml playbooks/stig/*/*/*.yml onboard/existing/*.yml examples/semaphore/*.yml \
    platforms/azure/{network,controller,targets,power,remove}.yml; do
  .venv/bin/ansible-playbook -i inventories/lab.ini.example --syntax-check "$playbook"
done
ANSIBLE_INVENTORY="$PWD/inventories/lab.ini.example" .venv/bin/ansible-lint --offline playbooks/ examples/ onboard/ platforms/
for installer in controller/install-controller.sh controller/install-controller-el9.sh; do
  bash "$installer" | grep '^Plan:'
  bash "$installer" --plan >/dev/null
done
git diff --check "$(git hash-object -t tree /dev/null)"
```

The installer loop confirms that an installer run with no arguments prints its
plan. The last command compares every tracked file, including uncommitted
edits, with an empty tree, so it rejects whitespace errors and leftover
conflict markers anywhere in the repository.

The validator checks Python/Bash/YAML syntax, shell/data examples in Markdown,
local links and their heading anchors, and selected publication boundaries. It
reports rule names and file locations without echoing a detected credential. It
is deliberately conservative about real addresses, account identifiers and
private runtime files.

The unit tests cover unique locally generated secrets, refusing file
overwrite/symlinks, the Semaphore seeding plan (local repository, file
inventory, scoped templates, preview-only arguments, no key material), the
publication-boundary rules of `scripts/validate.py`, the readiness parsers in
`controller/check-controller.py`, and the contracts between the lesson playbooks
and the seeder: the accepted distributions and their STIG data streams, the
approval phrase, and the helper scripts the playbooks call. They also cover
XCCDF assessments containing repeated rules, multiple results, missing results
or scanner errors. A parsed assessment can contain failed controls; the parser
never turns successful parsing into a compliance claim.

GitHub Actions runs the same offline checks with read-only repository
permissions, pinned action revisions and no lab/cloud credentials. It
additionally resolves the pinned controller runtime from PyPI, without
installing it. It does not apply the installers, provision VMs or deploy
playbooks.

## Secret review before publishing

Inspect the exact staged files and their history. Run a maintained secret
scanner in addition to the repository's limited boundary checks. For example,
with a verified Gitleaks binary installed locally:

```bash
gitleaks dir . --redact --no-banner
gitleaks git . --redact --no-banner
git diff --cached --stat
git diff --cached
```

The initial publication was checked with Gitleaks and a separate private-detail
review. No scanner can prove the absence of every possible secret. Keep real
inventories, Vault files, generated configurations, job logs and database
backups in your own protected storage. `.gitignore` does not untrack a file or
remove it from previous commits.

## Your live acceptance checklist

1. The fresh controller installs, survives a reboot, and has only the intended
   loopback application/database listeners.
2. The private browser tunnel, login/logout and a real authenticated task work.
3. Both targets pass SSH/Python/sudo checks with strict host verification.
4. Each lesson has the expected preview, apply, immediate repeat and independent
   target checks. Verify reboot policy separately.
5. The wrong inventory/limit or invalid inputs fail before the relevant change.
6. An isolated restore recovers data and encrypted credentials sufficiently to
   run a real task against a disposable recovery target.

For the optional chapters, add each feature's own check: a schedule fires at
the time you expect and stops when disabled, an alert reaches your receiver, a
refused API token starts no task, and a runner task shows the runner's host.

Record versions, code refs, expected changes, actual outcomes and unresolved
limitations privately. Link only sanitized findings if you propose a public fix.
