"""compress: a cheap model rewrites a text as telegraphic fragments (prompts/compress.md) in a task of type
`compress`; what is done with the result is the caller's (`then`: commands `[unit, command, args...]`, `{text}` the
compressed text, run in order; a failed one blocks the task). The compressed text is the task's `result` section.
Knowledge a `catalog set` changed (catalog:changed) is compressed and set back the same way, then a `keys` task
writes its search keys (catalog's store `keys`). A later set of the same section in the same checkout drops the
compression queued for it earlier (never run). No text to compress (the file gone, the section empty) is refused
before the model; an empty answer block is said as empty, never as missing.

A task that reads or writes files is bound to the checkout the text is in (field `worktree`) and, in a slot, to the
slot's reservation (field `reservation`), read under the slot's guard (slots' `state`) together with the text; its
steps run in that checkout, by its own client on the chain's set, and check the reservation under the guard through
every read and write: a freed or re-reserved slot, an unreadable reservation or a vanished checkout blocks the task
with how to requeue it. A task that only keeps its result is bound to nothing."""
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from echo import api as echo_api
from echo_ext.catalog import knowledge, local, records, search
from echo_ext.catalog.catalog import Catalog
from echo_ext.slots import state
from echo_ext.tasks.store import RUN_ENV, SCOPE_ENV

PROMPT = Path(__file__).resolve().parent / "prompts" / "compress.md"
SPLIT = "\n\n---\n\n"
COMPRESSED = "ECHO_COMPRESSED"  # set for a compress task's own commands: their `set` is compressed already
MOVED = "ECHO_COMPRESS_MOVED"  # a step its task's checkout runs: it never moves on again
KNOWLEDGE = Path("_echo") / "local" / "knowledge"
CLIENT = "python _echo/client/echo.py"


class Failed(echo_api.EchoError):
    """The task cannot go on where it was queued: it is blocked with this reason."""


# --- the checkout and the slot a task is bound to ---

def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def unverifiable(where: Path, why: Exception | str) -> str:
    return (f"the slot reservation of {where} cannot be read ({why}). Nothing is read or written there; recover it "
            f"with `{CLIENT} slots release --slot N --force`, then reserve the slot and requeue the compression in it")


def _check(slot, data: dict | None, want: str | None) -> str:
    """The reservation a job binds to (want None: one being queued) or must still find."""
    now = state.identity(data)
    if want is None:
        if data is None:
            raise Failed(f"slot {slot.number} is free: reserve it (`{CLIENT} slots reserve ...`) before compressing "
                         "its knowledge")
        return now
    if data is None:
        raise Failed(f"slot {slot.number} is free now: the text this task was queued for is not there any more. "
                     "Requeue the compression in the checkout that holds it now")
    if want != now:
        raise Failed(f"slot {slot.number} holds another reservation now: the text this task was queued for is not "
                     "there any more. Requeue the compression in the checkout that holds it now")
    return now


@contextlib.contextmanager
def _slot_held(api, where: Path, want: str | None):
    """(the slot `where` is in, its checked reservation) with the slot's guard held; (None, None) for an ordinary
    checkout."""
    try:
        slot = state.containing(api, where)
    except state.Unverifiable as e:
        raise Failed(unverifiable(where, e)) from None
    if slot is None:
        yield None, None
        return
    try:
        with state.guard(slot):
            try:
                data = slot.read()
            except state.Unverifiable as e:
                raise Failed(unverifiable(where, e)) from None
            yield slot, _check(slot, data, want)
    except Failed:
        raise
    except echo_api.EchoError as e:  # the guard is busy, git failed
        raise Failed(str(e)) from None


@contextlib.contextmanager
def binding(api, writes: bool):
    """The fields that tie a new task to this checkout, the slot's guard held across the caller's reads: what is read
    and the reservation belong to one task. A job that writes in a free slot or one whose reservation cannot be read
    is refused; a result-only one is bound to nothing."""
    facts = {"worktree": str(api.project.root)}
    if not writes:
        yield facts
        return
    with _slot_held(api, api.project.root, None) as (_slot, ident):
        if ident is not None:
            facts["reservation"] = ident
        yield facts


