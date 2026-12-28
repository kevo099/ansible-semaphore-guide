# 9. Optional CIS and DISA STIG practice

[Previous: operations](08-operations.md) · [Next: learning exercises](12-learning-path.md)

## Goal

Learn to select a specific security baseline, capture an honest assessment,
review remediation and verify the result after reboot.

Use separate disposable security-practice targets or restore the same clean
tools baseline between experiments. Leave the Ansible/Semaphore controller
available as a recovery and execution platform. The five starter lessons do
not apply CIS or STIG hardening.

Both seeded controllers ship the same vendor assessments as two shared
playbooks, [`stig/audit.yml`](../playbooks/stig/audit.yml) and
[`stig/apply.yml`](../playbooks/stig/apply.yml), with one audit and apply
playbook per operating system and version under
[`playbooks/stig/`](../playbooks/stig/) and one Semaphore tab for each; see
[the seeded STIG templates](#the-seeded-stig-templates) near the end of this
chapter. [The security baseline catalog](appendices/security-baselines.md)
compares STIG, CIS and the other common baselines and lists the profile IDs
these playbooks accept. Read the manual sections first so you know what those commands do.

## Choose the question you are testing

| Choice | What it means |
| --- | --- |
| CIS Level 1 | A baseline profile whose intended operational impact is generally lower than Level 2; still review its actual settings. |
| CIS Level 2 | Additional restrictions for environments able to support them. It needs explicit suitability testing. |
| DISA STIG | A separate security target with its own requirements, often relevant to defense environments. It is not simply “CIS Level 3.” |
| Published profile | The selected vendor profile without your own exclusions. Record any tailoring bundled by the vendor as well. |
| Locally tailored profile | A separately identified profile containing documented site settings or deviations. It is not an unchanged published benchmark. |

Choose the baseline required by the system owner and its use case. A CIS scan
of a STIG-hardened machine measures overlap between those states; it is not a
clean CIS remediation experiment. Benchmark version and operating-system
version matter, so record them with the results.

## Preparation and recovery

Before applying hardening:

1. Confirm the exact guest, OS, image, benchmark package and profile.
2. Preserve a clean tools baseline and an independent backup when required.
3. Verify console access, SSH host-key trust, the administrator's password and
   the automation account's password-backed sudo.
4. Read the profile's storage, bootloader, firewall, authentication, crypto,
   logging and external-service requirements.
5. Capture a before-scan, then review the planned remediation and its limits.

Hardening can change SSH algorithms, PAM, sudo, firewall access and boot
behavior. Passwordless or incomplete account setup can stop working after
remediation. A snapshot on the same storage is useful for an experiment, but
is not recovery from losing that storage.

## RHEL 9: native packages and Ansible content

**Where: a registered RHEL 9 security-practice target.** Use your own valid
subscription and keep registration details private.

```bash
sudo dnf install -y openscap-scanner scap-security-guide ansible-core rhc-worker-playbook
rpm -q openscap-scanner scap-security-guide ansible-core rhc-worker-playbook
oscap info /usr/share/xml/scap/ssg/content/ssg-rhel9-ds.xml
ls /usr/share/scap-security-guide/ansible/rhel9-playbook-*.yml
```

Find the exact desired profile in the installed content. For example,
`cis_server_l1` and `stig` may have corresponding packaged playbooks. Do not
substitute a different profile if your requested one is absent.

For a CIS Level 1 experiment, enter a root shell on that disposable target:

```bash
sudo -i
umask 077
benchmark_profile=cis_server_l1
benchmark_work=/var/log/benchmark-practice-cis
install -d -m 0700 "$benchmark_work" /var/tmp/ansible-benchmark
cd "$benchmark_work"
cp "/usr/share/scap-security-guide/ansible/rhel9-playbook-$benchmark_profile.yml" reviewed-playbook.yml
export ANSIBLE_COLLECTIONS_PATH=/usr/share/rhc-worker-playbook/ansible/collections/ansible_collections/
export ANSIBLE_REMOTE_TMP=/var/tmp/ansible-benchmark
ansible-playbook -i localhost, -c local --syntax-check reviewed-playbook.yml
sha256sum reviewed-playbook.yml /usr/share/xml/scap/ssg/content/ssg-rhel9-ds.xml
oscap xccdf eval --fetch-remote-resources \
  --profile xccdf_org.ssgproject.content_profile_cis_server_l1 \
  --results before.xml --report before.html \
  /usr/share/xml/scap/ssg/content/ssg-rhel9-ds.xml
```

Inspect the report and exit status. OpenSCAP commonly returns 2 when it found
noncompliant rules; distinguish those findings from scanner errors and missing
remote resources. The `--fetch-remote-resources` option requires access to the
content's referenced resources, so record and validate what was used.

Read the copied playbook, its variables and the vendor's prerequisites. Only
after review and recovery preparation, apply it:

```bash
ansible-playbook -i localhost, -c local reviewed-playbook.yml > apply.log 2>&1
```

Review the full result. Reboot the selected target as a separate controlled
step, verify console/SSH/sudo, and repeat the same scan into `after.xml` and
`after.html`. Reestablish shell variables and the collection/temp-directory
exports in a new session before repeating commands. Preserve the original
results rather than overwriting them.

RHEL System Roles are a separate body of reusable administration content;
installing them does not mean that an SSG benchmark has been applied. The
packaged SSG workflow and required collections are described in
[Red Hat's hardening guide](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html-single/security_hardening/index).

### A separate STIG experiment

Restore the clean tools baseline, then select the installed `stig` playbook
and its matching profile. Follow the vendor's FIPS, account and storage
requirements before applying changes. A post-install FIPS flag does not prove
that all keys were generated under the required conditions or that the entire
deployment is validated. See [Red Hat's FIPS-mode guidance](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/security_hardening/switching-rhel-to-fips-mode_security-hardening).

## Ubuntu: Canonical Ubuntu Security Guide

**Where: a separate Ubuntu security-practice target.** Attach Ubuntu Pro using
your own supported account workflow. Do not put a subscription token in a
playbook or command transcript. Enable and install the tool through its
supported channel:

```bash
sudo pro enable usg
sudo apt-get update
sudo apt-get install -y usg
usg --help
```

Inspect the actual installed packages and available content. Packaging and
profile aliases can differ between releases. On a 24.04 channel using the
`usg-benchmarks` layout, inspect its public benchmark metadata:

```bash
dpkg-query -W usg usg-benchmarks
cat /usr/share/usg-benchmarks/benchmarks.json
```

If that package/layout does not exist, use your release's supported package
inventory and documentation. Do not install a similarly named older benchmark
package just to satisfy the example. Canonical's documentation uses aliases
such as `cis_level1_server` and `disa_stig`; a versioned channel may expose
IDs such as `cis_level1_server-v1.0.0` or `stig-v1r1`. Select an ID actually
listed by your installed content and record the associated version.

On a channel listing the first versioned CIS ID and supporting the shown
output options, an assessment workflow is:

```bash
sudo -i
umask 077
usg_profile=cis_level1_server-v1.0.0
install -d -m 0700 /var/log/benchmark-practice-cis
cd /var/log/benchmark-practice-cis
usg audit "$usg_profile" --results-file before.xml --html-file before.html
usg generate-fix "$usg_profile" --output reviewed-fix.sh
bash -n reviewed-fix.sh
sha256sum reviewed-fix.sh
```

Read the generated content. `bash -n` checks syntax, not its operational safety.
If your installed CLI uses different output options, consult `usg audit --help`;
the standard audit also writes reports beneath `/var/lib/usg`.

After review, a recovery checkpoint and a deliberate hardening decision:

```bash
usg fix "$usg_profile"
```

Reboot the selected guest, check access and services, and audit again into
new output files. Keep CIS and STIG experiments separate. The STIG path also
needs the supported FIPS package stream and a usable administrative password;
follow [Canonical's STIG prerequisites](https://documentation.ubuntu.com/security/compliance/usg/disa-comply/).

For organization-specific values, generate and review a separate tailoring
file, then pass it explicitly to the audit/fix commands. Record exclusions and
who owns their decision. [Canonical's tailoring guide](https://documentation.ubuntu.com/security/compliance/usg/disa-customize/)
describes the mechanism; editing a tailoring file does not itself approve risk.
The seeded templates take such a file too; see
[leave out rules you have an accepted exception for](#leave-out-rules-you-have-an-accepted-exception-for).

## AlmaLinux and Rocky Linux: inspect their native content

AlmaLinux and Rocky Linux may package content that differs from the upstream
archive or from RHEL's package, even when a release label looks similar:

```bash
sudo dnf install -y openscap-scanner scap-security-guide
rpm -q openscap-scanner scap-security-guide
oscap info /usr/share/xml/scap/ssg/content/ssg-almalinux9-ds.xml
```

On Rocky Linux the data stream is `ssg-rl9-ds.xml`. Its `stig` profile is
titled for RHEL 9: it is the DISA RHEL 9 STIG as Rocky packages it, not a
separate Rocky STIG. On Oracle Linux it is `ssg-ol9-ds.xml`, with the DISA STIG
for Oracle Linux 9.

Start with an assessment of an available profile. Do not point an Alma, Rocky
or Oracle guest at RHEL's datastream to obtain a preferred label. If a generated vendor
fix behaves unexpectedly, preserve the evidence and investigate that exact
content. Do not mask reboot commands, disable SELinux or suppress a finding
simply to get a green task.

## Interpret results and preserve evidence

Keep these items privately for each run:

- OS and package versions; benchmark/profile IDs; any tailoring and its hash.
- Before XML/HTML, the reviewed remediation, its hash and execution log.
- Post-reboot XML/HTML and separate SSH/sudo/application checks.
- Failed rules, manual checks, scanner errors and unresolved prerequisites.

You can summarize a retained XCCDF result with the included read-only helper:

```bash
python3 scripts/summarize_xccdf.py /path/to/after.xml --findings /path/to/after-findings.csv
```

Besides the counts, its JSON names the content the scan measured (`content`,
with the STIG release the content states), counts the failing rules by severity
(`failed_by_category`: CAT I for `high`, CAT II for `medium`, CAT III for
`low`) and lists the CAT I rules that fail (`failed_cat_i`) and those the scan
did not decide (`undecided_cat_i_ids`).
`--findings` writes every rule that still needs a reader, with the outcome
`fail`, `error`, `unknown` or `notchecked`, to a CSV file, most severe first:
category, severity, outcome, STIG ID, rule ID, title and
[next step](#what-each-open-rule-needs-next). The STIG ID comes from the
content. RHEL's, AlmaLinux's, Oracle Linux's and Ubuntu's content name one for
nearly every rule, and DISA's own benchmarks for every rule; Rocky Linux's data
stream names none, so its rows carry the rule ID only. The STIG playbooks write
this file beside each fetched report, as `audit-findings.csv`,
`before-findings.csv` and `after-findings.csv`.

**A vendor's rating is not DISA's category.** The severity comes from the
content, and a vendor rates some rules differently. In the files kept from 13
November 2026, 12 of the 213 RHEL 9 rules that were open in both scans had
another category in DISA's file, and 8 of 47 on Ubuntu. One hardened RHEL
machine had two failing CAT I rules by the vendor's rating and four by DISA's.
The first column of the findings file is therefore headed `vendor_category`, and
`category` only after a scan with DISA's file. For a report, take the categories
from [a scan with DISA's file](#scan-with-a-local-scap-content-file), which
exists for RHEL 9, Oracle Linux 9 and Ubuntu 24.04, or from DISA's STIG itself.

If the XML contains multiple assessments, supply an exact `--result-id`.
The helper distinguishes result instances from unique rule IDs. One rule can
produce many checks, even with mixed outcomes, so dividing raw pass counts by
unique rules is misleading. `result_instances` and `unique_rule_ids` count
every rule-result in the XML, including the rules the profile did not select,
which OpenSCAP and USG report as `notselected`; `selected_result_instances` and
`selected_rule_ids` count only the selected ones. In the October test, the
RHEL 9.8 vendor audit selected 477 of its 1540 rules and Ubuntu's `disa_stig`
230. Compare outcome counts and selected totals between runs, never the raw
totals. The helper exits 1 for an XML without rule-results, and for one in
which every rule-result is `notselected`, as when a profile ID or tailoring
selects nothing.

Its exit code 0 means the selected XML parsed without error/unknown outcomes,
**not that every control passed**. Exit 2 flags error/unknown outcomes; exit 1
indicates invalid input or ambiguous selection. Read the counts and original
report. No compliance percentage is calculated.

After remediation, check `systemctl --failed` and the crypto policy before
trusting the host again. In the verification run, one vendor STIG pass with a
reboot left `sssd.service` failed on Ubuntu 24.04, because no SSSD domain was
configured. Its rule, `UBTU-24-100660`, stays open until SSSD has a domain of yours.
Without one, record an exception, and `sudo systemctl disable --now sssd` with
`sudo systemctl reset-failed sssd` keeps the Health report from naming it. The STIG enables `rngd.service`, which failed on a RHEL 9.8 VM with
no hardware entropy source and ran normally on Rocky Linux with a VirtIO RNG
device ([the Proxmox page](platform-proxmox.md#do-give-enterprise-linux-guests-a-virtio-rng)). RHEL and AlmaLinux switched to the
`FIPS:STIG` crypto policy and kept FIPS mode disabled, and AlmaLinux then
offered only RSA and ECDSA host keys. Rocky Linux also switched to `FIPS:STIG`;
its FIPS mode and host-key offer were not checked. On Ubuntu that run used the
profile `disa_stig`, an alias of `stig-v1r1`.

Record the content version with every result. The verification used SCAP
Security Guide 0.1.82 on RHEL 9.8 and Rocky Linux 9.8, 0.1.81 on AlmaLinux 9.8,
and the Ubuntu Security Guide profiles `cis_level1_server-v1.0.0` and
`stig-v1r1` on Ubuntu 24.04. Benchmarks move faster than packaged content: by
September 2026 CIS had published Ubuntu 24.04 v2.0.0 and RHEL 9 v3.0.0, and SCAP
Security Guide 0.1.82 aligned its Ubuntu 24.04 STIG profile to V1R5. Report a
result as, for example, "64 failing rules with USG `stig-v1r1`", not "STIG
compliant", and check `benchmarks.json` and the installed `scap-security-guide`
version before comparing results over time.

Every STIG run prints the release its content states, for example
`STIG release V2R10: profile 'DISA STIG for Red Hat Enterprise Linux 9' in
'Guide to the Secure Configuration of Red Hat Enterprise Linux 9' 0.1.83`.
Compare it with the release DISA lists for the system. The vendors' packages and
DISA's files of 25 December 2026 look like this. The comparison by STIG ID is
from 13 November, with version 0.1.82 of the SCAP Security Guide
([record](validation/2026-11-stig-content.md)):

| System | What the vendor's `stig` profile is | DISA's current STIG | Compared by STIG ID |
| --- | --- | --- | --- |
| RHEL 9 | SCAP Security Guide 0.1.83 states V2R10. Version 0.1.82 states V2R9. | V2R10, 445 rules | 0.1.82 has a rule for 439 of the 445. Of the six others, 0.1.83 adds the three that V2R10 brought, one of them CAT I (`RHEL-09-672055`). Of the 439, eight have no automated check, two only a script, and 37 no automatic fix. |
| AlmaLinux 9 | 0.1.82, titled "DISA STIG for AlmaLinux OS 9", states V2R9 | AlmaLinux OS 9 V1R8, 439 rules with `ALMA-09` IDs | The profile has RHEL's rules and names only `RHEL-09` IDs. It is the RHEL 9 STIG applied to AlmaLinux; DISA has no AlmaLinux V2R9. |
| Rocky Linux 9 | 0.1.83, titled for RHEL 9, states V2R10 | No Rocky Linux STIG was verified | The data stream names no STIG IDs, so its results list rules by rule ID. |
| Oracle Linux 9 | 0.1.82, titled "DISA STIG for Oracle Linux 9", states V1R6 | V1R7 | Names `OL09` IDs. Not compared rule by rule. |
| Ubuntu 24.04 | Ubuntu Security Guide 24.04.9 has V1R6 as `stig-v1r6`, and still V1R1 as `stig-v1r1` | V1R7, 195 rules | Not compared rule by rule. |

In December the scan and the fixes ran on RHEL 9.8 with both versions; Red Hat
built 0.1.83 on December 2. The two script checks need the package
`openscap-engine-sce`, which the STIG playbooks install since `v1.17.0`. One of them, for `RHEL-09-672020`, only runs
`update-crypto-policies --check`. DISA's file also wants the files in
`/etc/crypto-policies/back-ends` to be links and rates the rule CAT I, so the same
machine can pass the vendor's check and fail DISA's.

The vendor's profile automates more of the STIG than DISA's own SCAP benchmark,
which checks 393 of the 445 RHEL 9 rules, and it carries fixes, which DISA's
does not. It often follows DISA by one release or more, and on AlmaLinux and
Rocky Linux it is the RHEL STIG. Where an assessor names a release, scan with
DISA's file for that release as well and read the manual rules by hand.

A first remediation can install packages that make additional checks
applicable. A second scan can therefore expose failures that were previously
not applicable. On Enterprise Linux **STIG apply** runs the fixes twice for that reason.
Investigate the transition instead of assuming the host became less secure
merely because the raw fail count increased.

## The seeded STIG templates

Both seeded controllers, Ubuntu and Enterprise Linux
([Stage 1](stage-1-controller.md)), organize the STIG lessons per
operating system and version. Each supported system has its own playbook
folder, content folder and Semaphore tab:

| System | Playbooks in the lab folder | SCAP files you supply | Semaphore tab |
| --- | --- | --- | --- |
| RHEL 9 | `playbooks/stig/rhel/9/` | `content/rhel/9/` | **STIG · RHEL 9** |
| AlmaLinux 9 | `playbooks/stig/almalinux/9/` | `content/almalinux/9/` | **STIG · AlmaLinux 9** |
| Rocky Linux 9 | `playbooks/stig/rocky/9/` | `content/rocky/9/` | **STIG · Rocky Linux 9** |
| Oracle Linux 9 | `playbooks/stig/oracle/9/` | `content/oracle/9/` | **STIG · Oracle Linux 9** |
| Ubuntu 24.04 | `playbooks/stig/ubuntu/24.04/` | `content/ubuntu/24.04/` | **STIG · Ubuntu 24.04** |

Each playbook folder holds `audit.yml` and `apply.yml`. They are short
wrappers that name their system and run the shared `playbooks/stig/audit.yml`
and `playbooks/stig/apply.yml`, so a fix to the shared playbooks reaches every
system. Semaphore tabs cannot be nested, so each system and version gets one
flat tab. Ansible tells the systems apart by the facts it gathers, the
distribution and its major version, or the full version on Ubuntu; your
inventory groups stay `ubuntu` and `enterprise_linux`, and one host can only
match one system.

Every tab holds three templates, named after its system, for example
**RHEL 9 · STIG audit**. The RHEL 9, Oracle Linux 9 and Ubuntu 24.04 tabs add a
fourth for DISA's own benchmark, because DISA publishes SCAP content for those
three systems only. The templates wrap the operating-system vendor's own STIG
tooling and content that this chapter walks through by hand: the packaged SCAP
Security Guide `stig` profile on RHEL, AlmaLinux, Rocky Linux and Oracle Linux,
and on Ubuntu the STIG release that the Ubuntu Security Guide lists as its
latest. The guide adds no rules of its own.

**On Ubuntu** the name `disa_stig` stays with STIG V1R1 when Canonical adds a
newer release, as version 24.04.9 of the tool did with V1R6. The templates
therefore ask `usg` for its latest release; before `v1.17.0` they used that name.
To stay with one release, set `stig_usg_profile`, for example to `stig-v1r1`, in
a variable group.

**On Enterprise Linux** two things differ from the hand-run commands above.
First, the scans omit `--fetch-remote-resources`. AlmaLinux's and Oracle Linux's
content check `security_patches_up_to_date` with a feed of the vendor's, so that
rule reports `notchecked`. To fetch the feed, set
`stig_fetch_remote_resources` to `true` in a variable group, or pass
`-e '{"stig_fetch_remote_resources": true}'` from the CLI; the target then needs
access to it. RHEL 9's and Rocky Linux's content have no check for the rule, so
the setting changes nothing there: assess it by hand, for example from **Patch
preview**. Second, the remediation is `oscap xccdf eval --remediate` with the
data stream's own fixes, not the packaged Ansible playbook applied on RHEL
above.

- **STIG audit** runs on the system's inventory group, `enterprise_linux` or
  `ubuntu`, or on the machines you enter in **Limit** instead, and skips the hosts
  that run another system; the log names each skipped host and its system. On the hosts it keeps, it installs the
  scanner where missing, runs the assessment, keeps the XML and HTML on the
  target under `/var/log/stig-scans/STAMP/`, fetches them to the
  controller under `stig-reports/<system>/<version>/STAMP/HOST/` in the home of
  the account that runs the playbook, for example
  `/var/lib/semaphore/stig-reports/rhel/9/` for a Semaphore run and
  `~/stig-reports/rhel/9/` for your own CLI run, and prints outcome counts.
  `STAMP` is the controller's UTC time when the run started, such as
  `20261019T061020Z`; every host of one run shares it, and so do an apply's
  before and after reports. If no host in the group runs that system, the run
  stops, says which systems the hosts run and names the hosts it could not
  look at. It changes no policy. On Oracle Linux it can install one more package,
  `kernel` or `kernel-uek` in the version of the running kernel: Oracle's
  content looks for that name, and Oracle's cloud image has only the `-core`
  part. When the repository no longer has that version, patch and restart the
  machine first. On Ubuntu it installs
  Canonical's `usg` where the machine is attached to Ubuntu Pro. A machine that is not
  attached fails with an explanation while the other hosts' scans still complete.
- **STIG apply (approval required)** scans, applies the vendor remediation with
  `oscap --remediate`, twice, or with `usg fix`, and scans again; **STIG apply, allow
  required reboot** also reboots before the second scan. Each changes exactly
  one target per run: its Run dialog asks for that host in **Limit**, for
  example `lab-alma` on the AlmaLinux 9 tab, and for confirmation that a
  recovery point for it exists. A run selecting more than one host is refused
  before any connection, and a host that runs another system is refused before
  anything changes, with the name of the template to use instead. When that
  one target is the controller the run comes from, the fixes are applied and
  the reboot is left alone, because it would stop the run before the second
  scan; the last message says so. Restart the controller from its own
  terminal with `sudo systemctl reboot` when no task is running, then run the
  audit. On an Ubuntu controller the fixes also run without `needrestart`,
  which would restart Semaphore after a library update and end the run
  halfway; the restart of the controller covers those services. From the CLI
  the same gates are `--limit lab-alma` and `-e '{"stig_confirm": true}'`, plus
  `--ask-vault-pass` if you chose the Vault option for sudo passwords.
- **STIG audit, DISA SCAP file** (RHEL 9, Oracle Linux 9 and Ubuntu 24.04) scans
  with DISA's benchmark file, which you place in the system's `content/` folder,
  using the profile in the **DISA SCAP file ·** variable group of that system;
  see [scan with a local SCAP content file](#scan-with-a-local-scap-content-file).

[The runbook](runbooks.md#harden-machines-with-the-vendors-stig) has the whole day in one
list, from the patches to the check at the end.

**Before the first apply on a machine, run the audit.** Its last lines name what the
fixes would take from each machine, with the commands that prevent it:

```text
lab-alma: 264 rules fail, 10 of them CAT I. BEFORE STIG APPLY do this on it; the apply refuses until then
1. The fixes switch off every sudo rule without a password, here in ...
2. The fixes start a firewall that lets in SSH and closes every other port, ...
Good to know: ...
```

Do the numbered points on the machine and run the audit again with its name in
**Limit**. When it says `Nothing has to be done before STIG apply`, take the recovery
point and start the apply. The apply looks for the same things after its own first scan
and refuses before the first fix while a point is left. These are what it looks for:

- **`sudo`.** The fixes comment out every rule without a password, such as the one a
  cloud image gives its administrator. Give a local administrator a password that you
  know, for example the account the machine was made with. On Enterprise Linux also
  put it in the group `wheel`, whose rule stays. On Ubuntu it is in the group `sudo`
  already. You can do this in a session with Entra ID as well, while its `sudo` still
  asks for nothing:

  ```bash
  sudo passwd LOCAL_ADMIN
  sudo usermod -aG wheel LOCAL_ADMIN   # Enterprise Linux only
  ```

  Then try it, because afterwards this is the way to `sudo`, also for administrators who
  sign in with Entra ID: `su - LOCAL_ADMIN`, the password, and there `sudo -v`.

- **The password of `svc_ansible`** would end within a week:
  [passwords get a last day](#passwords-get-a-last-day).
- **An application.** On Enterprise Linux the fixes close its ports and can keep
  it from starting: [prepare both first](#a-machine-that-serves-an-application).
- **Disks.** On Enterprise Linux give every mounted disk a line of its own in
  `/etc/fstab`, with a lasting name such as `UUID=` and the option `nofail`. For a
  disk without one the fixes write a line with the name its device has that day.
  On a test machine that name was gone at the next start, which then waited for it
  without end.
- **Network shares.** On Enterprise Linux the fixes remove the NFS client, and a machine
  that mounts an NFS share would start without it. To keep the share, leave the rules
  `package_nfs-utils_removed` and `package_gssproxy_removed` out with
  [an exceptions file](#leave-out-rules-you-have-an-accepted-exception-for): the first
  package needs the second.
- **Room for the audit log,** on Enterprise Linux: less than 85 % of its file system
  in use. [A full one](#the-audit-log-needs-room) stops the machine afterwards.

And these it only names, as good to know:

- **Entra ID login,** or another product that changes logins:
  [read this first](#machines-whose-pam-files-another-product-changed).
- **SSH.** On Enterprise Linux an Ed25519 key is refused afterwards. Make sure that you
  can log in with an RSA key or with Entra ID.
- **Packages that the fixes remove,** such as `tuned`, `vsftpd` or `tftp-server`.
- **FIPS mode,** which the fixes switch on for Oracle Linux. On an Azure VM Run
  Command [needs a setting first](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets).

Afterwards a terminal on RHEL and AlmaLinux closes ten minutes after your last key press,
also while a command is running in it, and the command ends with it: run long work as a
job. The fixes also add `0.us.pool.ntp.mil`, a time server of the US military, to
`chrony`'s configuration. An Azure VM still takes its time from the host; elsewhere add a
time server of your own.

If your administrator has lost `sudo` already, `svc_ansible` still has it. Run the
command from the controller in
[the runbook](runbooks.md#every-job-on-a-hardened-machine-fails-the-password-has-expired)
twice, with `sudo passwd ADMIN` and, on Enterprise Linux, with
`sudo usermod -aG wheel ADMIN` at its end.

**What else stops an apply before the first fix.** The message says what to do:

- The scan skipped more than half of its rules as not applicable. Such a scan is
  no result: what is left looks like a nearly clean machine. An audit ends with
  the same warning in capital letters. Rules that only wait for a package do not
  count, such as the ones for `auditd` on Ubuntu, which the fixes install.
- [The exceptions file](#leave-out-rules-you-have-an-accepted-exception-for)
  names a rule that the content does not have.
- The scan could not be summarized, for example because the lab folder has an
  older `scripts/summarize_xccdf.py` of yours.

Right above the first fix the log says what is true if the run stops after that
line: some or all of the fixes are applied, and there is no second scan.
Ansible's own error does not say so.

From the CLI, run the playbook of the system you mean, for example
`ansible-playbook playbooks/stig/rhel/9/audit.yml --limit enterprise_linux -K`.
`-K` sends the one password you type to every host that the run uses sudo on,
so when your targets have different sudo passwords, limit the run to one host,
such as `--limit lab-rhel`, or use the Vault option, which gives each host its
own. Hosts of another system are skipped or refused before Ansible uses sudo
on them, so their passwords are never tried.
The shared `playbooks/stig/audit.yml` audits every supported system in its limit
at once: each host with its own vendor's content, its system's exceptions file
and its system's report folder, exactly as the per-system playbook would.
`playbooks/stig/apply.yml` does the same for the one host you name. The STIG
templates for [machines in Prod](inventory-environments.md#run-jobs-on-prod) run these two.

**One audit for the whole lab.** Copy a **STIG audit** template in the UI, and in the copy set
the playbook to `playbooks/stig/audit.yml` and the **Limit** to `lab`. It ends with a list
like this one, and a schedule on it shows what changes from week to week:

```text
web01: Ubuntu 24.04, 9 rules fail, 3 of them CAT I; since 20261227T214448Z 0 opened, 0 closed
app01: RHEL 9, 13 rules fail, 3 of them CAT I; since 20261227T212943Z 2 opened, 0 closed
db01: Oracle Linux 9, 267 rules fail, 16 of them CAT I; 1 to do before STIG apply
```

The STIG templates refuse Dry Run because the scanner does not run in check
mode.

**Check:** after an audit, the task log shows for each host how many rules fail, pass,
do not apply and were not checked. Below come the STIG release and content the scan
measured, with any exceptions file; the failing rules by the vendor's rating, with the CAT I rules
that fail or were not decided and the path of the findings file; what the open
rules need next; where the reports are: on the target, and under the
controller home of the service or of your account, depending on where you ran
it. Then comes one short block for each machine: how many rules fail there, and what has
to be done before an apply. The last lines are the overview, one for each machine, also
with what opened and closed since the scan before. The findings file, `audit-findings.csv` beside
`audit.xml`, lists every failing, unchecked or errored rule, and `audit-summary.json` has
everything the summary counts. Only the `semaphore` account and root
can read the service's home. To read a run's HTML reports in your browser, pack them on
the controller, with the stamp the log names, and fetch the file from your workstation.
The large XML files stay on the controller as evidence:

```bash
sudo sh -c 'cd /var/lib/semaphore/stig-reports && tar --exclude="*.xml" -czf - */*/STAMP' > ~/stig-STAMP.tar.gz
```

```bash
scp ADMIN@CONTROLLER_ADDRESS:stig-STAMP.tar.gz . && tar -xzf stig-STAMP.tar.gz
```

After a scan with errors or unknown outcomes a warning says that it is incomplete. See
[chapter 11](11-troubleshooting.md#benchmark-result-surprises) before comparing its counts.

**Old reports stay until you delete them.** One scan of a RHEL or AlmaLinux
machine is about 28 MB, one of Ubuntu 11 MB, on the target and again on the
controller. An apply keeps two scans and, on Enterprise Linux, a record of each of its
two passes of the fixes: four times the size of one scan. Copy what you need as evidence
first. The
first command lists the runs on the controller that are older than your
retention, here 180 days, the second those on a target. To delete them, end the
command with `-exec rm -rf {} +` instead of `-print`:

```bash
sudo find /var/lib/semaphore/stig-reports -type d -name '20*Z' -mtime +180 -prune -print
sudo find /var/log/stig-scans -type d -name '20*Z' -mtime +180 -prune -print
```

**Concept:** vendor remediation is not gentle. It commonly removes
passwordless sudo, tightens SSH and changes kernel parameters, and a first
pass often leaves failing rules that need a reboot or a manual decision. On
Enterprise Linux it sets a crypto policy: `FIPS:STIG` with version 0.1.82 of the
content on RHEL and AlmaLinux, `FIPS` with version 0.1.83 and on Oracle Linux. In
the verification run an AlmaLinux target then offered only RSA and ECDSA host keys
and refused Ed25519 user keys, including an administrator's everyday Ed25519
key. Neither policy allows Ed25519, so expect the same on the others, although
their host-key offer was not checked. The guide's RSA host-key pin and RSA 4096
automation key keep working. The policy alone does not enable FIPS mode; see
the interpretation section above before treating a host as FIPS. Run it first
on a machine you can lose, and always with console access and a recovery point.

### Passwords get a last day

On Enterprise Linux the fixes give every password that is already set a maximum
age, counted from the day it was set: 60 days with version 0.1.82 of the package
`scap-security-guide`, 180 with version 0.1.83. The password of `svc_ansible` is
one of them. After its last day SSH refuses the account's key as well, with
`Password change required but no TTY available`, and every job fails for that
machine. A job right after the end can still pass, over a connection that is
open. On AlmaLinux 9.9 the fixes ended a password that was 75 days old, and the
run could not even restart the machine any more.

**STIG audit** and **STIG apply** therefore take the limit from their scan and read how
old the passwords on the machine are, never a hash. When the one they log in with is
within 7 days of the limit, the apply refuses, and both name the job that renews it.
Other local accounts
in the same position, such as your own, are only named: each has to type its
current password at its next login and choose a new one. The last message of an
apply says until which day the password of `svc_ansible` lasts.

**Renew it before that day:** run **Baseline → Set the sudo password**, for a machine in
Prod **Prod · Set the sudo password**, and
[type the present password again](08-operations.md#set-or-renew-the-sudo-password). That
needs no administrator on the machine, and no change in Semaphore. The Health report
names the day 14 days ahead. [The runbooks](runbooks.md#every-job-on-a-hardened-machine-fails-the-password-has-expired)
have the ways that are left once a password has ended. If you have an accepted
exception for the rule, `accounts_password_set_max_life_existing`,
[leave it out](#leave-out-rules-you-have-an-accepted-exception-for): the fixes
then leave existing passwords alone, and this check does not stop the run.
Ubuntu's STIG does not select the rule, neither in V1R1 nor in V1R6.

### The audit log needs room

On a hardened Enterprise Linux machine, never let the file system with
`/var/log/audit` fill up. When 5 % are left, the audit service takes the machine to
single-user mode within seconds. SSH and every job stop, the console says that the
root account is locked, and a restart ends the same way. Only the recovery point
helped in the test. The **Health report** warns from 90 % on, and **STIG apply**
does not start above 85 %.

### A machine that serves an application

On Enterprise Linux the fixes start two services that cut an application off,
while its own service keeps running:

- **`firewalld`** lets in SSH and Cockpit and closes every other port.
- **`fapolicyd`** stops every program and script that no package installed, such as
  your own application in `/opt`, unless root runs it. One that started before
  `fapolicyd` keeps running, and fails at its next restart.

Where `/home` and `/tmp` are file systems of their own, as in Azure's RHEL image, the
fixes also let no program start there any more, trusted or not. Move one below
`/home` to `/opt` first, and give one that unpacks itself into `/tmp` another folder.

On a test machine with nginx and two programs in `/opt`, no other machine reached
any of the three after an apply, and both programs in `/opt` failed when they were
restarted. Prepared as below, all three stayed reachable through the apply and
restarts. **STIG audit** therefore names each port that other machines reach while no
`firewalld` runs, and each running service with a file that no package installed.
**STIG apply** refuses until both are prepared.

**Where: the machine, as its administrator, before the first apply.** See what is
affected:

```bash
sudo ss -Htlnp | grep -vE '127\.0\.0\.|\[::1\]'
systemctl show '*.service' --property=ExecStart --value | grep -oE '(/opt|/srv|/usr/local|/home)/[^ ;]+' | sort -u
```

1. Start the firewall yourself, with the ports that must stay open, here 80 and
   8080. Leave out a port that should close:

   ```bash
   sudo dnf install -y firewalld
   sudo firewall-offline-cmd --add-port=80/tcp --add-port=8080/tcp
   sudo systemctl enable --now firewalld
   ```

   Where `firewalld` runs already, the fixes leave its open ports as they are.

2. Trust each folder with programs of your own, here `/opt/shop`:

   ```bash
   sudo dnf install -y fapolicyd
   sudo fapolicyd-cli --file add /opt/shop/ --trust-file shop
   ```

3. Check the application from another machine. Then run **STIG apply**, and check
   it again after a restart of its service.

`fapolicyd` goes by the path of each file it noted. When a new version of the
application brings new programs or scripts, note the folder again, or they fail
with `Operation not permitted`:

```bash
sudo fapolicyd-cli --file add /opt/shop/ --trust-file shop
sudo fapolicyd-cli --update
```

**On a machine that is hardened already** and lost its application, note its folder
with those two commands, and open the port in the running firewall:

```bash
sudo firewall-cmd --permanent --add-port=80/tcp
sudo firewall-cmd --reload
```

`sudo ausearch -m fanotify -ts recent` lists what `fapolicyd` stopped. The check
before the fixes does not see UDP ports, containers' own programs, programs that a service
names without their full path, or scripts that `cron` or a timer starts. Ubuntu's STIG asks for an active `ufw` as well, but its
fixes do not start it: when you do, allow SSH and the application's ports first.

### What each open rule needs next

After the counts, the log groups the open rules by what each one needs, and the
column `next_step` of the findings file says it for every rule. It comes from
the scans alone: whether the content has a fix, what the scan before the fixes
said, and what `oscap` recorded while it ran them. After an apply, go through
the groups in this order:

1. **The fix refused**, because `authselect` does not manage the PAM files.
   [The next section](#machines-whose-pam-files-another-product-changed) shows
   the way.
2. **Its fix may not have run,** because the rule passed or did not apply when its turn
   came. Run **STIG apply** once more.
3. **The fix ran and the rule still fails.** Read what it said in
   `remediate.html`, for the second pass in `remediate-again.html`, on Ubuntu in
   `remediate.log`. They are beside `before.html` and `after.html` on the controller.
4. **No automatic fix.** Change it by hand as the HTML report describes, or
   [record an exception](#leave-out-rules-you-have-an-accepted-exception-for). On
   Enterprise Linux the rule about authorized local accounts, `RHEL-09-411095`,
   stays open on every machine of this guide: the content's list has neither
   `svc_ansible` nor your own account. An exceptions file can set that list, the
   value `var_accounts_authorized_local_users_regex`.
5. **Not checked.** Assess it by hand.

The last message of an apply says how many rules failed before and after it, and whether
a second one would close more.

### What the content leaves to you

What stays open in CAT I is the same on every machine of a system. The vendors'
content has no fix for it, because each rule needs something only you have: a
password, or the decision to run in FIPS mode. The guide has a setting for the
second, and STIG apply names it in its last message while its rule fails.

- **FIPS mode,** except on Oracle Linux, whose fixes switch it on. Put
  `"stig_fips_mode": true` in the
  [variable group](settings.md#do-change-a-value-with-a-variable-group) of the
  apply template. For the seeded templates that is **Allow required reboot**:

  ```json
  {
    "allow_reboot": true,
    "stig_fips_mode": true
  }
  ```

  STIG apply then switches FIPS mode on with the vendor's own tool, after the
  fixes: `fips-mode-setup --enable` on Enterprise Linux, `pro enable fips-updates`
  on Ubuntu Pro. The job's one restart starts the machine in FIPS mode. On a
  machine that is hardened already, run the apply once more with the setting.
- **The boot loader's password,** on Enterprise Linux its administrator name as
  well. The guide has no job for it. Set them with the vendor's tools, or record
  [one exception](#leave-out-rules-you-have-an-accepted-exception-for) for all
  machines whose console only administrators reach. The vendor's
  `grub2-setpassword` asks at a terminal: started from a job, it ends with code 1
  and writes nothing.
- **Disk encryption,** on Enterprise Linux. Oracle's content counts it as failing, the
  others leave it undecided. Record how the disks are encrypted, for example by the
  cloud.

Know this before you set `stig_fips_mode`:

- **The vendors want FIPS mode chosen when a machine is installed.** Red Hat
  [describes the later switch](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/security_hardening/switching-rhel-to-fips-mode_security-hardening)
  and does not call its result validated: keys that exist already were made
  without the validated modules. The STIG's check passes all the same. Ask
  whoever accepts your reports which of the two they need.
- **An application that uses an algorithm FIPS does not allow stops working.**
  Try it on a Lab machine that runs the application.
- **On Ubuntu it cannot be undone:** `pro` says so before it installs the FIPS
  kernel and libraries, which takes some minutes.
- **On an Azure VM**
  [make the setting for Run Command first](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets).

Two more things make the vendor's fixes take, and the apply does both by itself:

- **A second pass on Enterprise Linux,** which gets the rules that a package of
  the first pass brought with it.
- **Fresh package lists on Ubuntu.** The fixes install packages. With lists older
  than the archive's last update, `apt` asks for versions that are gone, gets
  `404 Not Found` and installs nothing, and `usg` goes on without a word. On such
  a machine the audit service, chrony and four more packages were missing after
  the fixes, and the scan said that 99 rules did not apply. With fresh lists it
  said so of 8.

In December 2026, with the setting, one apply with a restart left these open:

| System | Failing before | Still in CAT I | Still open below CAT I |
| --- | --- | --- | --- |
| AlmaLinux 9.9 | 262 | The boot loader's two rules | 13: six separate file systems, the time server, authorized accounts, user namespaces, the SELinux context for `sudo`, certificates, and two SSH MAC lists |
| Oracle Linux 9.8 | 258 | The boot loader's two rules and disk encryption | 14: six separate file systems, the time server and `chrony-wait`, authorized accounts, user namespaces, the SELinux context for `sudo`, mail for root, and two rules that fail for no fault of the machine: AIDE and password hashes |
| Ubuntu Pro 24.04 | 63 | The boot loader's rule | 8: the firewall, the time server, smart cards, log file modes, a log server |

On the AlmaLinux and Ubuntu machines the boot loader had a password by the time
the setting ran, so their own scans passed its rules, and Ubuntu's 63 are counted
without it. Where it has none the rules fail, as they did on Oracle Linux here.
[The record](validation/2026-12-open-rules.md#what-one-apply-left-open) has each
run.

None of the vendors has a fix for these, and no job of the guide touches them:

| Open rule | What it needs |
| --- | --- |
| Separate file systems for `/home`, `/tmp`, `/var`, `/var/log`, `/var/log/audit`, `/var/tmp` (`RHEL-09-231010` to `231035`, `OL09-00-000002` to `000007`) | Decided when the machine is built. Azure's RHEL image has the first three. Build the others into your image, or record an exception. |
| Only authorized local accounts (`RHEL-09-411095`, `OL09-00-002501`) | Your list, as the value `var_accounts_authorized_local_users_regex` of [an exceptions file](#leave-out-rules-you-have-an-accepted-exception-for). |
| No user namespaces (`RHEL-09-213105`, `OL09-00-002370`) | Not for a machine that runs containers. Elsewhere `user.max_user_namespaces = 0` in a file under `/etc/sysctl.d`. |
| The SELinux context for `sudo` (`RHEL-09-431016`, `OL09-00-000066`) | `TYPE=sysadm_t ROLE=sysadm_r` in your sudo rules. Try it with one account first: it changes what an administrator may do. |
| Certificates mapped to accounts (`RHEL-09-631015`, `OL09-00-000910`, `UBTU-24-400370`, `UBTU-24-100660`) | Only with smart cards. Without them, an exception. |
| A time server with `server` lines (`RHEL-09-252020`, `OL09-00-002323`, `UBTU-24-600160`) | Your time source in `/etc/chrony.conf`, on Ubuntu `/etc/chrony/chrony.conf`, in place of the image's `pool` lines. |
| Two name servers (`RHEL-09-252035`, `OL09-00-006003`) | A second DNS server. A cloud network hands out one. |
| The firewall on Ubuntu (`UBTU-24-100310`, `UBTU-24-600200`) | `sudo ufw limit OpenSSH`, `sudo ufw allow` for each port that an application serves, then `sudo ufw enable`. The content does not switch it on, because that would end SSH. |
| Log file modes on Ubuntu (`UBTU-24-700010`) | `apt` sets `/var/log/apt/history.log` to mode 644 again every time it runs, also for the Patch job. An exception. |
| Audit records on another machine (`UBTU-24-900950`) | Your log server. |
| Mail for root (`OL09-00-002405`) | The address of your administrators in `/etc/aliases`. |
| `chrony-wait` on Oracle Linux (`OL09-00-002321`) | The fixes close chrony's network port, and the unit still asks it over the network: a drop-in for `chrony-wait.service` whose `chronyc` has no `-h 127.0.0.1,::1`. |
| AIDE's database on Oracle Linux (`OL09-00-000300`) | Nothing: the database is built. Oracle Linux 9.8 has AIDE 0.19, whose settings file says `database_in`, and the content of December 2026 still looks for `database`. An exception until the content follows. |
| Password hashes on Oracle Linux (`OL09-00-001080`) | Nothing is wrong with a hash: root is locked as `!!*`, a form that the check does not know. `sudo usermod -p '!!' root` writes the same lock in a form it knows, and the rule passes. |

AlmaLinux 9.9, whose content is version 0.1.82, also fails the two rules about SSH's
MAC lists, `RHEL-09-255070` and `RHEL-09-255075`. RHEL 9.9 with 0.1.83 passes them.

On Azure, RHEL 9.9 with Entra ID login went from 258 failing rules to 11 before
the setting existed: the three CAT I rules above, three file systems and five
rows of this table. On RHEL 9.8 Red Hat's `fips-mode-setup --enable` was tried
by itself, and Red Hat's scanner then passed `RHEL-09-671010`.

## Machines whose PAM files another product changed

Some products write their own lines into `/etc/pam.d/system-auth` and
`password-auth`, the files that decide how a login is checked.
[Entra ID login for Linux](https://learn.microsoft.com/en-us/entra/identity/devices/howto-vm-sign-in-azure-ad-linux)
is one of them: on Enterprise Linux 9 Microsoft's package `aadsshlogin` adds
`pam_aad.so` to both, and puts `aad` first for `passwd` and `group` in
`/etc/nsswitch.conf`.

The STIG changes the same files, and the vendor's fixes do it with `authselect`
only. Where `authselect` does not manage the files as they are, those fixes
refuse, so that the product's lines survive. The run ends green all the same,
and the rules for account lockout and password quality stay open. On Rocky Linux
9.9 with Entra ID login 32 rules still failed after an apply, against 18 on the
same system without it. The 14 more had this one cause, and one of them, about
logins without a password, is rated CAT I.

**After the fixes, an administrator with Entra ID reaches `sudo` through the local
administrator:** sign in as before, type `su - LOCAL_ADMIN` and that account's password,
and use `sudo` there with the same password. In the test this worked on RHEL 9.9, Oracle
Linux 9.8 and Ubuntu Pro 24.04, in FIPS mode as well. On Enterprise Linux only members of
`wheel` may do that after the fixes; on Ubuntu it is whoever knows the password. So before
the first apply give a local administrator a password, as
[the audit's first point](#the-seeded-stig-templates) says.

Their own `sudo` asks for a sign-in in the browser from then on. Microsoft's package gives
administrators `sudo` without a password, in `/etc/sudoers.d/aad_admins`, and the STIG
allows no such rule, so the fixes comment it out. They stay in the group `wheel`, on
Ubuntu `admin`, whose rule remains. `sudo` then shows a code to enter at
`https://login.microsoft.com/device`, at every command on Enterprise Linux. Where your
directory blocks sign-in by code, nobody gets past that: security defaults do so in
directories made since July 2026, and the test's own directory refused it.

To keep the rule without
a password, you need
[an accepted exception](#leave-out-rules-you-have-an-accepted-exception-for) for
`sudo_remove_nopasswd`, on Ubuntu for that one and `sudo_require_authentication`, because
the fixes of both comment the rule out. It then keeps every such rule on that machine. The rest of this section is for Enterprise Linux only:
on Ubuntu Pro 24.04 the fixes and Entra ID login did not get in each other's way.

**How to recognize it.** **STIG audit** names such a machine in its last lines, as good
to know. After an apply the log says
`14 x the fix refused, because authselect does not manage this machine's PAM files`.
To look yourself, run this **on the machine**:

```bash
sudo authselect check
sudo rpm --verify pam
```

- The configuration is valid: nothing to do.
- `System was not configured with authselect.` and the second command prints
  nothing: nothing to do either. Cloud images of AlmaLinux and Rocky Linux 9.9
  are like that, and the fixes then choose a profile themselves.
- The same line, and the second command lists a file, or the configuration is no
  longer valid: the fixes will refuse.

**When no listed file is under `/etc/pam.d`,** there are no lines to keep. A changed
`/etc/security/limits.conf` is enough to make the fixes refuse, because the
package `pam` owns it too. Select the standard profile yourself, as the fixes do on
an unchanged machine: `sudo authselect select sssd --force`. It replaces
`/etc/nsswitch.conf` and five files in `/etc/pam.d` and saves the present ones
first.

**Otherwise** the way is a custom profile, `authselect`'s own means to keep local
lines: a copy of the standard profile that has the product's lines as well.
`authselect` then manages the files, and the fixes work.

**Do it on one machine first,** with a recovery point. A mistake in these files
can lock everybody out, so keep the console or a second root session open until
you have logged in anew. **Where: the machine, as its administrator.** Look at the
lines the product wrote, then make the profile. The line below is the one the
test used for Entra ID login; for another product, use its own lines.

```bash
grep -n aad /etc/pam.d/system-auth /etc/pam.d/password-auth /etc/nsswitch.conf
profile=/etc/authselect/custom/entra
aad='[success=done ignore=ignore default=die] pam_aad.so'
sudo authselect create-profile entra --base-on sssd &&
  sudo sed -i -e "0,/^auth .*pam_env.so/s//&\nauth        $aad/" \
    -e "0,/^account .*pam_unix.so/s//account     $aad\n&/" \
    "$profile/system-auth" "$profile/password-auth" &&
  sudo sed -i -E 's/^(passwd|group):( +)/\1:\2aad /' "$profile/nsswitch.conf"
sudo grep -nE 'aad|pam_env|pam_unix' "$profile/system-auth" "$profile/password-auth" "$profile/nsswitch.conf"
```

A second run changes nothing, because the profile exists then. The last command has to
show `pam_aad.so` in each of the first two files once under
`auth`, after `pam_env.so`, and once under `account`, before `pam_unix.so`, and
`aad` first in every `passwd` and `group` line of the third. Then select the
profile. `--force` is needed because `authselect` did not write the current files;
it saves them first. When `sudo authselect current` lists features, such as
`with-mkhomedir`, add them to the first command, or they are switched off.

```bash
sudo authselect select custom/entra --force
sudo authselect check
```

**Check:** the second command reports a valid configuration. In a new session,
log in and use `sudo` as your administrator, and run **Ping** and **Baseline
preview**. Then run **STIG apply**.

**What the test showed.** On RHEL 9.9 in Azure, with Microsoft's extension, 30 rules
were open after an apply without this profile, and 13 after a second one with it. A
machine prepared first had 14 open after one run. Real Entra ID accounts signed in
with `az ssh vm` each time, an administrator and an ordinary user, also in FIPS mode
and on a machine where they had never been before. An account without a role stayed out.

**Two rules open again when somebody signs in with Entra ID for the first time,** and the
next audit names them. The start files in the new home folder can be read by others,
`RHEL-09-232045`: `sudo sh -c 'chmod g-wx,o= /home/*/.bash*'` closes that for everybody. And
the folder's group is not in `/etc/group`, `RHEL-09-232250`, which needs
[an accepted exception](#leave-out-rules-you-have-an-accepted-exception-for).

**After an update of the product's package** run `sudo authselect check` again.
`aadsshlogin` points `/etc/pam.d/system-auth` and `password-auth` at files of its own
each time it is installed. Logins go on, and the next fixes would refuse. This puts
your profile back, with the features it had:

```bash
sudo authselect select $(sudo authselect current --raw) --force
sudo authselect check
```

**Go back** to the files as they were with `sudo authselect backup-list` and
`sudo authselect backup-restore NAME`. In the test the files were then as before,
and `sudo authselect check` found no valid configuration.

DISA's own Ansible role for RHEL 9 needs one more preparation on such a machine,
or SSH does not start again:
[move one block first](team-playbooks.md#machines-with-entra-id-login-move-one-block-first).

## Leave out rules you have an accepted exception for

Some rules cannot or should not be met on a given system: a separate `/tmp`
file system on a VM built without one, a boot loader password on a VM nobody
boots by hand, FIPS mode under an application that does not support it. An
audit then fails those rules on every run, and **STIG apply** tries to fix them
on every run. SCAP has a standard record for such decisions, an XCCDF
*tailoring file*: it defines a profile that extends the published one and
unselects the rules you name. The published content stays as it is, and the
file is the record of what was left out.

The STIG playbooks call it the exceptions file and take it in two ways:

- **By its place,** the content folder of the system: `content/rhel/9/tailoring.xml` for
  every RHEL 9 host, or `content/rhel/9/tailoring-NAME.xml` for the one host with that
  name in the inventory, which then uses only its own. This holds in every STIG job. The
  file is for the vendor's content, so the **DISA SCAP file** template does not use it.
- **By name.** `stig_tailoring_file`, a path in the lab folder or an absolute
  one, in a variable group or with `-e`. A named file is used by every STIG
  run, the DISA file scan included, and takes the place of the folder's file.

With an exceptions file:

- the audit and both scans of an apply use the file's profile, so the rules it
  leaves out report `notselected` instead of `fail`;
- **STIG apply** does not fix them;
- every run prints the file's name, its SHA-256, the profile it extends, the
  rules it leaves out and how many values it sets, and the release line ends
  with
  `with exceptions file tailoring.xml, which leaves out 2 rule(s) or group(s)`
  instead of `no exceptions file`. When the file also gives a value another
  number than the profile, or adds a rule, that line names it, for example
  `var_accounts_passwords_pam_faillock_deny is 100 instead of 3`.

The file is refused before anything is scanned or changed when it is not an
XCCDF tailoring file with exactly one profile, or when that profile extends
another profile than the one the run scans with. An exceptions file therefore
cannot replace the STIG with another baseline. On Ubuntu, `usg` takes the
profile from the file instead of a name, so the file must extend the STIG
profile, and it is refused when `stig_usg_profile` names anything but that
profile, such as `disa_stig` or `stig-v1r6`. The file also decides the STIG
release there: one made from `stig-v1r1` keeps the scan on V1R1. A file can also
change a rule without leaving it out, with a `refine-rule` that gives it
another role, severity or weight; the run names those rules as refined. A
file in the folder is as
strong as an option in a template: keep the lab folder writable only by the
people who may accept an exception, and commit the file so that its history
shows who changed it.

**An ID that matches no rule leaves nothing out.** A small typing error, such as
`usb_storage` for `usb-storage`, would let the fixes change the rule you meant to
keep. After the scan the log names such an ID. An audit goes on; **STIG apply**
refuses before the first fix. A new version of the vendor's content can also rename
or drop a rule; correct or remove its ID then. DISA's rule IDs carry a revision, so
a file for DISA's benchmark needs a check after each new release.

**Where: one target of the system, as its administrator.** Make the file with
the vendor's own tool on a machine that has the content. The rule IDs to leave
out are in the `rule_id` column of `audit-findings.csv`.

On RHEL, AlmaLinux, Rocky Linux and Oracle Linux, `autotailor` from
`openscap-utils` writes the file from the data stream, the profile it extends,
and the rules to unselect. Use the data stream of the system:
`ssg-rhel9-ds.xml`, `ssg-almalinux9-ds.xml`, `ssg-rl9-ds.xml` or
`ssg-ol9-ds.xml`.

```bash
sudo dnf install -y openscap-utils
autotailor --output tailoring.xml \
  --new-profile-id xccdf_org.ssgproject.content_profile_stig_site \
  --unselect xccdf_org.ssgproject.content_rule_partition_for_tmp \
  --unselect xccdf_org.ssgproject.content_rule_grub2_password \
  /usr/share/xml/scap/ssg/content/ssg-rhel9-ds.xml xccdf_org.ssgproject.content_profile_stig
```

On Ubuntu 24.04, `usg` writes a file that lists every rule of the profile, each
under a comment with its STIG ID, and the values the profile sets. Name the
STIG profile that `sudo usg list` shows, which is the latest one. `usg` runs
as root and the file is root's, so hand it to your account; then change
`selected="true"` to `selected="false"` on each rule to leave out, here the
session-lock package:

```bash
sudo usg generate-tailoring stig-v1r6 tailoring.xml
sudo chown "$USER": tailoring.xml
sed -i '/content_rule_vlock_installed"/s/selected="true"/selected="false"/' tailoring.xml
grep 'selected="false"' tailoring.xml
```

The last command prints one line for each rule the file leaves out.

**Where: the controller, as the lab folder's editor.** Bring the file to your
home folder on the controller, for example with
`scp ADMIN@ADDRESS:tailoring.xml ~/`. Copy it to the system's content folder,
readable by the `semaphore` group like DISA's benchmark, and check what the
playbooks will read from it:

```bash
cd /opt/ansible-lab
install -m 0640 ~/tailoring.xml content/rhel/9/tailoring.xml
python3 scripts/summarize_xccdf.py --tailoring content/rhel/9/tailoring.xml
```

For one machine only, name it `content/rhel/9/tailoring-NAME.xml`, and put the exceptions
that hold for every machine into it as well.

**Check:** the output names `profile_id`, the profile it `extends`, and under
`left_out` exactly the rules you chose. `values_set` counts the values the
file sets: none in a file from `autotailor` that only unselects rules, and
every value of the profile in a file from `usg`, changed or not. Run
**RHEL 9 · STIG audit**: the log names the exceptions file and its SHA-256
before the scan, and the summary's `notselected` count is higher by the rules
left out. In the test it rose from 1063 to 1065 on RHEL 9.8 and from 409 to
411 on Ubuntu 24.04, with two rules left out on each. To stop using the file,
remove it from the folder.

**Concept:** an exception is a decision someone owns, not a way to a shorter
list. Record for each rule who accepted it, why, and until when; the file
holds only the rule. A rule left out is not assessed at all, so review the
file whenever the content's release changes, and scan without it from time to
time to see what it hides.

## Scan with a local SCAP content file

The audit can also scan with a SCAP data stream file you supply instead of
the vendor's packaged content, for example DISA's own SCAP benchmark for a
newer STIG release. The file lives in the lab folder, so no repository or
download happens during the run. `stig/audit.yml` then uses OpenSCAP on
either family, installing `openscap-scanner` where it is missing, and the
results, summary and HTML report work as for the vendor scan.

**Where: the controller, as the lab folder's editor.** DISA publishes each
SCAP benchmark as a ZIP file that downloads without an account. Check
[DISA's download list](https://www.cyber.mil/stigs/downloads) for the current
release; the example uses the RHEL 9 benchmark V2R10, which DISA posted on
5 October 2026:

```bash
cd /opt/ansible-lab/content/rhel/9
curl -fLO https://dl.dod.cyber.mil/wp-content/uploads/stigs/zip/U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.zip
sha256sum U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.zip
python3 -m zipfile -e U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.zip .
chmod 0640 U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml
grep -o 'Profile id="[^"]*"' U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml
```

Record the checksum with your results. The seeded installers create
`content/` in the lab folder with one folder per system and version, and the
example works in `content/rhel/9/`, where the seeded RHEL 9 variable group
expects the file; for Oracle Linux 9 use `content/oracle/9/` and for Ubuntu 24.04
`content/ubuntu/24.04/`, each with its benchmark from
[the catalog](appendices/security-baselines.md). The file must
stay readable by the `semaphore` group, which `chmod 0640` keeps. DISA benchmarks list the profiles
`xccdf_mil.disa.stig_profile_MAC-1_Classified` through `MAC-3_Sensitive`,
plus `CAT_I_Only` and `Disable_Slow_Rules`. Choose the one your system owner
names; `MAC-1_Classified` selects the most checks.

**In Semaphore:** the variable group **DISA SCAP file · RHEL 9** already holds
the system's content folder and the profile of this example:

```json
{
  "stig_content_file": "content/rhel/9",
  "stig_content_profile": "xccdf_mil.disa.stig_profile_MAC-1_Classified"
}
```

`stig_content_file` may name a file or a folder. A folder stands for the one
file in it whose name ends in `_Benchmark.xml`, as DISA names its benchmarks,
so a newer DISA release needs no edit: replace the file in the folder. The
run's release line then shows which one it scanned with, for example
`STIG release V2R10 (Benchmark Date: 30 Sep 2026)`, and
`copied from U_RHEL_9_V2R10_STIG_SCAP_1-3_Benchmark.xml`. While the folder
holds no benchmark, or more than one, the run stops before scanning and says
which. A controller updated from an earlier release keeps the value its group
had, the path of the V2R9 file; that still works, and you can change it to the
folder.

Run **RHEL 9 · STIG audit, DISA SCAP file** from the **STIG · RHEL 9** tab. It
scans the RHEL 9 hosts in `enterprise_linux` and skips the hosts of other
systems, which the benchmark does not cover. For a profile your system
owner names, edit that value in the variable group;
**DISA SCAP file · Oracle Linux 9** and **DISA SCAP file · Ubuntu 24.04** work the
same way for their folders. From the CLI, run from the lab folder with your own
key and the targets' sudo password, as [chapter 5](05-cli-lessons.md) does,
and pass the same two variables:

```bash
cd /opt/ansible-lab
/opt/ansible-venv/bin/ansible-playbook playbooks/stig/rhel/9/audit.yml --limit lab-rhel \
  --private-key ~/.ssh/ansible_lab -K \
  -e '{"stig_content_file": "content/rhel/9", "stig_content_profile": "xccdf_mil.disa.stig_profile_MAC-1_Classified"}'
```

On a seeded controller that key must be authorized on the targets beside the
service key; [Stage 4](stage-4-add-target-first-job.md#do-add-the-target-with-add-targetsh)
shows how. With the Vault option for sudo passwords, use `--ask-vault-pass`
instead of `-K`.

A relative path is read from the lab folder; an absolute path works too. The
content is for audits only: `stig/apply.yml` refuses `stig_content_file`,
because DISA benchmarks carry checks but no fixes, and remediation always
uses the vendor's packaged content.

A benchmark checks that it runs on its own platform. In the test, DISA's RHEL 9
benchmark reported all 392 of its rules as not applicable on AlmaLinux 9.8,
which is why the DISA template of each system scans only that system's hosts;
scan AlmaLinux and Rocky Linux with their own packaged content. A scan like that
one now ends with the warning that it is no result. DISA content
and the vendor's `stig` profile also check different releases in different
ways, so their counts differ on the same machine. On targets the vendor STIG
had already hardened, the tests of September and November 2026 saw:

| Target | Content and profile | Pass | Fail | Not applicable |
| --- | --- | --- | --- | --- |
| RHEL 9.8 | DISA RHEL 9 V2R9, `MAC-1_Classified` | 340 | 27 | 25 |
| RHEL 9.8 | DISA RHEL 9 V2R10, `MAC-1_Classified` | 345 | 22 | 25 |
| AlmaLinux 9.8 | DISA RHEL 9 V2R9, `MAC-1_Classified` | 0 | 0 | 392 |
| Ubuntu 24.04 (Ubuntu Pro) | DISA Ubuntu 24.04 V1R5, `MAC-1_Classified` | 141 | 22 | 2 |
| Ubuntu 24.04 (Ubuntu Pro) | DISA Ubuntu 24.04 V1R6, `MAC-1_Classified` | 142 | 24 | 2 |

The November machines had four and two rules left unfixed by an exceptions
file. The V2R9 and V1R5 runs reported zero scanner errors. In the V2R10 run one
rule, `RHEL-09-653030`, ended `unknown` before and after the fixes, so the log
carried the warning that the scan is incomplete; read such a rule in the HTML
report. Before any fix, the same two machines failed 220 of V2R10's 393 rules
and 120 of V1R6's 168, and in December an Oracle Linux 9.8 machine failed 230 of
V1R5's 398.

**The Ubuntu benchmark is slow and needs memory.** It took almost nine minutes for
each scan on a VM with two processor cores; the RHEL one took 20 seconds. On a VM
with 1 GiB of memory the kernel ended it after 14 minutes, and the job says so.
Seven rules about library files and system commands are the cause,
`UBTU-24-300007` to `UBTU-24-300013`. DISA's own profile
`xccdf_mil.disa.stig_profile_Disable_Slow_Rules` leaves them out and took 17
seconds on the same VM. Check those seven by hand then.

The same variables select other content, such as a newer SCAP Security Guide
release's data stream or a CIS profile's;
[the security baseline catalog](appendices/security-baselines.md) lists the
profile IDs by platform.

## Harden the controller itself

The controller holds the automation key and the sudo password of every
target, so where the STIG applies, it applies to the controller first. This
section was run on a RHEL 9.8 controller with the vendor's `stig` profile, also
in FIPS mode, in November 2026
([record](validation/2026-11-hardened-controller.md)). The orders, the table
and the four rules below are for Enterprise Linux;
[an Ubuntu controller](#an-ubuntu-controller) has its own short list.

Both orders work:

- **Install first, harden later.**
  [Add the controller as a target](08-operations.md#patch-the-controller-as-a-target),
  run **RHEL 9 · STIG audit** with its inventory name in **Limit** and do
  [what its last lines say](#the-seeded-stig-templates), as before the first apply on any machine.
  Then run **RHEL 9 · STIG apply** with the same **Limit**. The fixes are applied and the
  reboot is left to you, as [the templates](#the-seeded-stig-templates)
  describe; restart it from its own terminal. Semaphore and its jobs keep
  running afterwards. Your own work as the administrator needs the two steps
  below.
- **Harden first, install later,** as on a hardened image. Clone the guide
  with `git clone --template=` and the address of Stage 1: on a hardened
  system Git may not copy one of its own sample hooks, and a plain
  `git clone` ends with `cannot copy ... fsmonitor-watchman.sample:
  Operation not permitted`. `git init` fails the same way and takes the same
  option, as for chapter 7's `git init --bare`. The installer then stops
  before it changes anything and prints the four rules below with your
  paths. Add them, load them and run the installer again. Until they are
  loaded your own account may not open the guide's Python files; read them
  with `sudo less`.

What the STIG sets, and what it means for this guide:

| The STIG sets | What you notice on the controller | What to do |
| --- | --- | --- |
| `fapolicyd`, which lets every account but root open and run only scripts and programs that a package installed | As the administrator, `git status` in the guide's folder or the lab folder lists scripts as modified, `git checkout` and `git pull` refuse, `update-controller.sh` reports a problem and changes nothing, and `python3 scripts/summarize_xccdf.py` and `/opt/ansible-venv/bin/ansible` end with `Operation not permitted`. Jobs in Semaphore keep running. | Add the four rules. |
| `umask 077` for every login | A playbook you create in the lab folder is `-rw-------`, and its template fails with `Permission denied`. The readiness check names such a file and the commands that open it. The guide's own tools set the modes of what they write. | Make the file readable by its group, or give the lab folder a default ACL once. |
| A sudo password at every command, and no `NOPASSWD` rule | The guide's tools ask more often. An administrator without a password or outside the group `wheel`, as on a controller made from a cloud image, cannot use `sudo` at all any more. | Before the apply, give your account both, as [above](#the-seeded-stig-templates). |
| The crypto policy `FIPS:STIG` or `FIPS` | Ed25519 keys are refused, your own too; the guide's RSA keys work, as [above](#the-seeded-stig-templates). | Before the apply, make sure that you can log in with an RSA key or a password. |
| Nothing for FIPS mode itself: the fixes leave `sudo fips-mode-setup --enable` and the restart to you | With it on, Semaphore, PostgreSQL, the HTTPS proxy, jobs and the update tools kept working. `ssh-keygen` no longer reads an Ed25519 key, so the one-command onboarding leaves that host key out of its list and says so. | On an Azure VM, [one setting of the VM first](platform-azure.md#optional-do-the-vendor-stig-lessons-on-azure-targets), or Run Command stops working. Elsewhere nothing. |
| A shell that closes after ten idle minutes, and a login banner | An idle terminal ends. On RHEL so does one in which a command is still running, ten minutes after your last key press, and the command ends with it. | Start long runs, such as a STIG apply, from Semaphore: its jobs are not affected. |
| [A last day](#passwords-get-a-last-day) for every password already set | After it, your own account has to choose a new password at its next login. The `semaphore` account has none. | Know your current one. |

**Where: the controller, as its administrator.** The four `fapolicyd` rules
name Semaphore's binary, the Ansible runtime, the lab folder and the guide's
folder. The file's number matters: the runtime holds shared libraries, so its
rule has to come before `fapolicyd`'s own rules for those, which start at 40.

```bash
guide=$(realpath ~/ansible-semaphore-guide)
sudo install -o root -g fapolicyd -m 0644 /dev/stdin /etc/fapolicyd/rules.d/35-ansible-semaphore-guide.rules <<RULES
allow perm=any all : path=/usr/local/bin/semaphore
allow perm=any all : dir=/opt/ansible-venv/
allow perm=open all : dir=/opt/ansible-lab/ ftype=%languages
allow perm=open all : dir=$guide/ ftype=%languages
RULES
sudo fagenrules --load
```

`fapolicyd` compares the path that a symbolic link leads to, which is why
`realpath` names the guide's folder; write a lab folder elsewhere than
`/opt/ansible-lab` the same way. A rule cannot name a path with a space in it
as these lines are written, and the installer refuses such a folder.

`fapolicyd` takes a few seconds to load them. The first two lines allow what
the installer put there, which no package owns; only root can write to either
path. The last two let you and Git read the scripts in the two folders, which
also lets an interpreter run them; only you can write there. A rule allows
whatever is at its path, so keep those owners as they are. `fapolicyd`'s trust
files, with `fapolicyd-cli --file add`, are the other standard way and worked
in the run for the first two paths on an installed controller; they cannot be
written before the files exist, so they do not help the installer. The
installer looks for the four lines as they are written here, each before
`fapolicyd`'s own rule that would deny it, and then reads one of the guide's
scripts as your account to see that `fapolicyd` has loaded them. Where your
site allowed the same paths another way, `--fapolicyd-ready` skips that check.
Either way this is a change to the system's allowlist: record it and have it
approved like any other exception.

**Why jobs kept running without the rules.** The Semaphore service runs in its
own mount namespace, and RHEL 9's `fapolicyd` does not watch other namespaces
unless `allow_filesystem_mark = 1` is set in `/etc/fapolicyd/fapolicyd.conf`.
The STIG profile leaves it at 0. With 1 and without the rules, Semaphore did
not start: `Failed to execute /usr/local/bin/semaphore: Operation not
permitted`. With the rules it started, and Ping, Baseline preview, the health
report and the STIG audits passed; the audits needed this release's
`ansible.cfg`, which sends the modules of tasks that run on the controller
through a pipe as well. Add the rules even where jobs work without them. They
cover this guide's project, which Semaphore reads from the lab folder. A
project that Semaphore clones from a Git server is copied under
`/var/lib/semaphore/tmp/`, which none of the four lines names; that case was
not run.

**Your own files under `umask 077`.** Make a new playbook readable by the
`semaphore` group, or set a default ACL once, after which new files in the lab
folder are created `-rw-r-----` whatever the umask:

```bash
chmod g+r /opt/ansible-lab/playbooks/my-playbook.yml
setfacl -R -d -m g::rX /opt/ansible-lab
```

**Check:** `git status --short` prints nothing in both folders,
`sudo python3.12 controller/check-controller.py` passes, and **Ping** and
**RHEL 9 · STIG audit** succeed. On the controller hardened after its
installation the audit left 13 failing rules, among them the boot loader's
password and administrator name and FIPS mode in CAT I, which are yours to
decide. A controller installed on a hardened machine failed one more,
`RHEL-09-411035`: PostgreSQL's package gives its `postgres` account a login
shell. Where the vendor's fixes followed the installation, that rule did not
fail and the controller ran. With FIPS mode enabled as well, the FIPS rule
passed and two remained in CAT I, the boot loader's password and
administrator name.

**The browser.** On the hardened controller, with FIPS mode on as well and in
both orders, Semaphore's UI was walked with Chromium through the tunnel of
[Stage 1](stage-1-controller.md#do-open-semaphore) and, published with
`--expose https`, by the controller's address: the sign-in, the eight tabs, a
template started from its form, its live log, the inventory, key and
repository pages, and the sign-out. `firewalld` kept the `https` service that
the installer added, and the proxy answered TLS 1.2 and 1.3 only.

### An Ubuntu controller

An Ubuntu 24.04 controller was hardened with **Ubuntu 24.04 · STIG apply**,
its own name in **Limit**, restarted, and walked in the browser the same way.
Ubuntu's profile has no `fapolicyd`, so none of the four rules applies there,
and a file you create in the lab folder stays readable for Semaphore. Run the audit
and [do what it says](#the-seeded-stig-templates) first here as well. Three other
things matter:

- **`needrestart`.** After a package change that updates a library, Ubuntu
  restarts the services that use it, and Semaphore, which runs the job, is one
  of them. The first apply ended halfway that way. The **STIG apply** and
  **Patch** playbooks now suspend `needrestart` where the target is the
  controller the run comes from; the controller's restart, or
  `sudo needrestart` from its terminal, covers the services afterwards.
- **The SSH client's files.** `usg` works with `umask 077`, so its fix for the
  SSH client's ciphers and MACs leaves `00-cipher-list.conf` and
  `00-mac-list.conf` in `/etc/ssh/ssh_config.d` for root only. `ssh` then ends
  with `Can't open user config file ...: Permission denied` for every other
  account, and on a controller every job fails as unreachable. **STIG apply** gives
  those files mode `0644` back in the same command, on every machine. On one you
  hardened with `sudo usg fix disa_stig` yourself, do it by hand; the audit counted no
  finding for it:

  ```bash
  sudo chmod 0644 /etc/ssh/ssh_config.d/*.conf
  ```

  On such a machine the installer stops before it changes anything and
  prints that command, and on an installed controller the readiness check
  reports `"service_can_start_ssh": false`.

- **The login banner.** An interactive login asks `Do you agree? [y/N]` before
  the shell. Jobs and the guide's own tools are not asked.

## Concept

The deliverable is a reproducible configuration with evidence and understood
exceptions. A completed automation task, an enabled FIPS flag and a benchmark
certificate are different claims and require different evidence.
