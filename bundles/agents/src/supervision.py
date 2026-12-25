"""Supervise one admitted instance, including retries and a possible note-only turn."""
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum, auto
from pathlib import Path

from . import freeze, hooks, polling, process, selection
from .transfer import read

LINGER_SECONDS = 60


class Phase(Enum):
    IDLE = auto()
    STOPPED = auto()
    NOTIFIED = auto()
    RESUMING = auto()
    TIMED_OUT = auto()
    WRITTEN = auto()
    LOST = auto()


@dataclass
class Note:
    phase: Phase = Phase.IDLE
    path: Path | None = None
    command: str = ""
    marker: str | None = None
    deadline: float | None = None

    def begin(self, phase, seconds, deadline):
        self.phase = phase
        end = time.monotonic() + seconds
        self.deadline = min(end, deadline or end)

    @property
    def written(self):
        return self.path if self.phase == Phase.WRITTEN else None


class Supervisor:
    def __init__(self, call, item):
        choice, answer = item.choice, item.answer
        self.call, self.channel = call, call.channel
        self.key = answer["key"]
        self.name, model = answer["chosen"]
        self.candidate = item.candidate
        self.inst = self.candidate.inst
        self.inst.setdefault("_account", answer["account"])
        self.registry = choice.registry
        self.adapter = self.registry.adapters[self.name]
        self.model = self.registry.models[model]["runs_on"][self.inst["type"]] if model else None
        self.job, self.sid = item.job, item.native
        self.incoming = item.incoming
        self.confirmed = not item.incoming
        self.expected = item.native if item.incoming else None
        self.retry_resume = self.acknowledged = False
        self.reported = self.registered = None
        self.report_isolated = False
        self.notify_unavailable = False
        self.answered = False
        self.linger = None
        self.pgid = None
        self.note = Note()
        self.result = call.result
        self.inst.update(_baseline=dict(call.transfer.base), _event=self.channel.event, _started=self.started)
        self.next_poll = time.monotonic() + self.registry.active_poll_seconds
        self.last_stream = None

    def event(self, name, **fields):
        self.channel.event(name, instance=self.name, **fields)

    def started(self, proc):
        self.child = proc
        self.pgid = process.group(proc)
        self.channel.send("started", key=self.key, pid=proc.pid, birth=process.birth(proc.pid), pgid=self.pgid)

    def uses_hooks(self):
        return "adapter" in self.inst and (self.call.deadline is not None or self.note.deadline is not None)

    def inspect(self, code=None):
        log = self.job["log"]
        adapter = self.adapter
        if code is None and not any(hasattr(adapter, fn) for fn in
                                    ("session_id", "opened", "observed_limits", "final_event")):
            return {}
        args = (self.sid, log, code)
        if code is not None:
            args += (self.began, datetime.now(timezone.utc).isoformat())
        isolated = self.uses_hooks()
        if isolated:
            method = "inspect" if code is None else "report"
            deadline = self.probe_deadline() if code is None else self.report_deadline()
            evidence = hooks.run(self.inst, method, *args, deadline=deadline)["value"]
        else:
            evidence = hooks.inspect(adapter, self.inst, *args)
        if code is not None:
            self.report_isolated = isolated
        return evidence

    def probe_deadline(self):
        return self.deadline_of(self.call.deadline, self.note.deadline)

    def report_deadline(self):
        """The note's budget is the agent's: work done in time is not lost to a slow stop, the report has its own."""
        if self.note.deadline is None or self.note.phase == Phase.TIMED_OUT:
            return self.probe_deadline()
        return self.deadline_of(self.call.deadline, time.monotonic() + self.registry.note_seconds)

    def check_linger(self, proc):
        if self.linger is not None and time.monotonic() >= self.linger:
            code = proc.poll()
            process.stop(proc)
            self.event("lingered_after_answer")
            return 0 if code is None else code
        return None

    def observe(self):
        try:
            evidence = self.inspect()
        except (Exception, SystemExit) as exc:
            # A transient log or probe failure says nothing about tool safety.
            self.event("observation_failed", reason=type(exc).__name__)
            return None
        if evidence.get("final_event") and not self.answered:
            self.answered = True
            self.linger = time.monotonic() + LINGER_SECONDS
        return evidence

    def answer_written(self):
        """None when the log could not be checked; callers must not stop on uncertainty."""
        if self.answered:
            return True
        if not hasattr(self.adapter, "final_event"):
            return False
        evidence = self.observe()
        return None if evidence is None else bool(evidence.get("final_event"))

    def process_alive(self, proc):
        return proc.poll() is None or process.group_alive(self.pgid)

    @staticmethod
    def deadline_of(*deadlines):
        deadlines = [deadline for deadline in deadlines if deadline is not None]
        return min(deadlines) if deadlines else None

    @staticmethod
    def pause(proc, until):
        now = time.monotonic()
        timeout = min(.5, max(0, until - now)) if until is not None else .5
        if proc.poll() is not None:
            time.sleep(min(.05, max(0, until - time.monotonic())) if until is not None else .05)
            return
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass

    def reply(self):
        if self.report_isolated:
            if "reply_error" in self.report:
                raise RuntimeError(self.report["reply_error"])
            return self.report["reply"]
        return self.adapter.reply(self.inst, self.job["log"])

    def due(self, evidence):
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
                                            models=[self.candidate.model], call=self.job,
                                            deadline=self.probe_deadline())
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
                    live = evidence.get("observed")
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
                                  token=grant["token"], path=str(self.note.path), method=method)
        return reply["valid"] and not self.call.grant_expired() and not self.call.expired()

    def request_note(self, proc):
        if not self.sid or not self.confirmed or not self.call.grant:
            return False
        finished = self.answer_written()
        if finished is not False:
            if finished:
                self.call.release()
            return False
        if not self.authorized():
            self.call.release()
            return False
        note = Note(path=self.call.transfer.path(".note.md"))
        if self.job["tools"]:
            destination = f"to this file: {note.path}"
        else:
            note.marker = "HANDOFF-" + uuid.uuid4().hex
            destination = f"as your only reply. Start with this exact line:\n{note.marker}"
        note.command = ("Handoff confirmed. Write a handoff note describing progress, next steps and important details "
                        f"{destination}\nThen exit. Do no other work.")
        if not self.notify_unavailable and hasattr(self.adapter, "notify"):
            self.note = note
            if not self.authorized("notify") or proc.poll() is not None:
                self.note = Note()
                return False
            note.begin(Phase.NOTIFIED, self.registry.note_seconds, self.call.deadline)
            try:
                reply = hooks.run(self.inst, "notify", self.sid, note.command, deadline=note.deadline)
                if reply["value"] is False:
                    raise NotImplementedError()
            except TimeoutError:
                self.event("note_timeout", method="notify")
                note.phase = Phase.TIMED_OUT
            except (Exception, SystemExit) as exc:
                self.event("notify_failed", reason=type(exc).__name__)
                self.notify_unavailable = True
                note.path.unlink(missing_ok=True)
                self.note = Note()
                return False
            return True

        if not self.stop_at_boundary(proc, require_grant=True):
            return False
        note.phase = Phase.STOPPED
        self.note = note
        return True

    def stop_at_boundary(self, proc, *, require_grant, pending=None):
        # No tool may start between the adapter reading its transcript and the
        # stop. If even one descendant cannot be held, leave the CLI running.
        with freeze.tree(proc) as held:
            if not held:
                self.event("safe_point_failed", reason="could not suspend agent tree")
                return False
            try:
                if require_grant:
                    finished = self.answer_written()
                    if finished is not False:
                        if finished:
                            self.call.release()
                        return False
                if pending is not None:
                    # Before ready, only the supervisor and hook host can be
                    # stopped unconditionally. Any other child may be a tool.
                    if held == {proc.pid} or held == {proc.pid, pending.host}:
                        process.stop(proc)
                        return True
                limit = time.monotonic() + 10
                reply = hooks.run(self.inst, "safe_point", self.sid, deadline=min(limit, self.call.deadline or limit))
            except (Exception, SystemExit) as exc:
                self.event("safe_point_failed", reason=type(exc).__name__)
                return False
            if reply["value"] is not True or (require_grant and not self.authorized()) or proc.poll() is not None:
                return False
            process.stop(proc)
            return True

    def note_wait(self, proc, pending=None):
        if self.note.phase != Phase.TIMED_OUT:
            if not hasattr(self.adapter, "final_event"):
                try:
                    if time.monotonic() >= self.note.deadline:
                        raise subprocess.TimeoutExpired(proc.args, self.registry.note_seconds)
                    return process.wait(proc, self.note.deadline)
                except subprocess.TimeoutExpired:
                    self.event("note_timeout")
                    self.note.phase = Phase.TIMED_OUT
            else:
                if self.pgid is None:
                    self.pgid = process.group(proc)
                deadline = self.note.deadline
                next_check = 0
                while self.process_alive(proc):
                    now = time.monotonic()
                    if deadline is not None and now >= deadline:
                        self.event("note_timeout")
                        self.note.phase = Phase.TIMED_OUT
                        break
                    if (code := self.check_linger(proc)) is not None:
                        return code
                    self.pause(proc, self.deadline_of(deadline, self.linger))
                    now = time.monotonic()
                    if deadline is not None and now >= deadline:
                        self.event("note_timeout")
                        self.note.phase = Phase.TIMED_OUT
                        break
                    if (code := self.check_linger(proc)) is not None:
                        return code
                    if not self.process_alive(proc):
                        return process.wait(proc, deadline)
                    if not self.answered and now >= next_check:
                        next_check = now + min(2, self.registry.active_poll_seconds)
                        self.observe()
                        now = time.monotonic()
                        if deadline is not None and now >= deadline:
                            self.event("note_timeout")
                            self.note.phase = Phase.TIMED_OUT
                            break
                        if (code := self.check_linger(proc)) is not None:
                            return code
                else:
                    now = time.monotonic()
                    if deadline is not None and now >= deadline:
                        self.event("note_timeout")
                        self.note.phase = Phase.TIMED_OUT
                    elif (code := self.check_linger(proc)) is not None:
                        return code
                    else:
                        return process.wait(proc, deadline)
        # A note-only resume has the same file tools as a notified CLI.
        while self.process_alive(proc) and not self.call.expired():
            if proc.poll() is None and self.stop_at_boundary(proc, require_grant=False, pending=pending):
                break
            time.sleep(.25)
        if self.process_alive(proc) and self.call.expired():
            process.stop(proc)  # Only the caller's hard deadline overrides the boundary.
        return process.TIMEOUT_CODE

    def opened(self, evidence, *, success=False, inspect_history=False):
        self.sid = self.sid or evidence.get("native")
        if not self.sid or (self.expected and self.sid != self.expected):
            return False
        if evidence.get("native") and evidence["native"] != self.sid:
            return False
        if "opened" in evidence:
            return evidence["opened"]
        if self.reported != self.sid:
            return False
        return success or (inspect_history and self.call.transfer.progressed(
            self.inst, self.sid, self.registry.output_chars))

    def accept(self):
        self.acknowledged = True
        if not self.confirmed:
            self.call.accepted(self.name)
        self.confirmed = True
        self.registered = self.sid
        self.result["session"] = self.channel.info["session"]

    def finish_note(self, success):
        note = self.note
        notified = note.phase == Phase.NOTIFIED
        success = success and note.phase != Phase.TIMED_OUT
        if success and not self.job["tools"]:
            try:
                first, _, body = self.reply().partition("\n")
                if first.strip() == note.marker and body.strip():
                    note.path.write_text(body.strip(), encoding="utf-8")
                else:
                    self.event("note_unacknowledged")
            except (Exception, SystemExit) as exc:
                self.event("note_failed", reason=type(exc).__name__)
                success = False
        if success and read(note.path):
            note.phase = Phase.WRITTEN
        else:
            note.path.unlink(missing_ok=True)
            note.phase = Phase.LOST
            if notified and success:
                # The original task completed before the live command took effect.
                self.call.release()
                self.note = Note()
        self.event("note_finished", written=bool(note.written))

    def wait(self, proc):
        if self.note.phase in (Phase.RESUMING, Phase.TIMED_OUT):
            return self.note_wait(proc)
        deadline = self.call.deadline
        if not self.model and not hasattr(self.adapter, "final_event"):
            return process.wait(proc, deadline)
        if self.pgid is None:
            self.pgid = process.group(proc)
        next_check = 0
        while self.process_alive(proc):
            now = time.monotonic()
            if deadline and now >= deadline:
                raise subprocess.TimeoutExpired(proc.args, self.job["timeout"])
            if (code := self.check_linger(proc)) is not None:
                return code
            self.pause(proc, self.deadline_of(deadline, self.linger))
            now = time.monotonic()
            if deadline and now >= deadline:
                raise subprocess.TimeoutExpired(proc.args, self.job["timeout"])
            if (code := self.check_linger(proc)) is not None:
                return code
            if not self.process_alive(proc):
                break
            if not self.answered and now >= next_check:
                next_check = now + min(2, self.registry.active_poll_seconds)
                evidence = self.observe()
                if evidence is None:
                    continue
                now = time.monotonic()
                if deadline and now >= deadline:
                    raise subprocess.TimeoutExpired(proc.args, self.job["timeout"])
                if (code := self.check_linger(proc)) is not None:
                    return code
                if self.answered:
                    if self.call.grant:
                        self.call.release()
                    continue
                leader = proc.poll() is None
                if self.model and leader:
                    try:
                        due = self.due(evidence) if not self.call.grant else True
                    except (Exception, SystemExit) as exc:
                        self.event("observation_failed", reason=type(exc).__name__)
                        continue
                    now = time.monotonic()
                    if deadline and now >= deadline:
                        raise subprocess.TimeoutExpired(proc.args, self.job["timeout"])
                    if (code := self.check_linger(proc)) is not None:
                        return code
                    if not self.acknowledged and self.opened(evidence, inspect_history=due and not self.confirmed):
                        if self.registered != self.sid:
                            self.channel.send("confirm", key=self.key, native=self.sid,
                                              baseline=self.call.transfer.base,
                                              archive=self.call.transfer.archive)
                        self.accept()
                        self.call.announce()
                    if due and not self.answered and self.confirmed and not self.call.grant and proc.poll() is None:
                        self.call.reserve(self.name, self.key)
                        now = time.monotonic()
                        if deadline and now >= deadline:
                            raise subprocess.TimeoutExpired(proc.args, self.job["timeout"])
                        if (code := self.check_linger(proc)) is not None:
                            return code
            if self.model and proc.poll() is None and not self.answered and self.call.grant and self.request_note(proc):
                if self.note.phase == Phase.STOPPED:
                    return proc.returncode
                return self.note_wait(proc)
        now = time.monotonic()
        if deadline and now >= deadline:
            raise subprocess.TimeoutExpired(proc.args, self.job["timeout"])
        if (code := self.check_linger(proc)) is not None:
            return code
        return process.wait(proc, deadline)

    def launch(self):
        self.child = None
        self.acknowledged = False
        self.answered = False
        self.linger = None
        self.pgid = None
        self.resuming = self.sid
        job, adapter = self.job, self.adapter
        self.result["stage"] = "resume" if self.sid else "start"
        Path(job["log"]).parent.mkdir(parents=True, exist_ok=True)
        self.began = datetime.now(timezone.utc).isoformat()
        self.channel.send("launching", key=self.key)
        try:
            resuming_note = self.note.phase == Phase.STOPPED
            if resuming_note:
                if not self.authorized("resume"):
                    raise ValueError("reservation lost before note resume")
                self.note.begin(Phase.RESUMING, self.registry.note_seconds, self.call.deadline)
            # Keep the stopped CLI's log and input for export if the broker
            # refuses the note turn at the last authorization check.
            self.inst["_call"] = job
            self.result["log"] = job["log"]
            if self.uses_hooks() or (resuming_note and "adapter" in self.inst):
                proc, native = hooks.launch(self.inst, self.model, self.sid,
                                            self.note.deadline if resuming_note else self.call.deadline,
                                            self.note_wait if resuming_note else None)
            else:
                proc, native = hooks.invoke(adapter, self.inst, self.model, self.sid)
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
            self.call.announce()
            self.result["stage"] = "wait"
            try:
                code = self.wait(proc)
            except subprocess.TimeoutExpired:
                process.stop(proc)
                code = process.TIMEOUT_CODE
        finally:
            if self.child is not None and self.process_alive(self.child):
                process.stop(self.child)
            if attachment := self.inst.pop("_attachment", None):
                attachment.unlink(missing_ok=True)
        self.result.update(code=code, stage="session")
        return code

    def classify(self, code):
        self.result["stage"] = "classify"
        evidence = {}
        try:
            evidence = self.report = self.inspect(code)
            outcome = evidence["outcome"]
            if isinstance(outcome, str):
                outcome = {"kind": outcome}
            if outcome["kind"] not in ("other", "network", "limit"):
                raise ValueError("invalid adapter classification")
            observed = evidence.get("observed")
        except (Exception, SystemExit) as exc:
            if self.note.phase == Phase.IDLE:
                raise
            self.event("note_failed", reason=type(exc).__name__)
            outcome, observed = {"kind": "other", "failed": True}, None
        kind = outcome["kind"]
        if kind == "limit":
            observed = {**(observed or {}), "remaining": 0, "source": "exit",
                        "resets_at": (observed or {}).get("resets_at") or outcome.get("resets_at")}
        success = code == 0 and kind == "other" and not outcome.get("failed")
        if self.note.phase == Phase.IDLE and not self.acknowledged:
            if self.opened(evidence, success=success, inspect_history=(
                    not self.confirmed or kind == "network" or self.retry_resume)):
                self.accept()
            elif not self.confirmed and success:
                success = False
                self.event("unconfirmed_session", reason="missing or mismatched native session")
        if kind == "network" and not self.acknowledged and not self.resuming:
            self.sid = None  # The locally allocated id may not exist at all.
        if self.note.phase in (Phase.NOTIFIED, Phase.RESUMING, Phase.TIMED_OUT):
            self.finish_note(success)
            success = success and self.note.phase == Phase.IDLE
        if self.confirmed and self.sid:
            self.call.account(evidence.get("spend"))
        transfer = self.call.transfer
        self.channel.send("exit", key=self.key, code=code, native=self.sid, baseline=transfer.base,
                          provisional=not self.confirmed, interrupted=kind in ("network", "limit"),
                          archive=transfer.archive)
        if self.confirmed and (self.sid or kind in ("network", "limit")):
            self.result["session"] = self.channel.info["session"]
        done = success and self.note.phase == Phase.IDLE
        checkpoint = done or (kind == "other" and self.incoming and self.acknowledged and self.note.phase == Phase.IDLE)
        if checkpoint and self.model and self.sid:
            transfer.capture(self.inst, self.adapter, self.sid, None, self.registry.output_chars)
        answer = self.channel.send("finish", key=self.key, kind=kind, observed=observed, success=done,
                                   archive=transfer.archive if checkpoint else None)
        if self.confirmed:
            self.call.set_source(answer)
            self.call.wait_until = answer["source_free_at"]
        else:
            self.call.add_source(answer)
            self.call.earliest_wait(answer["source_free_at"])
        return kind, success

    def restart(self, job, reason):
        self.job = dict(job, log=str(self.call.transfer.path(".log")))
        self.channel.send("restart", key=self.key, attempt=uuid.uuid4().hex, log=self.job["log"], reason=reason)
        self.last_stream = None

    def run(self):
        retries = self.job.get("network_retries", self.registry.network_retries)
        imported = self.incoming and bool(self.sid)
        while True:
            if self.call.expired():
                self.result["code"] = process.TIMEOUT_CODE
                return "timeout"
            try:
                code = self.launch()
                kind, success = self.classify(code)
            except (Exception, SystemExit) as exc:
                if self.note.phase != Phase.IDLE:
                    self.event("note_failed", reason=type(exc).__name__)
                    self.finish_note(False)
                    return "handoff"
                if (self.confirmed and not self.retry_resume) or self.result["stage"] not in ("start", "resume"):
                    raise
                self.event("launch_failed", reason=type(exc).__name__)
                kind, success, code = "other", False, 1
            if self.note.phase == Phase.STOPPED:
                # Classification may outlive the reservation. Do not register
                # another launch in that case. A live grant is checked again
                # with the broker immediately before sending the command.
                if kind != "limit" and not self.call.grant_expired():
                    self.restart(dict(self.job, message=self.note.command), "handoff note")
                    continue
                self.finish_note(False)
            if self.note.phase in (Phase.WRITTEN, Phase.LOST):
                return "handoff"
            if success:
                if self.job["job"] == "tool":
                    self.result["stage"] = "reply"
                    self.result["reply"] = self.reply()
                self.result.update(outcome="done", code=0)
                return "done"
            if code == process.TIMEOUT_CODE:
                return "timeout"
            if self.expected and self.sid != self.expected:
                kind = "other"  # Never retry a resume on a different native session.
            if kind == "network" and retries and self.model:
                retries -= 1
                job = self.job
                if self.acknowledged:
                    self.retry_resume = True
                    job = dict(job, message="The connection was interrupted. Inspect the session and working copy, "
                               "then continue the accepted request without repeating completed steps.")
                self.restart(job, "network")
                self.result["network_retries"] = self.result.get("network_retries", 0) + 1
                continue
            if kind == "other" and self.retry_resume and not self.acknowledged:
                self.retry_resume = False
                packet = self.call.transfer
                packet.capture(self.inst, self.adapter, self.resuming, None, self.registry.output_chars)
                self.sid = self.expected = None
                self.restart(packet.clean(self.job), "network continuation refused")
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
