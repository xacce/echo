"""Compress: a cheap model rewrites a text as telegraphic fragments (prompts/compress.md) in a runner task; what
is done with the result is the caller's (`--then`). Knowledge that changed is compressed and set back the same
way, then gets its search keys.

    python _echo/echo.py run compress add TEXT [--then JSON ...]   a `compress` task; prints its id
    python _echo/echo.py run compress hint ID --area A [--tag T] [--text TEXT]
                    accept a hint: the area's text plus the hint (or TEXT, the whole new text, any language) is
                    compressed, `set --ref hint:ID` (that applies the hint)

`--then` is an echo command as a JSON list (`["set", "billing", "{text}", "--tag", "code"]`), run in order when
the text is compressed; `{text}` is the compressed text. A failed command blocks the task. The compressed text
is the task's `result` section.
Type script of `compress` and `keys` (registered in tasks.d/compress.json): `compress.py prepare|finish`.
Trigger echo:knowledge-changed (`compress.py changed AREA TAG PATH REF`): a `compress` task for the changed text
(fields area, tag, file, worktree, reservation; it reads the text from the checkout that changed and sets the result
back into that checkout's file — the runner starts it in its own checkout, which may be another worktree), or a
`keys` task when the change comes from a compress task (ECHO_COMPRESSED in the environment) or the text is gone.
In a slot the task binds to the reservation's opaque `id` (the holder file), read and queued under the slot's OS
guard (echo_lib.slots), and prepare and finish verify it under that guard through every read and write: a freed or
re-reserved slot, an unreadable holder or a vanished checkout blocks the task with how to requeue. A file job in a
free slot is refused; a plain `add` keeps only its result and needs no checkout. A file-writing task from an older
compress carries no worktree and is blocked too, never run in the runner's checkout.
The tasks bring their own model (`own_model` in tasks.d/compress.json): the tier junior.
Settings: "compress" in _echo/config.json: agent and model together (instead of the tier junior), effort.
"""
import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]  # _echo/ for echo_lib, scripts/ for catalog_lib

from catalog_lib import changes, search  # noqa: E402
from catalog_lib.knowledge import parse_md  # noqa: E402
from echo_lib import bundles, gitinfo  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402
from tasks_lib.store import TaskError  # noqa: E402  (bundle tasks, through runner)
from tasks_lib.tiers import resolve  # noqa: E402
try:
    from echo_lib import slots as slotstate  # noqa: E402  (a core newer than this bundle)
except ImportError:  # the core is older: `main` says how to update it, never a traceback
    slotstate = None

PROMPTS = HERE / "prompts"
SPLIT = "\n\n---\n\n"
COMPRESSED = "ECHO_COMPRESSED"  # set while a compress task runs its commands: their `set` is compressed already


class Failed(Exception):
    pass


def project() -> Project:
    return Project(gitinfo.project_root())  # this script's project: `--root`/ECHO_PROJECT or the cwd's worktree


def project_of(fields: dict) -> Project:
    """The checkout a task's text belongs to: the worktree that made it (a slot's, never the runner's own)."""
    root = fields.get("worktree")
    return Project(Path(root)) if root else project()


def unverifiable(root: Path, why: Exception | str) -> str:
    return (f"the slot reservation of {root} cannot be read ({why}). Nothing is read or written there; recover it "
            "with `python _echo/echo.py run slots release --slot N --force`, then reserve the slot and requeue the "
            "compression in it")


def _version(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in str(text).split("."))
    except ValueError:
        return (0,)


def _capable(slot, data: dict) -> bool:
    """Whether the slot's manager can see the guard: a current holder says so itself; an older holder needs a slots
    bundle that is new enough (otherwise its release detaches without the guard)."""
    if isinstance(data.get("guard"), int) and data["guard"] >= 1:
        return True
    try:
        rec = bundles.load_record(Project(slot.main))
    except (OSError, ValueError, EchoError):
        return False
    return _version(rec.get("slots", {}).get("version", "0")) >= (18,)


def _check(slot, data: dict | None, want: str | None) -> str | None:
    """Validate the holder a task binds to (want None: a job being queued) or must still find."""
    if data is not None and not _capable(slot, data):
        raise Failed(f"slot {slot.number} is held by a slots bundle older than this compress: its release does not "
                     "take the reservation guard. Upgrade slots from every branch, then requeue the compression")
    now = slot.identity(data)
    if want is None:
        if data is None:
            raise Failed(f"slot {slot.number} is free: reserve it (`python _echo/echo.py run slots reserve ...`) "
                         "before compressing its knowledge")
        return now
    if data is None:
        raise Failed(f"slot {slot.number} is free now: the text this task was queued for is not there any more. "
                     "Requeue the compression in the checkout that holds it now")
    if want != now:
        raise Failed(f"slot {slot.number} holds another reservation now: the text this task was queued for is not "
                     "there any more. Requeue the compression in the checkout that holds it now")
    return now


