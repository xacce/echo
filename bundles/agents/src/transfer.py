"""Clone-private recovery files. The broker only needs their names."""
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from . import history


RECOVER = ("The previous agent was interrupted without a handoff note. "
           "Recover progress from the history and working copy and continue the original task.")


def read(path):
    if path:
        try:
            return Path(path).read_text(encoding="utf-8-sig").strip()
        except (OSError, ValueError):
            pass
    return ""


class Transfer:
    def __init__(self, channel, job, base):
        self.channel, self.job, self.base = channel, job, base
        self.root = channel.api.store("logs").path / "sessions" / channel.info["session"]
        self.root.mkdir(parents=True, exist_ok=True)
        self.prompt = self.root / "prompt.md"
        self.initial = self.root / "message.md"
        if not self.prompt.exists() and job.get("prompt_file"):
            self.prompt.write_bytes(Path(job["prompt_file"]).read_bytes())
            self.initial.write_text(job.get("message") or "", encoding="utf-8")
        self.files = {}
        self.source = self.native = self.prefix = None

    def path(self, suffix):
        return self.root / (uuid.uuid4().hex + suffix)

    def capture(self, inst, adapter, sid, note, limit):
        """Re-encode even custom exports. Do not copy opaque records or reasoning blocks."""
        self.source, self.native = inst, sid
        output = self.path(".jsonl")
        event = self.channel.event
        bad = 0

        def invalid():
            nonlocal bad
            bad += 1

        def rows():
            if self.prefix:
                yield from history.read(self.prefix, invalid=invalid)
            if sid and adapter:
                try:
                    with TemporaryDirectory(dir=self.root) as directory:
                        source = dict(inst, _history_dir=directory, _output_chars=limit)
                        path = adapter.export(source, sid)
                        yield from history.read(path, invalid=invalid)
                except (Exception, SystemExit) as exc:
                    event("export_failed", instance=inst["name"], reason=type(exc).__name__)
            if content := read(note):
                yield {"role": "note", "text": content}

        history.write(output, rows(), limit, invalid)
        self.files = {"history": str(output), "note": str(note) if read(note) else None}
        event("export", instance=inst["name"], path=str(output), skipped=bad, note=bool(self.files["note"]))

    def message(self):
        note = read(self.files.get("note"))
        instruction = ("Continue the original task using this handoff note:\n" + note) if note else RECOVER
        if self.job.get("session") and self.job.get("message"):
            instruction += "\n\nCurrent request:\n" + self.job["message"]
        return instruction

    def restore(self, inst, adapter):
        """Prefer adapter-owned migration, then try the target's native reader."""
        path = self.files["history"]
        methods = []
        if self.source and self.source["type"] == inst["type"] and self.native and hasattr(adapter, "migrate"):
            methods.append(("migrate", (self.source, inst, self.native)))
        if hasattr(adapter, "import_") and Path(path).is_file():
            if any(row.get("role") != "note" for row in history.read(path)):
                methods.append(("import_", (inst, path)))
        for method, args in methods:
            try:
                native = getattr(adapter, method)(*args)
                if not isinstance(native, str) or not native:
                    raise ValueError("no native session")
            except (Exception, SystemExit) as exc:
                self.channel.event("transfer_failed", instance=inst["name"], method=method, reason=type(exc).__name__)
            else:
                self.channel.event("transferred", instance=inst["name"], method=method)
                return native
        return None

    def worktree(self):
        api, base = self.channel.api, self.base
        if not base.get("root"):
            return "No Git working copy."
        cwd = Path(self.job["cwd"])
        try:
            status = api.git("status", "--porcelain=v2", "--untracked-files=all", cwd=cwd)
            args = [base["head"]] if base.get("head") else []
            diff = api.git("diff", "--no-ext-diff", "--no-textconv", *args, "--", cwd=cwd)
            if not args:
                diff = api.git("diff", "--cached", cwd=cwd) + "\n" + diff
            if len(diff) > 32000:
                path = self.path(".diff")
                path.write_text(diff, encoding="utf-8")
                diff = "Full diff in " + str(path)
            return (f"Initial HEAD: {base.get('head')}\nInitial git status:\n{base.get('status')}\n"
                    f"Current git status:\n{status}\nGit diff from initial HEAD:\n{diff}")
        except (OSError, api.EchoError) as exc:
            self.channel.event("diff_failed", reason=type(exc).__name__)
            return f"Inspect the working copy from initial HEAD {base.get('head')}."

    def clean(self, job):
        self.prefix = self.files["history"]
        self.channel.event("clean_start", history=self.prefix)
        return self.recover_input(job, "Searchable JSONL history: " + self.prefix)

    def recover_input(self, job, pointer=None):
        message = "\n\n".join(filter(None, [read(self.initial), self.message(), pointer, self.worktree()]))
        if not self.prompt.exists():
            self.prompt.write_text("Recover the original request from the history.", encoding="utf-8")
        return dict(job, session=None, prompt_file=str(self.prompt), message=message)