@contextlib.contextmanager
def held(api, fields: dict, writes: bool):
    """A queued task's reservation (None outside a slot), checked with the slot's guard held for the caller's reads.
    Runs in the task's checkout (`step` moved there)."""
    if not writes:
        yield None
        return
    want = fields.get("reservation")
    with _slot_held(api, api.project.root, want) as (slot, ident):
        if slot is None and want:
            raise Failed(f"{api.project.root} was a slot when this task was queued, but it is an ordinary checkout "
                         "now. Requeue the compression in the checkout that holds the text")
        yield ident


def writes_files(task: dict) -> bool:
    """Whether the task reads or writes its checkout: knowledge, search keys or any `then`. A plain `add` only keeps
    its result."""
    return task["type"] == "keys" or "file" in task["fields"] or bool(task["fields"].get("then"))


def checkout(task: dict) -> Path | None:
    """The checkout a task's steps run in; None: this one (a result-only task needs none)."""
    root = task["fields"].get("worktree")
    if not writes_files(task):
        return None
    if not root:
        raise Failed("this task names no checkout (field worktree): requeue it where the text is")
    where = Path(root)
    if not where.is_dir():
        raise Failed(f"the checkout this task belongs to is gone ({where}). Requeue the compression where the text "
                     "is now")
    return where


# --- commands ---

def _env(api, **more) -> dict:
    env = {k: v for k, v in api.env().items() if k not in (SCOPE_ENV, RUN_ENV, COMPRESSED, MOVED)}
    return {**env, **more}


def run(api, argv: list[str], compressed: bool = False, input: str | None = None) -> str:
    """A command of the set (`[unit, command, args...]`) in this checkout, never part of an agent's task; a failure
    is Failed."""
    env = _env(api, **({COMPRESSED: "1"} if compressed else {}))
    r = api.run(argv[0], argv[1], argv[2:], env=env, input=input, capture_output=True, text=True, encoding="utf-8",
                errors="replace")
    if r.returncode != 0:
        raise Failed(f"{' '.join(argv[:3])}: {(r.stdout + r.stderr).strip()}")
    return r.stdout.strip()


def tasks(api, *args: str, input: str | None = None) -> str:
    return run(api, ["tasks", *args], input=input)


def _fields(fields: dict) -> list[str]:
    return [a for k, v in fields.items() for a in ("--field", f"{k}={json.dumps(v, ensure_ascii=False)}")]


# --- making tasks ---

def check_then(then) -> list[list[str]]:
    if not isinstance(then, list) or not all(isinstance(c, list) and len(c) >= 2 and all(isinstance(x, str) for x in c)
                                             for c in then):
        raise Failed('then: a list of commands, each a JSON list of strings [unit, command, args...]')
    return then


def add(api, text: str, then: list[list[str]], title: str = "", facts: dict | None = None) -> str:
    """A `compress` task, released; its id. `facts`: the caller's `binding` (it read under the slot's guard)."""
    check_then(then)
    if facts is None:
        with binding(api, bool(then)) as facts:
            return _add(api, text, then, title, facts)
    return _add(api, text, then, title, facts)


def _add(api, text: str, then: list[list[str]], title: str, facts: dict) -> str:
    tid = tasks(api, "add", title or f"compress: {' '.join(text.split())[:60]}", "--type", "compress", "--body", "-",
                *_fields({"then": then, **facts}), input=text)
    tasks(api, "release", tid)
    return tid


def setter(area: str, tag: str | None, ref: str, file: str | None = None) -> list[str]:
    """`catalog set` of the compressed text."""
    return ["catalog", "set", "--ref", ref, *(["--tag", tag] if tag else []), *(["--file", file] if file else []),
            "--", area, "{text}"]


