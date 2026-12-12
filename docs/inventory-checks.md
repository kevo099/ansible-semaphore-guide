# Inventory checks and safe changes

## After adding a machine

Use the updated guide's controller scripts. Both a single add and a batch check the
saved **Ping** template. A batch checks every successfully enrolled machine together.
A prepared-only machine still needs its controller entry. An enrollment can also
succeed while the selection check fails. In that case keep the verified inventory
and trust entries, fix the reported setting, then repeat this read-only check from
the guide folder on the controller.

```bash
sudo python3.12 -I controller/check-inventory.py --expect lab-ubuntu --expect lab-alma
```

To check an expected address, use `--expect lab-ubuntu=ubuntu.example.test`.
With no expected names, the check expects every member of `lab`. The check
reports how many hosts are outside the group and checks retained ports and
transports even when no address was supplied. Pass the same
`--lab-dir` used during installation. Use `--project-id` for a renamed project.
The installation can start with an empty inventory. A job that targets `lab`
must select at least one machine.

| Message | What to do |
| --- | --- |
| Missing from inventory | Check which controller and lab directory received the addition. |
| Outside lab | Check the OS section and its membership in `[lab:children]`. |
| Excluded by the Ping Limit | Inspect the template's Limit. The seeded Ping uses `lab`. Preserve intentional single-machine limits. |
| Separate inventory or repository | Verify the template's linked File inventory, repository and path. A Static inventory has its own copy. |
| Connection conflict | Inspect retained `host_vars` and `group_vars` for the previous address, port or transport. Review files beside the inventory and playbook. Keep valid Vault credentials. |
| Selected | Run Ping and check the host identity and recap. Selection alone proves neither reachability nor sudo access. |

The checker uses the installer's loopback API client and its initial login or
`SEMAPHORE_API_TOKEN` if supplied to the process. A changed login can leave
only a **local check**. Confirm the saved settings in the UI before relying on it.
An explicit project ID or API token requires a successful Semaphore login.
When enrollment succeeds but selection fails, the batch script prints the
read-only command to recheck the saved hosts. Give each address only once
per batch. Onboarding uses a private, randomly named directory under
`/tmp` on the target. Cleanup removes only the onboarding files. If it
stops, review the reported directory before retrying. If a manual edit
changes the inventory or trust file during removal, inspect the latest
copy before retrying.
The service account runs the local list commands. The checker supports the seeded
local Ping playbook and plain Limit names. It declines custom arguments, ambiguous
templates and unsupported repositories. Review launch overrides and remote runners
where they run. It never submits a task or changes a template.

The add helper checks an SSH destination on port 22. A retained encrypted file
may require the job's Vault to resolve the actual destination. Treat any unverified
destination as a reason to check its variables before making a connection.
Do not paste decrypted variables or a full inventory dump into job logs.

## Before Baseline or Patch apply

1. Run **Baseline preview** or **Patch preview** for the exact intended machines.
   In the CLI, run the whole play with `--check --diff` and an explicit limit.
2. Read the changes and every host's recap. Look for the saved preview message.
3. Use the same controller account, checkout and selection for the corresponding
   apply. Keep reboot approval separate and use a recovery point before patching.
4. Start with a new preview for each repeat, retry or change of selection.

The [callback](../playbooks/callback_plugins/lab_selection.py) in the guide's
[configuration](../ansible.cfg) checks the complete host list, including all
serial batches, before the first change. A private digest in the runner account's
`~/.ansible/lab-previews/` covers aliases, connection settings, the lesson and
shared preflight and OS files. Each lesson has one record per checkout and
account. A new preview replaces the earlier one. An apply attempt consumes
the record. Concurrent jobs for the same lesson must take turns. Failed or
filtered previews cannot create a usable record.

Use the same persistent runner home and checkout path for both jobs.
A CLI preview under an administrator's account cannot authorize a Semaphore
apply. A runner with a fresh home or a different checkout path must run a fresh
preview. Keep the guide configuration and callback together. If a job reports
a missing callback, check `ansible --version` in the actual job directory and
review any `ANSIBLE_CONFIG` override.

This guards against accidental changes of scope. Operators sharing the runner
account also share its preview. Keep template editing and launch rights restricted.
Use a separate human approval process where required. Package versions, DNS,
and the state of remote machines can change after a preview. Test one maintenance
group first, check application health, then preview the next group.

## Interrupted additions

The helper stages the inventory and verified key, publishes trust first and
restores the prior trust file if publishing the inventory fails. Each file is
replaced separately. If interrupted mid-commit, the saved trust file
`.known_hosts.before-add` beside the service's `known_hosts` blocks further edits.

Check for active jobs and editors. Compare the two trust files and the saved
inventory entry locally. Verify the fingerprint from the machine's console.
If both changes landed, move the saved copy to private recovery storage. If
only trust changed, restore the saved file after confirming there were no
other edits. Check the owner, mode and SELinux labels, then repeat the same
add and the selection check. Keep strict host-key verification enabled.
