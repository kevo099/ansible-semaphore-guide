"""Guard the guide's plays before any connection, including empty plays."""
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
import time

from ansible import constants, context
from ansible.inventory.manager import split_host_pattern
from ansible.plugins.callback import CallbackBase


# A guide play selects from exactly one of these groups. inventories/prod.ini has no lab
# group, so one run can never reach both.
ENVIRONMENTS = ("lab", "prod")


def scope_digest(operation, environment, variables):
    """Bind the entire selection (including later serial batches) and the lesson's source."""
    targets = []
    for name in sorted(variables["ansible_play_hosts_all"]):
        host = variables["hostvars"][name]
        targets.append([name, host.get("ansible_host", name), host.get("ansible_ssh_host"),
                        str(host.get("ansible_port", 22)), host.get("ansible_ssh_port"),
                        host.get("ansible_user"), host.get("ansible_ssh_user"), host.get("ansible_connection")])
    tree = Path(__file__).resolve().parents[1]
    source = [tree / ("baseline/baseline.yml" if operation == "baseline" else "patching/patch.yml"),
              tree / "tasks/preflight.yml", tree / "vars/Debian.yml", tree / "vars/RedHat.yml"]
    revision = [hashlib.sha256(path.read_bytes()).hexdigest() for path in source]
    return hashlib.sha256(json.dumps([operation, environment, targets, revision], sort_keys=True).encode()).hexdigest()


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "lab_selection"
    CALLBACK_NEEDS_ENABLED = True

    def v2_playbook_on_start(self, playbook):
        self.operation = None
        self.unsure = []
        self.lock = None
        self.environment = None

    def v2_playbook_on_play_start(self, play):
        self.environment = next((name for name in ENVIRONMENTS if play.hosts == [name]), None)
        operation = play.vars.get("lab_review_operation")
        if not self.environment:
            return
        try:
            manager = play.get_variable_manager()
            variables = manager.get_vars(play=play)
            names = variables["ansible_play_hosts_all"]
            if not names:
                return  # Ansible will dispatch no_hosts_matched.
            groups = variables["groups"]
            # Only a run that reads several files, such as the folder inventories/all, can find a machine on both
            # sides. In lab.ini alone a group named prod is the reader's own, and its machines are in Lab.
            sources = context.CLIARGS["inventory"]
            together = len(sources) > 1 or os.path.isdir(sources[0])
            if together and set(names).intersection(groups.get("lab", []), groups.get("prod", [])):
                raise SystemExit("A selected host is in Lab and in Prod. Take it out of inventories/lab.ini or of "
                                 "inventories/prod.ini, and a group of your own named prod out of lab.ini. "
                                 "Nothing was changed.")
            limit = variables.get("ansible_limit") or ""
            # Semaphore's Limit field starts with the whole group and has a + for more names. localhost is for a
            # play of its own on the controller, and a file after @ can hold exclusions.
            chosen = {item for item in split_host_pattern(limit) if item[0] not in "!&@"} - set(constants.LOCALHOST)
            # Ansible treats a comma or colon as a union. An explicit host
            # beside a universal selector still includes the entire inventory.
            if chosen.intersection({"all", "*"}):
                raise SystemExit(f"Choose a host or group with --limit, for example {self.environment}. "
                                 "Remove all and * from the selection. Nothing was changed.")
            if re.fullmatch(r"[a-zA-Z0-9_.-]+(?:,[a-zA-Z0-9_.-]+)+", limit):
                wanted = {host for item in limit.split(",") for host in groups.get(item, [item])}
                missing = (wanted & set(groups["all"])) - set(names)
                if missing:
                    raise SystemExit(f"A named host or group in Limit is outside {self.environment}. "
                                     f"Check [{self.environment}:children].")
            if self.environment in chosen and len(chosen) > 1:
                raise SystemExit(f"Limit names {self.environment} and others beside it, which is still every machine in "
                                 f"{self.environment}. Take {self.environment} out of Limit to run on the others alone. "
                                 "Nothing was changed.")
            if operation == "password":
                # It has no preview to compare with, only a last message.
                self.operation, self.names, self.limit = operation, names, limit
                return
            if operation not in ("baseline", "patch"):
                return
            if self.operation:
                # Patch dispatches this callback once per serial batch.
                if operation != self.operation or names != self.names or self.digest != scope_digest(
                        operation, self.environment, variables):
                    raise SystemExit("The selected targets or code changed during the run. Stop and preview again.")
                return
            self.operation = operation
            self.names = names
            self.limit = limit
            self.preview = context.CLIARGS["check"]
            folder = Path.home() / ".ansible" / "lab-previews"
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
                raise SystemExit("The account needs its own private ~/.ansible/lab-previews directory (0700).")
            project = hashlib.sha256(str(Path(__file__).resolve().parents[1]).encode()).hexdigest()
            self.record = folder / f"{project}-{self.environment}-{operation}"
            self.lock = self.record.with_suffix(".lock").open("a")
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit(f"Another {operation} job is in progress. Wait for it to finish.") from None
            previous, days = None, 0
            if not self.preview and self.record.is_file():
                previous = self.record.read_text()
                days = int((time.time() - self.record.stat().st_mtime) // 86400)
            self.record.unlink(missing_ok=True)
            if (context.CLIARGS.get("start_at_task") or context.CLIARGS.get("step")
                    or context.CLIARGS.get("skip_tags") or set(context.CLIARGS.get("tags") or []) - {"all"}):
                raise SystemExit("Run the complete preview and apply without tag filters, steps or a starting task.")
            self.digest = scope_digest(operation, self.environment, variables)
            if not self.preview:
                if previous != self.digest:
                    raise SystemExit(f"Missing or different {operation} preview. Review the selected hosts, "
                                     "addresses and code, then run a fresh preview under this account. The apply "
                                     f"needs the same Limit as its preview, for example {self.environment},!NAME in "
                                     "both while machine NAME is off. Nothing was changed.")
            for name in names:
                manager.set_nonpersistent_facts(name, {"lab_review_checked": True})
            self._display.display(f"{operation.capitalize()} selected {len(names)} {self.environment} host(s). "
                                  + ("Preview in progress." if self.preview else "Preview matched.")
                                  + (f" It is {days} day(s) old, so this run can do more than it showed." if days else ""))
        except Exception:
            # Ordinary callback exceptions can be downgraded to warnings by Ansible.
            raise SystemExit("Cannot verify the lab preview. Check the runner's home and inventory settings.") from None

    def v2_runner_on_unreachable(self, result):
        # A connection that ends while chpasswd runs brings no answer back: the machine may have either password.
        task, host = getattr(result, "task", None) or result._task, getattr(result, "host", None) or result._host
        if self.operation == "password" and task.get_name() == "Set the password":
            self.unsure.append(host.get_name())

    def v2_playbook_on_no_hosts_matched(self):
        if self.environment:
            raise SystemExit(f"Zero {self.environment} hosts selected. Check [{self.environment}:children], "
                             "the inventory and template Limit.")

    def v2_playbook_on_stats(self, stats):
        if self.operation == "password" and not context.CLIARGS["check"]:
            self.name_passwords(stats)
        if not self.lock:
            return
        try:
            if self.preview and not stats.failures and not stats.dark and all(stats.ok.get(h) for h in self.names):
                with tempfile.NamedTemporaryFile(mode="w", dir=self.record.parent, delete=False) as staged:
                    staged.write(self.digest)
                os.replace(staged.name, self.record)
                self._display.display(f"Saved {self.operation} preview for {len(self.names)} {self.environment} host(s).")
            self.name_way_on(stats)
        except OSError:
            raise SystemExit("Could not save the preview. Check the runner's home directory.") from None
        finally:
            self.lock.close()

    def name_way_on(self, stats):
        """One machine that is off ends the job for all of them. Say how to go on without it."""
        failed = [name for name in self.names if stats.failures.get(name) or stats.dark.get(name)]
        # The preflight refuses a run without a Limit, and has just said what to enter.
        if not failed or self.limit in ("", "all", "*"):
            return
        message = (f"No {self.operation} preview was saved" if self.preview else f"The {self.operation} job stopped")
        message += f": {', '.join(failed)} failed or did not answer, and the error above says why."
        waiting = [name for name in self.names if name not in stats.processed]
        if waiting:
            message += f" Not started: {', '.join(waiting)}."
        if len(failed) < len(self.names):
            them = "it" if len(failed) == 1 else "them"
            message += (f" Repair {them}, or, if the others do not have that problem, go on without {them}: "
                        f"run the preview and then the apply with Limit {self.limit_without(failed)}.")
        self._display.display(message)

    def limit_without(self, names):
        # Semaphore puts commas between the entries of its Limit field, and Ansible reads no mixture with
        # colons. So this has commas, whatever the Limit had.
        return ",".join([*split_host_pattern(self.limit), *(f"!{name}" for name in names)])

    def name_passwords(self, stats):
        """Semaphore holds one sudo password for all of them. Say which machines have the one that was typed."""
        # Setting the password is the only change that password.yml reports.
        done = [name for name in self.names if stats.changed.get(name)]
        unsure = [name for name in self.names if name in self.unsure and name not in done]
        rest = [name for name in self.names if name not in done and name not in unsure]
        silent = [name for name in rest if stats.dark.get(name)]
        message = "The password job stopped, and the error above says why. " if stats.failures or stats.dark else ""
        if not rest and not unsure:
            message += (f"Every selected machine has the password you typed: {', '.join(done)}.\n"
                        "If it is the present one, nothing is left to do. If it is a new one, first run this job for every "
                        "other machine with the same Sudo Credentials, in Lab and in Prod. Then store it in Semaphore, "
                        "before any other job runs: under Key Store, or for the key Target sudo password on the "
                        "controller, in the guide's folder, with\n"
                        "    sudo python3.12 controller/lab-sudo.py --replace")
        elif done or unsure:
            message += (f"{', '.join(done)} got the password you typed" if done
                        else "No machine is known to have the password you typed")
            message += f", {', '.join(rest)} did not." if rest else "."
            if unsure:
                message += (f" {', '.join(unsure)} stopped answering while the password was being set there and may have "
                            "either one: try sudo there with both before you go on.")
            if rest:
                message += (" Repair the cause, then run the job again with the same password and Limit "
                            f"{self.limit_without(done + unsure)}.")
            message += (" Store a new password in Semaphore only after that, because the job needs the former one until "
                        "then.")
        else:
            message += "No machine was changed."
            if silent and len(silent) < len(self.names):
                message += (f" To renew the present password without {', '.join(silent)}, run the job with Limit "
                            f"{self.limit_without(silent)}.")
        self._display.display(message)
