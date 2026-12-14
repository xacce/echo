"""Supervise one admitted instance, including retries and a possible note-only turn."""
import subprocess
import time
import uuid
from pathlib import Path

from . import freeze, hooks, polling, process, selection
from .transfer import read


class Supervisor:
    def __init__(self, call, item):
        choice, answer = item.choice, item.answer
        self.call, self.channel = call, call.channel
        self.key = answer["key"]
        self.name, model = answer["chosen"]
        self.candidate = choice.candidates[self.name, model]
        self.inst = self.candidate.inst
        self.inst.setdefault("_account", answer["account"])
        self.registry = choice.registry
        self.adapter = self.registry.adapters[self.name]
        self.model = self.registry.models[model]["runs_on"][self.inst["type"]] if model else None
        self.job, self.sid = item.job, item.native
        self.incoming = item.incoming
        self.confirmed = not item.incoming
        self.expected = item.native if item.incoming else None
        self.reported = self.note_deadline = None
        self.failed_note = False
        self.registered = None
        self.notify_unavailable = False
        self.note = self.note_command = None
        self.note_turn = False
        self.result = call.result
        self.inst.update(_baseline=dict(call.transfer.base), _event=self.channel.event, _started=self.started)
        self.next_poll = time.monotonic() + self.registry.active_poll_seconds
        self.last_stream = None

    def event(self, name, **fields):
        self.channel.event(name, instance=self.name, **fields)

    def started(self, proc):
        self.child = proc
        self.channel.send("started", key=self.key, pid=proc.pid, birth=process.birth(proc.pid), pgid=process.group(proc))

    def observe(self):
        if hasattr(self.adapter, "observed_limits"):
            return self.adapter.observed_limits(self.inst, self.job["log"])

    def due(self):
        """A connected client reads the broker's decision. Offline it supplies fresh evidence."""
        fields = {}
        snapshot = self.channel.snapshot()
        when = time.monotonic()
        if snapshot is not None and when >= self.next_poll:
            interval = self.registry.active_poll_seconds
            self.next_poll = when + interval
            old = self.candidate.current(snapshot)
            if selection.due(old, self.inst, selection.now(), interval):
                try:
                    poll = polling.isolated(self.channel.api, self.registry, self.name, interval, snapshot,
                                            models=[self.candidate.model], call=self.job, deadline=self.call.deadline)
                    measured = poll.choice.candidates[self.name, self.candidate.model]
                    if measured.problem:
                        self.event("poll_failed", reason=measured.problem)
                    elif measured.provider == self.candidate.provider:
                        key = (self.name, measured.provider) if measured.provider else self.name
                        fields.update(previous=old, observed=poll.updates.get(key))
                except (Exception, SystemExit) as exc:
                    self.event("poll_failed", reason=type(exc).__name__)
        if hasattr(self.adapter, "observed_limits"):
            try:
                size = Path(self.job["log"]).stat().st_size
                if size != self.last_stream:
                    self.last_stream = size
                    live = self.observe()
                    if live and live.get("remaining") is not None:
                        fields = {"observed": live}
            except (Exception, SystemExit) as exc:
                self.event("stream_failed", reason=type(exc).__name__)
        return self.channel.send("watch", key=self.key, **fields)["due"]

    def authorized(self, method=None):
        grant = self.call.grant
        if not grant or self.call.grant_expired():
            return False
        reply = self.channel.send("note" if method else "note_check", key=self.key, target=grant["instance"],
                                  token=grant["token"], path=str(self.note), method=method)
        return reply["valid"] and not self.call.grant_expired() and not self.call.expired()

    def request_note(self, proc):
        if not self.sid or not self.confirmed or not self.call.grant:
            return False
        if not self.authorized():
            self.call.release()
            return False
        path = self.call.transfer.path(".note.md")
        destination = f"to this file: {path}" if self.job["tools"] else "as your only reply"
        command = ("Handoff confirmed. Write a handoff note describing progress, next steps and important details "
                   f"{destination}\nThen exit. Do no other work.")
        if not self.notify_unavailable and hasattr(self.adapter, "notify"):
            self.note = path
            if not self.authorized("notify") or proc.poll() is not None:
                self.note = None
                return False
            self.begin_note()
            try:
                reply = hooks.run(self.inst, "notify", self.sid, command, deadline=self.note_deadline)
                if reply["value"] is False:
                    raise NotImplementedError()
            except TimeoutError:
                self.event("note_timeout", method="notify")
                self.failed_note = True
            except (Exception, SystemExit) as exc:
                self.event("notify_failed", reason=type(exc).__name__)
                self.notify_unavailable = True
                path.unlink(missing_ok=True)
                self.note = None
                return False
            return True

        if not self.stop_at_boundary(proc, require_grant=True):
            return False
        self.note_command = command
        self.note = path
        return True

    def stop_at_boundary(self, proc, *, require_grant):
        # No tool may start between the adapter reading its transcript and the
        # stop. If even one descendant cannot be held, leave the CLI running.
        with freeze.tree(proc) as held:
            if not held:
                self.event("safe_point_failed", reason="could not suspend agent tree")
                return False
            try:
                limit = time.monotonic() + 10
                reply = hooks.run(self.inst, "safe_point", self.sid, deadline=min(limit, self.call.deadline or limit))
            except (Exception, SystemExit) as exc:
                self.event("safe_point_failed", reason=type(exc).__name__)
                return False
            if reply["value"] is not True or (require_grant and not self.authorized()) or proc.poll() is not None:
                return False
            process.stop(proc)
            return True

    def begin_note(self):
        end = time.monotonic() + self.registry.note_seconds
        self.note_deadline = min(end, self.call.deadline or end)

    def note_wait(self, proc):
        if not self.failed_note:
            try:
                return process.wait(proc, self.note_deadline)
            except subprocess.TimeoutExpired:
                self.event("note_timeout")
                self.failed_note = True
        # A live agent may have ignored notify and continued using tools.
        # The note is lost, but its timeout does not authorize a torn edit.
        if self.note_turn:
            process.stop(proc)
        else:
            while proc.poll() is None and not self.call.expired():
                if self.stop_at_boundary(proc, require_grant=False):
                    break
                time.sleep(.25)
            if proc.poll() is None:
                process.stop(proc)  # The caller's explicit hard timeout.
        return process.TIMEOUT_CODE

    def opened(self, *, completed=False):
        if not self.sid or (self.expected and self.sid != self.expected):
            return False
        check = getattr(self.adapter, "opened", None)
        if check is None:
            # Successful completion is the only evidence for an opaque adapter.
            return completed and self.reported == self.sid
        return check(self.inst, self.sid, self.job["log"]) is True

    def accept(self):
        self.confirmed = True
        self.registered = self.sid
        self.call.transfer.published = None
        self.result["session"] = self.channel.info["session"]
        if self.incoming:
            self.call.skipped = {self.name}
            self.call.wait_until = None

    def finish_note(self, success):
        if success and not self.failed_note and not self.job["tools"]:
            try:
                self.note.write_text(self.adapter.reply(self.inst, self.job["log"]), encoding="utf-8")
            except (Exception, SystemExit) as exc:
                self.event("note_failed", reason=type(exc).__name__)
                success = False
        if not success or self.failed_note or not read(self.note):
            self.note.unlink(missing_ok=True)
            self.note = None
        self.event("note_finished", written=bool(self.note))

    def wait(self, proc):
        if self.note_turn:
            return self.note_wait(proc)
        deadline = self.call.deadline
        if not self.model:
            return process.wait(proc, deadline)
        next_check = 0
        while proc.poll() is None:
            if deadline and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(proc.args, self.job["timeout"])
            try:
                proc.wait(timeout=min(.5, max(0, deadline - time.monotonic())) if deadline else .5)
                break
            except subprocess.TimeoutExpired:
                pass
            if not self.sid and hasattr(self.adapter, "session_id"):
                self.sid = self.adapter.session_id(self.inst, self.job["log"])
            if self.sid and self.registered != self.sid and self.opened():
                self.channel.send("confirm", key=self.key, native=self.sid, baseline=self.call.transfer.base,
                                  archive=self.call.transfer.archive)
                self.accept()
            if self.confirmed and not self.call.grant and time.monotonic() >= next_check:
                if self.due() and proc.poll() is None:
                    self.call.reserve(self.name, self.key)
                next_check = time.monotonic() + min(2, self.registry.active_poll_seconds)
            if self.call.grant and self.request_note(proc):
                if self.note_command:
                    return proc.returncode
                return self.note_wait(proc)
        return process.wait(proc, deadline)

    def launch(self):
        self.child = None
        job, adapter = self.job, self.adapter
        self.inst["_call"] = job
        self.result.update(log=job["log"], stage="resume" if self.sid else "start")
        Path(job["log"]).parent.mkdir(parents=True, exist_ok=True)
        self.channel.send("launching", key=self.key)
        try:
            if self.note_turn:
                if not self.authorized("resume"):
                    raise ValueError("reservation lost before note resume")
                self.begin_note()
            if self.sid:
                proc, native = adapter.resume(self.inst, self.model, self.sid, job.get("message") or "")
            else:
                proc, native = adapter.start(self.inst, self.model, job)
            if self.child is None:
                self.started(proc)
            self.reported = native
            self.sid = native or self.sid
            self.channel.send("start", key=self.key, native=self.sid, baseline=self.call.transfer.base,
                              provisional=not self.confirmed, archive=self.call.transfer.archive)
            if self.sid and self.confirmed:
                self.registered = self.sid
                self.result["session"] = self.channel.info["session"]
            if not self.result["hops"] or self.result["hops"][-1] != self.name:
                self.result["hops"].append(self.name)
            self.result["stage"] = "wait"
            try:
                code = self.wait(proc)
            except subprocess.TimeoutExpired:
                process.stop(proc)
                code = process.TIMEOUT_CODE
        finally:
            if self.child is not None and self.child.poll() is None:
                process.stop(self.child)
            if attachment := self.inst.pop("_attachment", None):
                attachment.unlink(missing_ok=True)
        self.result.update(code=code, stage="session")
        if not self.sid and hasattr(adapter, "session_id"):
            self.sid = adapter.session_id(self.inst, job["log"])
        return code

    def classify(self, code):
        self.result["stage"] = "classify"
        try:
            outcome = self.adapter.classify(self.inst, self.job["log"], code)
            if isinstance(outcome, str):
                outcome = {"kind": outcome}
            if outcome["kind"] not in ("other", "network", "limit"):
                raise ValueError("invalid adapter classification")
            observed = self.observe()
        except (Exception, SystemExit) as exc:
            if not self.note:
                raise
            self.event("note_failed", reason=type(exc).__name__)
            outcome, observed = {"kind": "other", "failed": True}, None
        kind = outcome["kind"]
        if kind == "limit":
            observed = {**(observed or {}), "remaining": 0, "source": "exit",
                        "resets_at": (observed or {}).get("resets_at") or outcome.get("resets_at")}
        success = code == 0 and kind == "other" and not outcome.get("failed")
        if not self.confirmed and success:
            if self.opened(completed=True):
                self.accept()
            else:
                success = False
                self.event("unconfirmed_session", reason="missing or mismatched native session")
        transfer = self.call.transfer
        self.channel.send("exit", key=self.key, code=code, native=self.sid, baseline=transfer.base,
                          provisional=not self.confirmed, interrupted=kind in ("network", "limit"),
                          archive=transfer.archive)
        if self.confirmed and (self.sid or kind in ("network", "limit")):
            self.result["session"] = self.channel.info["session"]
        done = success and not self.note
        if done and self.model and self.sid:
            transfer.capture(self.inst, self.adapter, self.sid, None, self.registry.output_chars)
        answer = self.channel.send("finish", key=self.key, kind=kind, observed=observed, success=done,
                                   archive=transfer.archive if done else None)
        if self.confirmed:
            self.call.wait_until = answer["source_free_at"]
        else:
            self.call.wait_until = self.call.earliest_wait(answer["source_free_at"])
        return kind, success

    def restart(self, job, reason):
        self.job = dict(job, log=str(self.call.transfer.path(".log")))
        self.channel.send("restart", key=self.key, attempt=uuid.uuid4().hex, log=self.job["log"], reason=reason)
        self.last_stream = None

    def run(self):
        retries = self.registry.network_retries
        imported = self.incoming and bool(self.sid)
        while True:
            if self.call.expired():
                self.result["code"] = process.TIMEOUT_CODE
                return "timeout"
            try:
                code = self.launch()
                kind, success = self.classify(code)
            except (Exception, SystemExit) as exc:
                if self.note:
                    self.event("note_failed", reason=type(exc).__name__)
                    self.finish_note(False)
                    return "handoff"
                if self.confirmed or self.result["stage"] not in ("start", "resume"):
                    raise
                self.event("launch_failed", reason=type(exc).__name__)
                kind, success, code = "other", False, 1
            if self.note_command and not self.note_turn and kind != "limit":
                self.note_turn = True
                self.restart(dict(self.job, message=self.note_command), "handoff note")
                continue
            if self.note:
                self.finish_note(success)
                return "handoff"
            if success:
                if not self.job["tools"]:
                    self.result["stage"] = "reply"
                    self.result["reply"] = self.adapter.reply(self.inst, self.job["log"])
                self.result.update(outcome="done", code=0)
                return "done"
            if code == process.TIMEOUT_CODE:
                return "timeout"
            if self.expected and self.sid != self.expected:
                kind = "other"  # Never retry a resume on a different native session.
            if kind == "network" and retries and self.model:
                retries -= 1
                self.restart(self.job, "network")
                continue
            if not self.confirmed:
                self.call.transfer.discard()
            if kind == "other" and not self.confirmed:
                if imported:
                    imported, self.sid, self.expected = False, None, None
                    self.restart(self.call.transfer.clean(self.job), "native session did not open")
                    continue
                return "launch_failed"
            if kind == "other":
                self.result["reason"] = "CLI reported failure or an incomplete result"
            return kind