@contextlib.contextmanager
def _slot_held(where: Path, want: str | None):
    """The slot the checkout of `where` belongs to (a project nested in a slot belongs to that slot), its guard held
    for the read, and the validated identity. None for an ordinary checkout. Raises Failed."""
    try:
        slot = slotstate.containing(where)
    except slotstate.Unverifiable as e:
        raise Failed(unverifiable(where, e)) from None
    if slot is None:
        yield None, None
        return
    try:
        with slotstate.guard(slot):
            try:
                data = slot.read()
            except slotstate.Unverifiable as e:
                raise Failed(unverifiable(where, e)) from None
            yield slot, _check(slot, data, want)
    except EchoError as e:
        raise Failed(str(e)) from None


@contextlib.contextmanager
def binding(proj: Project, writes: bool):
    """The fields that tie a task to `proj`, with the guard of the slot its checkout is in held across the caller's
    initial read: the reservation and what is read under it belong to one task. Yields (facts, slot); a result-only
    task needs no checkout and is never bound. A file job in a free slot, or in a slot whose reservation cannot be
    read or whose manager is too old, is refused."""
    facts = {"worktree": str(proj.root)}
    if not writes:
        yield facts, None
        return
    with _slot_held(proj.root, None) as (slot, ident):
        if slot is not None:
            facts["reservation"] = ident
        yield facts, slot


@contextlib.contextmanager
def held(fields: dict, writes: bool):
    """A queued task's project with its slot's guard held and reservation verified for the caller's reads; after the
    read the writer takes the guard itself (a `set` child). Yields (proj, slot, reservation); a result-only task
    needs no checkout. Raises Failed with how to requeue when the checkout is gone, the slot is free or re-reserved,
    or the reservation cannot be read."""
    proj = project_of(fields)
    if not writes:
        yield proj, None, None
        return
    root = fields.get("worktree")
    if not root:
        raise Failed("this task was queued by an older compress, before it recorded the checkout it belongs to: it "
                     "could read or write the runner's own checkout. Requeue it where the text is "
                     "(`python _echo/echo.py set ...` or `run compress add ...` in that checkout)")
    where = Path(root)
    if not where.exists():
        raise Failed(f"the checkout this task belongs to is gone ({where}). Requeue the compression where the text "
                     "is now")
    want = fields.get("reservation")
    with _slot_held(where, want) as (slot, ident):
        if slot is None and want:
            raise Failed(f"{where} was a slot when this task was queued, but it is an ordinary checkout now. Requeue "
                         "the compression in the checkout that holds the text")
        yield proj, slot, ident


def writes_files(task: dict) -> bool:
    """Whether the task reads or writes the checkout's files: a knowledge compression, any `then`, or search keys.
    A plain `compress add` only keeps its result, and is safe without a checkout."""
    return task["type"] == "keys" or "file" in task["fields"] or bool(task["fields"].get("then"))


def echo(*args: str, compressed: bool = False, root: Path | None = None, expect: str | None = None) -> str:
    """An echo command in the task's project. `--root` names it explicitly: a nested project's follow-up command must
    not fall back to the git toplevel it lives in. `expect` is the reservation a write must still find; the writer
    takes the slot's guard itself, so a writer outliving this process still holds the slot."""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", **({COMPRESSED: "1"} if compressed else {})}
    for k in ("ECHO_TASK_SCOPE", "ECHO_ROOT", "ECHO_PROJECT", slotstate.GUARD_ENV, slotstate.EXPECT_ENV):
        env.pop(k, None)
    where = root or project().root
    if expect is not None:
        env[slotstate.EXPECT_ENV] = str(expect)
    r = subprocess.run([sys.executable, str(HERE.parent / "echo.py"), "--root", str(where), *args], cwd=where,
                       capture_output=True, text=True, encoding="utf-8", env=env)
    if r.returncode != 0:
        raise Failed(f"{' '.join(args[:3])}: {(r.stdout + r.stderr).strip()}")
    return r.stdout.strip()


def tasks(*args: str) -> str:
    return echo("run", "tasks", *args)