def accept_hint(api, hid: str, area: str, tag: str | None, text: str | None) -> str:
    """A hint accepted: the section's own text and the hint (or `text`, the whole new text) compressed and set with
    `--ref` the hint, which applies it."""
    capi = api.of("catalog")
    # the hint and the text it joins are read under the slot's guard, and the task is queued under it
    with binding(api, True) as facts:
        rec = records.load(capi, hid)
        if rec["kind"] != "hint" or rec["status"] != "open":
            raise Failed(f"no open hint {hid}")
        own = local.own_text(capi, Catalog(capi), area, tag)
        if text is None:  # `set` replaces the whole text: the hint joins what is there
            text = "\n".join(x for x in (own, rec["text"]) if x)
        return add(api, text, [setter(area, tag, hid)], f"accept hint {hid}: {area}" + (f" / {tag}" if tag else ""),
                   facts)


def file_text(api, rel: str, area: str, tag: str | None) -> str:
    path = api.project.root / rel
    if not path.is_file():
        return ""
    kf = knowledge.parse(knowledge.read(path), path)
    return knowledge.text_of(kf, tag) if kf.area == area else ""


def changed(api, payload: dict) -> None:
    """catalog:changed: a `compress` task for the text set in this checkout, or a `keys` task when the set comes
    from a compress task or the text is gone. Nothing queued is a warning: the set itself stands."""
    try:
        queue(api, payload["area"], payload["tag"], payload["path"])
    except echo_api.EchoError as e:
        print(f"compress: nothing queued for {payload['area']} / {payload['tag'] or 'common'}: {e}", file=sys.stderr)


def queue(api, area: str, tag: str | None, rel: str) -> None:
    with binding(api, True) as facts:
        want = {"area": area, "tag": tag, **facts}
        kind = "keys"
        if not os.environ.get(COMPRESSED) and file_text(api, rel, area, tag):
            kind, want["file"] = "compress", rel
        waiting = json.loads(tasks(api, "list", "--type", kind, "--status", "draft", "--status", "open", "--json"))
        if any({k: t["fields"].get(k) for k in want} == want for t in waiting):
            return  # not started yet: it reads the text when it starts
        title = ("compress knowledge: " if kind == "compress" else "search keys: ") + area + (f" / {tag}" if tag else "")
        tid = tasks(api, "add", title, "--type", kind, *_fields(want))
        tasks(api, "release", tid)
        if kind == "compress":  # the same section set again, in another file: the earlier one is stale
            section = {k: want[k] for k in ("area", "tag", "worktree")}
            for t in waiting:
                if knowledge_task(t) and {k: t["fields"].get(k) for k in section} == section:
                    tasks(api, "move", str(t["id"]), "dropped", "--reason", f"superseded by #{tid}: the same section "
                          "was set again")


# --- the steps of the types compress and keys ---

def knowledge_task(task: dict) -> bool:
    return task["type"] == "compress" and "file" in task["fields"]


def compress_head() -> str:
    return PROMPT.read_text(encoding="utf-8") + SPLIT


def keys_head() -> str:
    return search.PROMPT.read_text(encoding="utf-8") + SPLIT


def no_text(task: dict) -> str:
    f = task["fields"]
    if knowledge_task(task):
        return (f"nothing to compress: {f['file']} is missing or holds no text of {f['area']} / "
                f"{f['tag'] or 'common'} in {f.get('worktree') or 'this checkout'}; no model was run")
    return "nothing to compress: the task's description is empty; no model was run"


def prepare(api, task: dict) -> dict:
    f = task["fields"]
    # the guard is held only around the reads the task is bound to; the model's work needs no slot
    with held(api, f, writes_files(task)):
        if task["type"] == "compress":
            text = (file_text(api, f["file"], f["area"], f["tag"]) if knowledge_task(task) else
                    next((s["text"] for s in task["sections"] if s["name"] == "description"), ""))
            if not text.strip():
                return {"block": no_text(task)}
            prompt = compress_head() + text
        else:
            cat = Catalog(api.of("catalog"))
            prompt = keys_head() + search.key_message(cat, f["area"], f["tag"], cat.text(f["area"], f["tag"]))
    return {"input": prompt, "cwd": tempfile.gettempdir(), "job": "tool", "tools": False}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") if path.is_file() else ""


