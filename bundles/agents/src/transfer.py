"""Clone-private recovery files. The broker only needs their names."""
import shutil
from collections import Counter
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from . import history, hooks, process


NOTE_HEADER = "Continue the original task using this handoff note:\n"
RECOVER = ("The previous agent was interrupted without a handoff note. "
           "Recover progress from the history and working copy and continue the original task.")


def read(path):
    if path:
        try:
            return Path(path).read_text(encoding="utf-8-sig").strip()
        except (OSError, ValueError):
            pass
    return ""


def tracked_changes(base):
    return any(line.startswith(("1 ", "2 ", "u ")) for line in (base.get("status") or "").splitlines())


class Transfer:
    def __init__(self, channel, job, base, deadline, session):
        self.channel, self.job, self.base = channel, job, base
        self.root = channel.api.store("logs").path / "sessions" / channel.info["session"]
        self.root.mkdir(parents=True, exist_ok=True)
        self.prompt = self.root / "prompt.md"
        self.initial = self.root / "message.md"
        if not self.prompt.exists() and job.get("prompt_file"):
            self.prompt.write_bytes(Path(job["prompt_file"]).read_bytes())
            self.initial.write_text(job.get("message") or "", encoding="utf-8")
        self.path_before = self.root / "initial.diff"
        if not session and tracked_changes(base):
            # Keep the initial contents private, including changes X may later revert.
            try:
                patch = self.diff()
                self.path_before.write_text(patch, encoding="utf-8")
            except (OSError, channel.api.EchoError) as exc:
                channel.event("baseline_diff_failed", reason=type(exc).__name__)
        self.files = {}
        self.source = self.native = self.published = None
        self.deadline = deadline
        self.archive = dict((session or {}).get("archive", {}))

    def path(self, suffix):
        return self.root / (uuid.uuid4().hex + suffix)

    def progressed(self, inst, sid, limit):
        """For adapters without opened, require new work in the exported native transcript."""
        with TemporaryDirectory(dir=self.root) as directory:
            try:
                reply = hooks.run(dict(inst, _history_dir=directory, _output_chars=limit),
                                  "export", sid, deadline=self.deadline)
                current = history.actions(history.read(reply["value"]))
                prior = self.archive.get("latest")
                if prior and not self.archive.get("prefix"):
                    current -= history.actions(history.read(prior))
                return bool(current)
            except (Exception, SystemExit) as exc:
                self.channel.event("progress_unavailable", instance=inst["name"], reason=type(exc).__name__)
                return False

    def capture(self, inst, adapter, sid, note, limit):
        """Keep a checkpoint of this native session plus any prefix outside it."""
        self.source, self.native = (inst, sid) if adapter else (None, None)
        bad = 0

        def invalid():
            nonlocal bad
            bad += 1

        prefix = self.archive.get("prefix")
        latest = self.archive.get("latest")
        complete = fresh = False
        output = self.path(".jsonl")
        with TemporaryDirectory(dir=self.root) as directory:
            part = Path(directory) / "visible.jsonl"
            try:
                if not sid or not adapter:
                    raise LookupError("unverified source")
                reply = hooks.run(dict(inst, _history_dir=directory, _output_chars=limit),
                                  "export", sid, deadline=self.deadline)
                bad += reply["skipped"]
                history.write(part, history.read(reply["value"], invalid=invalid), limit, invalid)
                if not part.stat().st_size:
                    raise ValueError("empty transcript")
                fresh = not bad
                if fresh and latest and self.archive.get("native") == sid:
                    fresh = history.extends(part, latest, self.archive.get("prefix_rows", 0))
                complete = fresh and (not prefix or self.archive.get("prefix_complete", True))
            except (Exception, SystemExit) as exc:
                fresh = False
                self.channel.event("export_failed", instance=inst["name"], reason=type(exc).__name__)

            # Opening the imported session does not prove that the CLI has
            # appended the separate handoff command to its transcript.
            pending = self.archive.get("pending_note")
            content = read(pending)
            if content and part.exists() and any(
                    row["role"] == "user" and NOTE_HEADER + content in row["text"] for row in history.read(part)):
                pending = None
            note = note or pending
            prefix_rows = 0

            def rows():
                nonlocal complete, prefix_rows
                prior = prefix if fresh else latest or prefix
                previous = Counter()
                content = read(note)
                included = False
                if prior:
                    try:
                        for row in history.read(prior, invalid=invalid):
                            if not fresh:
                                previous[history.signature(row)] += 1
                            if row["role"] == "note" and row["text"] == content:
                                included = True
                            prefix_rows += 1
                            yield row
                    except OSError:
                        complete = False
                        self.channel.event("history_unavailable", instance=inst["name"], reason="checkpoint lost")
                if part.exists():
                    for row in history.read(part):
                        key = history.signature(row)
                        if previous[key]:
                            previous[key] -= 1
                        else:
                            yield row
                            if row["role"] == "note" and row["text"] == content:
                                included = True
                if content and not included:
                    yield {"role": "note", "text": content}

            history.write(output, rows(), limit, invalid)
            complete = complete and not bad
        self.files = {"history": str(output), "note": str(note) if read(note) else None, "complete": complete}
        if not complete:
            self.channel.event("history_unavailable", instance=inst["name"], reason="incomplete source export",
                               checkpoint=latest or prefix)
        self.channel.event("export", instance=inst["name"], path=str(output), skipped=bad,
                           note=bool(self.files["note"]), complete=complete)
        self.archive.update(latest=str(output), complete=complete, native=sid, pending_note=self.files["note"],
                            prefix_rows=prefix_rows if fresh else self.archive.get("prefix_rows", 0))

    def receiving(self, native=None):
        # A native reader already contains the transferred turns. A clean session
        # only knows the new segment, so its next export needs the old prefix.
        path = self.files["history"]
        complete = self.files.get("complete", False)
        self.archive = {"prefix": None if native else path, "prefix_complete": complete,
                        "native": native, "pending_note": self.files.get("note"),
                        "latest": path, "complete": complete}

    def message(self):
        note = read(self.files.get("note") or self.archive.get("pending_note"))
        instruction = NOTE_HEADER + note if note else RECOVER
        if self.job.get("session") and self.job.get("message"):
            instruction += "\n\nCurrent request:\n" + self.job["message"]
        return instruction

    def restore(self, inst, adapter, directory):
        """Prepare native files privately. Publish only after the broker accepts the claim."""
        if not self.files.get("complete"):
            return None, None
        methods = []
        if self.source and self.source["type"] == inst["type"] and self.native and hasattr(adapter, "migrate"):
            methods.append(("migrate", (hooks.context(self.source), self.native)))
        if hasattr(adapter, "import_") and Path(self.files["history"]).is_file():
            methods.append(("import_", (self.files["history"],)))
        for method, args in methods:
            try:
                reply = hooks.run(dict(inst, _stage_dir=directory), method, *args, deadline=self.deadline)
                native = reply["value"]
                if not isinstance(native, str) or not native:
                    raise ValueError("no native session")
            except (Exception, SystemExit) as exc:
                self.channel.event("transfer_failed", instance=inst["name"], method=method, reason=type(exc).__name__)
            else:
                self.channel.event("transferred", instance=inst["name"], method=method)
                return native, reply.get("publication")
        return None, None

    def publish(self, directory, inst, relative):
        home = Path(inst["home"])
        path = (home / relative).resolve()
        if not path.is_relative_to(home):
            raise ValueError("native session outside the target home")
        path.parent.mkdir(parents=True, exist_ok=True)
        with (Path(directory) / "native.jsonl").open("rb") as source, path.open("xb") as target:
            self.published = path
            shutil.copyfileobj(source, target)

    def commit(self):
        """The confirmed session now owns the published file."""
        self.published = None

    def discard(self):
        if self.published:
            self.published.unlink(missing_ok=True)
            self.published = None

    def diff(self):
        api, base = self.channel.api, self.base
        args = ["diff", "--no-ext-diff", "--no-textconv"]
        root = Path(base["root"])
        if base.get("head"):
            return api.git(*args, base["head"], "--", cwd=root)
        return (api.git(*args, "--cached", cwd=root) + "\n" + api.git(*args, cwd=root)).strip()

    def show_patch(self, patch):
        if self.job["tools"] and len(patch) > 32000:
            path = self.path(".diff")
            path.write_text(patch, encoding="utf-8")
            return "Full diff in " + str(path)
        return patch or "(no tracked changes)"

    def worktree(self):
        api, base = self.channel.api, self.base
        cwd = Path(self.job["cwd"])
        initial = (f"Initial working copy: {base.get('root')}\nInitial HEAD: {base.get('head')}\n"
                   f"Initial git status:\n{base.get('status')}\n")
        if tracked_changes(base):
            initial += ("Tracked changes already present before the task (compare with the current patch "
                        "to identify reversions):\n" + self.show_patch(read(self.path_before) or "(patch unavailable)") + "\n")
        try:
            root = process.worktree(api, cwd)
            status = (api.git("status", "--porcelain=v2", "--untracked-files=all", cwd=cwd)
                      if root else "No Git working copy.")
            current = f"Current working copy: {root}\nCurrent git status:\n{status}\n"
            if not root and not base.get("root"):
                return status
            if not root or not base.get("root") or Path(root).resolve() != Path(base["root"]).resolve():
                self.channel.event("worktree_changed")
                return initial + current + "Different working copy. No comparison to the initial HEAD is possible."
            return initial + current + "Git diff from initial HEAD:\n" + self.show_patch(self.diff())
        except (OSError, api.EchoError) as exc:
            self.channel.event("diff_failed", reason=type(exc).__name__)
            return initial + "Working copy comparison unavailable."

    def clean(self, job):
        self.receiving()
        path = self.files["history"]
        self.channel.event("clean_start", history=path)
        pointer = "Searchable JSONL history: " + path
        if not job["tools"]:
            pointer = "Visible history (JSONL):\n" + read(path)
        return self.recover_input(job, pointer)

    def recover_input(self, job, pointer=None):
        message = "\n\n".join(filter(None, [read(self.initial), self.message(), pointer, self.worktree()]))
        if not self.prompt.exists():
            self.prompt.write_text("Recover the original request from the history.", encoding="utf-8")
        return dict(job, session=None, prompt_file=str(self.prompt), message=message)