def config() -> dict:
    """The model of the compress tasks: the tier `junior` (the cheap one), unless `compress` in _echo/config.json
    names its own agent and model, both."""
    p = project().echo_dir / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8-sig")).get("compress", {}) if p.exists() else {}
    if bool(cfg.get("agent")) != bool(cfg.get("model")):
        raise Failed('"compress" in _echo/config.json names an agent or a model alone: name both, or neither '
                     "(then the tier junior does it)")
    if not cfg.get("agent"):
        try:
            cfg = {**cfg, **resolve(project().root, "junior")}
        except TaskError as e:
            raise Failed(str(e)) from None
    return {"agent": cfg["agent"], "model": cfg["model"], "effort": cfg.get("effort")}


# --- making tasks ---

def add(text: str, then: list[list[str]], title: str = "", facts: dict | None = None) -> str:
    """A `compress` task. `facts` comes from the caller's `binding` (it read the slot under the guard); without it,
    the task is bound here. A `then` writes: a slot must be reserved and its reservation readable."""
    if facts is None:
        with binding(project(), bool(then)) as (facts, _slot):
            return _add(text, then, title, facts)
    return _add(text, then, title, facts)


def _add(text: str, then: list[list[str]], title: str, facts: dict) -> str:
    tid = tasks("add", title or f"compress: {' '.join(text.split())[:60]}", "--type", "compress", "--body", text,
                "--field", f"then={json.dumps(then, ensure_ascii=False)}",
                *[f for k, v in facts.items() for f in ("--field", f"{k}={json.dumps(v)}")])
    tasks("release", tid)
    return tid


def accept_hint(hid: str, area: str, tag: str | None, text: str | None) -> str:
    proj = project()
    # the hint and the text it joins are read under the slot's guard, and the task is queued under it: the text
    # belongs to the reservation that was there when it was read, not to the one that may take the slot next
    with binding(proj, True) as (facts, _slot):
        path = proj.echo_dir / "hints" / f"{hid}.json"
        if not path.exists() or json.loads(path.read_text(encoding="utf-8"))["status"] != "open":
            raise Failed(f"no open hint {hid}")
        if not proj.areas().is_active(area) and area != "*" or tag and not proj.tags().is_active(tag):
            raise Failed(f"unknown area or tag: {area} / {tag}")
        if text is None:  # `set` replaces the whole text: the hint joins what is there
            old = changes.own_text(proj, area, tag)
            text = "\n".join(x for x in (old, json.loads(path.read_text(encoding="utf-8"))["text"]) if x)
        setter = ["set", area, "{text}", "--ref", f"hint:{hid}"] + (["--tag", tag] if tag else [])
        return add(text,
                   [setter],
                   f"accept hint {hid}: {area}" + (f" / {tag}" if tag else ""),
                   facts)


def file_text(proj: Project, rel: str, area: str, tag: str | None) -> str:
    path = proj.root / rel
    return changes._old_text([parse_md(path)], area, tag) if path.exists() else ""


def changed(area: str, tag: str, rel: str) -> None:
    # the checkout that changed: the runner starts the task in its own checkout, and the text is this one's. The
    # text is read and the task queued under the slot's guard, so both name the same reservation.
    proj = project()
    with binding(proj, True) as (facts, _slot):
        want = {"area": area, "tag": tag or None, **facts}
        kind = "keys"
        if not os.environ.get(COMPRESSED) and file_text(proj, rel, area, tag or None):
            kind, want["file"] = "compress", rel
        waiting = json.loads(tasks("list", "--type", kind, "--status", "draft", "--status", "open", "--json"))
        if any({k: t["fields"].get(k) for k in want} == want for t in waiting):
            return  # not started yet: it reads the text when it starts
        title = ("compress knowledge: " if kind == "compress" else "search keys: ") + area + (f" / {tag}" if tag else "")
        tid = tasks("add", title, "--type", kind,
                    *[f for k, v in want.items() for f in ("--field", f"{k}={json.dumps(v)}")])
        tasks("release", tid)


def knowledge_task(task: dict) -> bool:
    return task["type"] == "compress" and "file" in task["fields"]


# --- the runner's type script ---

def prepare(task: dict) -> dict:
    f = task["fields"]
    writes = writes_files(task)
    # the guard is held only around the reads the task is bound to; the model's work needs no slot
    with held(f, writes) as (proj, _slot, _ident):
        if knowledge_task(task):
            text = file_text(proj, f["file"], f["area"], f["tag"])
            prompt = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT + text
        elif task["type"] == "compress":
            text = next((s["text"] for s in task["sections"] if s["name"] == "description"), "")
            prompt = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT + text
        else:
            text = search.section_text(proj, f["area"], f["tag"])
            prompt = ((PROMPTS / "keys.md").read_text(encoding="utf-8") + SPLIT
                      + search.key_message(proj, f["area"], f["tag"], text))
    cfg = config()
    return {"input": prompt, "agent": cfg["agent"], "model": cfg["model"], "effort": cfg["effort"],
            "cwd": tempfile.gettempdir(), "job": "tool"}


