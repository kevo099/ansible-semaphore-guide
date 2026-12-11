"""Guard the guide's lab plays before any connection, including empty plays."""
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile

from ansible import context
from ansible.plugins.callback import CallbackBase


def scope_digest(operation, variables):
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
    return hashlib.sha256(json.dumps([operation, targets, revision], sort_keys=True).encode()).hexdigest()


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "lab_selection"
    CALLBACK_NEEDS_ENABLED = True

    def v2_playbook_on_start(self, playbook):
        self.operation = None
        self.lock = None
        self.lab = False

    def v2_playbook_on_play_start(self, play):
        self.lab = play.hosts == ["lab"]
        operation = play.vars.get("lab_review_operation")
        if not self.lab:
            return
        try:
            manager = play.get_variable_manager()
            variables = manager.get_vars(play=play)
            names = variables["ansible_play_hosts_all"]
            if not names:
                return  # Ansible will dispatch no_hosts_matched.
            limit = variables.get("ansible_limit") or ""
            if re.fullmatch(r"[a-zA-Z0-9_.-]+(?:,[a-zA-Z0-9_.-]+)+", limit):
                missing = (set(limit.split(",")) & set(variables["groups"]["all"])) - set(names)
                if missing:
                    raise SystemExit("A named host in Limit is outside lab. Check [lab:children].")
            if operation not in ("baseline", "patch"):
                return
            if self.operation:
                # Patch dispatches this callback once per serial batch.
                if operation != self.operation or names != self.names or self.digest != scope_digest(operation, variables):
                    raise SystemExit("The selected targets or code changed during the run. Stop and preview again.")
                return
            self.operation = operation
            self.names = names
            self.preview = context.CLIARGS["check"]
            folder = Path.home() / ".ansible" / "lab-previews"
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
                raise SystemExit("The account needs its own private ~/.ansible/lab-previews directory (0700).")
            project = hashlib.sha256(str(Path(__file__).resolve().parents[1]).encode()).hexdigest()
            self.record = folder / (project + "-" + operation)
            self.lock = self.record.with_suffix(".lock").open("a")
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit(f"Another {operation} job is in progress. Wait for it to finish.") from None
            previous = self.record.read_text() if not self.preview and self.record.is_file() else None
            self.record.unlink(missing_ok=True)
            if (context.CLIARGS.get("start_at_task") or context.CLIARGS.get("step")
                    or context.CLIARGS.get("skip_tags") or set(context.CLIARGS.get("tags") or []) - {"all"}):
                raise SystemExit("Run the complete preview and apply without tag filters, steps or a starting task.")
            self.digest = scope_digest(operation, variables)
            if not self.preview:
                if previous != self.digest:
                    raise SystemExit(f"Missing or different {operation} preview. Review the selected hosts, "
                                     "addresses and code, then run a fresh preview under this account.")
            for name in names:
                manager.set_nonpersistent_facts(name, {"lab_review_checked": True})
            self._display.display(f"{operation.capitalize()} selected {len(names)} host(s). "
                                  + ("Preview in progress." if self.preview else "Preview matched."))
        except Exception:
            # Ordinary callback exceptions can be downgraded to warnings by Ansible.
            raise SystemExit("Cannot verify the lab preview. Check the runner's home and inventory settings.") from None

    def v2_playbook_on_no_hosts_matched(self):
        if self.lab:
            raise SystemExit("Zero lab hosts selected. Check [lab:children], the inventory and template Limit.")

    def v2_playbook_on_stats(self, stats):
        if not self.lock:
            return
        try:
            if self.preview and not stats.failures and not stats.dark and all(stats.ok.get(h) for h in self.names):
                with tempfile.NamedTemporaryFile(mode="w", dir=self.record.parent, delete=False) as staged:
                    staged.write(self.digest)
                os.replace(staged.name, self.record)
                self._display.display(f"Saved {self.operation} preview for {len(self.names)} host(s).")
        except OSError:
            raise SystemExit("Could not save the preview. Check the runner's home directory.") from None
        finally:
            self.lock.close()