def finish(api, task: dict, run_: dict) -> None:
    tid = str(task["id"])
    f = task["fields"]
    log = Path(run_["log"])
    answer = _read(log.with_suffix(".reply"))
    given = _read(log.with_suffix(".prompt.md"))  # the input the model had: the text it worked on is still there?
    try:
        if task["type"] == "compress":
            m = re.findall(r"<<<TEXT\n(.*?)\n?TEXT>>>", answer, re.S)
            if not m:
                raise Failed("the model gave no <<<TEXT block (see the run log)")
            text = m[-1].strip()
            if not text:
                raise Failed("the model gave an empty <<<TEXT block (see the run log)")
            then = f.get("then") or []
            with held(api, f, writes_files(task)) as ident:
                if knowledge_task(task):
                    then = []
                    if given.endswith(compress_head() + file_text(api, f["file"], f["area"], f["tag"])):
                        then = [setter(f["area"], f["tag"], f"compress:{tid}",
                                       Path(f["file"]).relative_to(KNOWLEDGE).as_posix())]
                    # else the text changed meanwhile: a newer task compresses it
            tasks(api, "section", tid, "result", "-", input=text)
            if then:
                # the guard is held across the writes and named to them (ECHO_SLOT_GUARD): their own reads of the slot
                # take nothing more, and a slot re-reserved since the reads above refuses them
                try:
                    with state.write_guard(api, api.project.root, ident):
                        for cmd in check_then(then):
                            run(api, [a.replace("{text}", text) for a in cmd], compressed=True)
                except state.Stale as e:
                    raise Failed(f"{e}: requeue the compression in the checkout that holds the text now") from None
            tasks(api, "move", tid, "done")
            return
        got = search.parse_keys(answer)
        if not got:
            raise Failed("the model gave no <<<KEYS block (see the run log)")
        capi = api.of("catalog")
        with held(api, f, True):
            cat = Catalog(capi)
            text = cat.text(f["area"], f["tag"])
            if given.endswith(keys_head() + search.key_message(cat, f["area"], f["tag"], text)):
                search.save_keys(capi, f["area"], f["tag"], text, got)  # else a newer keys task does it
        tasks(api, "section", tid, "result", "-", input=", ".join(got))
        tasks(api, "move", tid, "done")
    except Failed as e:
        tasks(api, "move", tid, "blocked", "--reason", str(e)[-500:])


def step(api, name: str, data: dict) -> int:
    """`prepare` or `finish` of a task, in the checkout it is bound to: another one's own client runs it there, on
    this set."""
    task = data["task"]
    try:
        where = checkout(task)
    except Failed as e:
        return blocked(api, name, task, e)
    if where is not None and not _same(where, api.project.root):
        client = where / "_echo" / "client" / "echo.py"
        if os.environ.get(MOVED) or not client.is_file():
            raise Failed(f"echo cannot run the step in {where}: no _echo/client/echo.py there, or its client runs in "
                         f"another checkout ({api.project.root})")
        r = subprocess.run([api.python(), str(client), "compress", "step", name], cwd=where,
                           input=json.dumps(data, ensure_ascii=False), env={**api.env(), MOVED: "1"}, text=True,
                           encoding="utf-8")
        return r.returncode
    if name == "prepare":
        try:
            print(json.dumps(prepare(api, task), ensure_ascii=False))
        except Failed as e:
            return blocked(api, name, task, e)
    else:
        finish(api, task, data["run"])
    return 0


def blocked(api, name: str, task: dict, e: Exception) -> int:
    """The task cannot go on (its checkout or slot is gone): blocked with why, never echo's failure. prepare says so
    in its answer; finish moves the task itself."""
    if name == "prepare":
        print(json.dumps({"block": str(e)}, ensure_ascii=False))
    else:
        tasks(api, "move", str(task["id"]), "blocked", "--reason", str(e)[-500:])
    return 0