def log_of(run: dict) -> str:
    log = Path(run["log"])
    return log.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") if log.exists() else ""


def finish(task: dict, run: dict) -> None:
    tid = str(task["id"])
    f = task["fields"]
    try:
        if task["type"] == "compress":
            # the guard holds for the comparison; each write then takes it itself with the expected reservation, so a
            # writer that outlives this process still holds the slot and a re-reserved slot refuses the write
            with held(f, writes_files(task)) as (proj, _slot, ident):
                m = re.findall(r"<<<TEXT\n(.*?)\nTEXT>>>", log_of(run), re.S)
                if not m:
                    raise Failed("the model gave no <<<TEXT block (see the run log)")
                text = m[-1].strip()
                tasks("section", tid, "result", text)
                then = f.get("then") or []
                if knowledge_task(task):
                    head = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT
                    given = Path(run["log"]).with_suffix(".prompt.md").read_text(encoding="utf-8")[len(head):]
                    if file_text(proj, f["file"], f["area"], f["tag"]).strip() == given.strip():  # else a newer task does it
                        name = Path(f["file"]).relative_to("_echo/knowledge").as_posix()
                        then = [["set", f["area"], "{text}", "--file", name, "--ref", f"compress:{tid}"]
                                + (["--tag", f["tag"]] if f["tag"] else [])]
            for cmd in then:
                echo(*[a.replace("{text}", text) for a in cmd], compressed=True, root=proj.root, expect=ident)
            tasks("move", tid, "done")
            return
        with held(f, True) as (proj, _slot, _ident):
            given = Path(run["log"]).with_suffix(".prompt.md").read_text(encoding="utf-8").split("\ntext:\n", 1)[1]
            got = search.parse_keys(log_of(run))
            if not got:
                raise Failed("the model gave no <<<KEYS block (see the run log)")
            if search.section_text(proj, f["area"], f["tag"]) == given:  # else a newer keys task does it
                search.save_keys(proj, f["area"], f["tag"], given, got)
        tasks("section", tid, "result", ", ".join(got))
        tasks("move", tid, "done")
    except Failed as e:
        tasks("move", tid, "blocked", "--reason", str(e)[-500:])


def main(argv: list[str]) -> int:
    if (not hasattr(gitinfo, "worktree") or not hasattr(gitinfo, "project_root") or slotstate is None
            or not hasattr(slotstate, "guard") or not hasattr(slotstate, "containing")
            or not hasattr(slotstate, "write_guard")):  # a bundle newer than the core: say how to update it
        print("echo's core is older than this bundle: `python echo.py install <project>` first, then "
              "`python _echo/echo.py bundle upgrade`", file=sys.stderr)
        return 1
    if argv[:1] in (["prepare"], ["finish"]):
        data = json.loads(sys.stdin.read())
        if argv[0] == "prepare":
            try:
                print(json.dumps(prepare(data["task"])))
            except Failed as e:  # the runner blocks the task: a stale checkout is not an echo crash
                print(f"compress: {e}", file=sys.stderr)
                return 1
        else:
            finish(data["task"], data["run"])
        return 0
    if argv[:1] == ["changed"]:
        try:
            changed(argv[1], argv[2], argv[3])
        except Failed as e:  # a trigger: say why nothing was queued, no traceback
            print(f"compress: {e}", file=sys.stderr)
            return 1
        return 0
    p = argparse.ArgumentParser(prog="compress", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add"); a.add_argument("text"); a.add_argument("--then", action="append", default=[])
    h = sub.add_parser("hint"); h.add_argument("id"); h.add_argument("--area", required=True); h.add_argument("--tag")
    h.add_argument("--text")
    args = p.parse_args(argv)
    try:
        if args.cmd == "add":
            then = [json.loads(t) for t in args.then]
            if not all(isinstance(c, list) and all(isinstance(x, str) for x in c) for c in then):
                raise Failed("--then takes a JSON list of strings")
            print(add(args.text, then))
        else:
            print(accept_hint(args.id, args.area, args.tag, args.text))
    except (Failed, json.JSONDecodeError) as e:
        print(f"compress: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
