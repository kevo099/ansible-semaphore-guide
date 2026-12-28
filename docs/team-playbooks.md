# Run a playbook another team maintains

[Back to Git and VS Code](07-git-and-vscode.md) · [Semaphore's objects](06-semaphore.md)

## Goal

Run a playbook from another team's Git repository through your controller, on
the machines it already manages. They keep changing it in one place. You
choose the machine, see a check run first and keep the history in Semaphore.

Nothing is copied into the lab folder, and the machines need no access to the
repository. If the team runs it with `ansible-pull` today, both ways can stay
in use: they are the same playbook.

## Do: add the repository to Semaphore

You need the repository's HTTPS address, the branch, the playbook's path in it,
and a token that can **only read** that repository. Ask for a token of your
own rather than somebody's password: Semaphore writes it into its private copy
of the repository on the controller.

1. **Key Store → New Key.** Type **Login with password**. **Username** is the
   name your Git host expects for tokens, **Password** is the token.
2. **Repositories → New Repository.** Enter the HTTPS address and the branch,
   and choose that key as **Access Key**. When the Git host's certificate comes
   from your organization's own authority, the controller has to trust that
   authority first. On Enterprise Linux, copy its certificate to
   `/etc/pki/ca-trust/source/anchors/` and run `sudo update-ca-trust`. On Ubuntu,
   copy it to `/usr/local/share/ca-certificates/NAME.crt` and run
   `sudo update-ca-certificates`.
3. **Task Templates → New template → Ansible Playbook**, for a check run:

   | Field | Value |
   | --- | --- |
   | Name | for example `Team STIG, check only` |
   | Path to playbook file | for example `stig-rhel9-role.yml` |
   | Repository | the one from step 2 |
   | Inventory | **Inventory file**, or **Lab** if you renamed it: the one your other jobs use. For a machine in Prod, make two more templates with **Prod** |
   | Variable Groups | **Defaults** |
   | Limit | the name of **one** test machine, and tick the Limit prompt |
   | CLI args | `--check` |

4. Make a second template without `--check` for the real run, and **do not run it
   yet**. DISA's role needs [some preparations](#example-disas-ansible-role-for-rhel-9)
   on the machine first: without them, one with Entra ID login loses SSH.

**Inventory file** brings your machines, the service key and the sudo password
with it, although the playbook comes from another repository. Nothing has to be
entered per machine.

**Read the first lines of the playbook before you run it.** It was written to run
on one machine, as root:

- `hosts: all` means every machine in the inventory here, so do not leave Limit
  empty. The Limit you save in the template is what a run uses when nobody types
  another one.
- `hosts: localhost`, as in the `site.yml` that DISA ships with its role, means
  the controller here, never one of your machines. With a Limit the job ends
  green, with `skipping: no hosts matched` and an empty recap, and nothing was
  done. Without one, the tasks run against the controller itself. Ask the team
  for a second playbook beside it:

  ```yaml
  ---
  - hosts: all
    become: true
    roles:
      - rhel9STIG
  ```

- Without `become: true` the tasks run as `svc_ansible`, which may not change the
  system. Ask for that line, or add `--become` to **CLI args** in both templates.

## Do: give it the collections it needs

The controller has `ansible-core` only. A playbook that uses other modules
stops with `couldn't resolve module/action 'ini_file'` or a similar name.
Ask the team to name what it needs in `collections/requirements.yml` in their
repository. Semaphore installs that before the run:

```yaml
---
collections:
  - name: ansible.posix
  - name: community.general
```

If they cannot change the repository, install the collections for every job,
once, on the controller:

```bash
sudo sh -c 'umask 022; /opt/ansible-venv/bin/ansible-galaxy collection install \
  -p /usr/share/ansible/collections ansible.posix community.general'
```

## What your controller does not check here

The guide's own jobs protect you in ways another team's playbook does not:

- **Which machines.** Your Limit and the inventory you choose decide. There
  is no check of Lab against Prod.
- **Preview first.** Nothing refuses a real run without a check run. A check
  run also says less than it seems to: it does not restart services, so it
  cannot show that a changed configuration would stop one.
- **Failures.** A failing task ends the run for that machine, and the tasks
  after it never happen. The vendor STIG jobs of this guide continue with the
  next rule and list what was refused.
- **Restarts.** The playbook decides. Look for `reboot` in it first.

So prepare the machine if the playbook needs it, as in the example below, take a
recovery point and run it on one machine. Wait two minutes, then run
**Ping** and look at the service that machine provides before you widen the
Limit. A Ping right after the run can pass over the connection the run left
open, even when SSH accepts no new login.

## Example: DISA's Ansible role for RHEL 9

DISA publishes a role named `rhel9STIG` with its STIG. It ran through Semaphore
on AlmaLinux 9.9 and Rocky Linux 9.9 on December 25, 2026, in release V2R10.
[The validation record](validation/2026-12-fleet-launch.md) has the runs, and
[the one for Azure](validation/2026-12-azure.md) the run on RHEL 9.9.

Before the first real run, on the machine:

- **Install one package** where it is missing, as on a minimal image:
  `sudo dnf install initscripts-service`. Without it the last steps stop with
  `No such file or directory: b'service'`.
- **Give `authselect` a profile.** The role switches the account lockout on with
  `authselect`. When `sudo authselect check` says `System was not configured with
  authselect.`, as on the cloud images of AlmaLinux and Rocky Linux, the role
  reports success and leaves the lockout off, and this guide's **STIG apply**
  is refused some of its fixes afterwards. Without Entra ID login or other lines
  of your own in the PAM files, run `sudo authselect select sssd --force`. With
  them, make [the custom profile of chapter 9](09-security-benchmarks.md#machines-whose-pam-files-another-product-changed).
- **With an application, open its ports and trust its folder.** The role starts
  `firewalld` and `fapolicyd`, as the vendor's fixes do, and nothing stops it
  first: [prepare both](09-security-benchmarks.md#a-machine-that-serves-an-application).
- **With Entra ID login, move one block** in the SSH settings, as
  [below](#machines-with-entra-id-login-move-one-block-first).

What to expect:

- **It restarts the machine** at the end when it changed something that needs
  it. With `ansible-pull` it does not, because it leaves the restart out for
  local runs.
- **Three services no longer start.** On RHEL 9.9 in Azure `irqbalance`,
  `nm-cloud-setup` and `sssd` failed after the role, and the Health report names them.
- **To leave a rule out,** do not edit their repository. Make a variable group
  for the template with the rule's switch, for example
  `{"rhel9STIG_stigrule_258003_Manage": false}`.
- **It covers part of the STIG.** On Rocky Linux the vendor's scan still found
  74 open rules after it, against 18 after this guide's
  [STIG apply](09-security-benchmarks.md#the-seeded-stig-templates). The two work
  together: on a machine prepared as above, **STIG apply** on top of the role
  left 16.

### Machines with Entra ID login: move one block first

Microsoft's `aadsshlogin` package ends `/etc/ssh/sshd_config` with a
`Match User` block. The role adds its settings at the end of that file, so
they land inside the block, where SSH does not accept them. The check run is
green. The real run then ends with `Unable to restart service sshd`, and
**nobody can log in over SSH any more**.

Move the block into a file of its own before the first real run. **Where: the
machine, as its administrator, with a second session or the console open.**

```bash
sudo grep -inE '^\s*match\s' /etc/ssh/sshd_config
```

- **One line, with `Match User *@*`:** go on.
- **Nothing:** the block is not in this file, or you moved it before. Leave the
  next commands out.
- **Any other `Match` line:** the role's settings would land in that block in
  the same way. Do not run the role on this machine until that block has a file
  of its own as well.

```bash
sudo sh -c 'set -e; umask 077
  grep -q "^Match User \*@\*" /etc/ssh/sshd_config
  cp -p /etc/ssh/sshd_config /etc/ssh/sshd_config.before-move
  { sed -n "/^Match User \*@\*/,\$p" /etc/ssh/sshd_config; echo "Match all"; } > /etc/ssh/sshd_config.d/60-entra-login.conf
  sed -i "/^Match User \*@\*/,\$d" /etc/ssh/sshd_config
  restorecon -F /etc/ssh/sshd_config /etc/ssh/sshd_config.d/60-entra-login.conf'
sudo sshd -t && sudo sshd -T -C user=someone@example.test,host=x,addr=127.0.0.1 | grep authorizedkeyscommand
sudo grep -ciE '^\s*match\s' /etc/ssh/sshd_config
```

**Check:** no error, a line with `aad_certhandler`, and a last line `0`. The
block still applies to Entra accounts and is no longer in `sshd_config`. If not,
copy `sshd_config.before-move` back and delete `60-entra-login.conf`. If
`sshd -t` said that a setting `is not allowed within a Match block`, the role has
already written below the block here, for example through `ansible-pull`: open
`/etc/ssh/sshd_config` as root, move the `Match User` line and the lines that
belong to it to the end of the file, and run the commands again. An update
of the package can add the block to `sshd_config` again, so run the first
command before each real run.

The role ran to its end on machines prepared this way. On RHEL 9.9 in Azure real
Entra accounts signed in afterwards, and an administrator still had `sudo` without a
password, because the role leaves that rule alone. After this guide's **STIG apply**
on top, [`sudo` asks for a browser](09-security-benchmarks.md#machines-whose-pam-files-another-product-changed).

## When a run stops

| The task log says | What to do |
| --- | --- |
| `Authentication failed for 'https://…'` | The token or its user name is wrong, or the token expired. Change the key in **Key Store**. |
| `couldn't resolve module/action` | [Give it its collections](#do-give-it-the-collections-it-needs). |
| `Unable to restart service sshd` | SSH on that machine does not start again, and only sessions that are open stay open. The role's settings are inside a `Match` block of `sshd_config`. Go back to the recovery point from the console, [move the block first](#machines-with-entra-id-login-move-one-block-first), then run the template again. |
| `Password change required` or `UNREACHABLE` | See [troubleshooting](11-troubleshooting.md). |
| Any failed task | The tasks after it did not run, and neither did the restarts that a playbook keeps for its end. A second run finds the settings in place, reports `ok` and leaves those restarts out. Fix the cause or leave the rule out, go back to the recovery point, then run the template again. |

## Concept

A job is a playbook, an inventory and credentials. Semaphore keeps the three
apart, so the playbook can belong to somebody else while the machines and the
passwords stay yours.
