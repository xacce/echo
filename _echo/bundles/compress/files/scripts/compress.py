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
(fields area, tag, file, worktree, reservation; it reads the text from the worktree that changed and sets the result
back into that worktree's file — the runner starts it in its own checkout, which may be another worktree), or a
`keys` task when the change comes from a compress task (ECHO_COMPRESSED in the environment) or the text is gone.
A slot's reservation (slots.py's holder file) goes into the task's fields and its dedup: a task queued in a slot
that was released and reserved for another task is blocked before it reads or writes, with how to requeue it. A
file-writing task from an older compress carries no worktree: it is blocked too, never run in the runner's checkout.
The tasks bring their own model (`own_model` in tasks.d/compress.json): the tier junior.
Settings: "compress" in _echo/config.json: agent and model together (instead of the tier junior), effort.
"""
import argparse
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
from echo_lib import gitinfo  # noqa: E402
from echo_lib.project import Project  # noqa: E402
from tasks_lib.store import TaskError  # noqa: E402  (bundle tasks, through runner)
from tasks_lib.tiers import resolve  # noqa: E402

PROMPTS = HERE / "prompts"
SPLIT = "\n\n---\n\n"
COMPRESSED = "ECHO_COMPRESSED"  # set while a compress task runs its commands: their `set` is compressed already


class Failed(Exception):
    pass


def project() -> Project:
    return Project(gitinfo.worktree())  # the worktree this script serves: a slot's knowledge is the slot's


def project_of(fields: dict) -> Project:
    """The checkout a task's text belongs to: the worktree that made it (a slot's, never the runner's own)."""
    root = fields.get("worktree")
    return Project(Path(root)) if root else project()


SLOT_HOLDER = "echo-slots"  # slots.py's reservation lock: <git-common-dir>/echo-slots/<n>.json


def _git_out(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        return ""
    return r.stdout if r.returncode == 0 else ""


def _same_path(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def slot_reservation(root: Path) -> str | None:
    """The slot reservation `root` is in, as slots.py records it in the slot's lock file; None when `root` is no slot;
    "free" for a slot folder nobody holds. A slots.py slot is `<main>.slots/<n>`, and its holder file is written on
    reserve and deleted on release: its content tells one reservation from the next one at the same folder."""
    root = Path(root).resolve()
    first = (_git_out(root, "worktree", "list", "--porcelain").splitlines() or [""])[0]
    if not first.startswith("worktree "):
        return None
    main = Path(first.split(" ", 1)[1])
    if not root.name.isdigit() or not _same_path(root.parent, main.parent / f"{main.name}.slots"):
        return None
    common = _git_out(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    if not common:
        return None
    holder = Path(common) / SLOT_HOLDER / f"{root.name}.json"
    if not holder.exists():
        return "free"
    try:
        return json.dumps(json.loads(holder.read_text(encoding="utf-8")), sort_keys=True, separators=(",", ":"))
    except (OSError, ValueError):
        return None  # unreadable: no reservation to trust


def work_facts(proj: Project) -> dict:
    """The fields that tie a task to the checkout that made it: the worktree, and a slot's reservation. A slot is
    handed to another task while its path stays: the reservation says which one queued the task."""
    facts = {"worktree": str(proj.root)}
    reservation = slot_reservation(proj.root)
    if reservation is not None:
        facts["reservation"] = reservation
    return facts


def why_stale(fields: dict, writes: bool) -> str | None:
    """Why a queued task must not run now, or None. A task that writes files needs the checkout that queued it: one
    from an older compress (no `worktree`) or from a slot that was released and reserved again would read the text
    there now, or write knowledge nobody put there. A task that only keeps a result needs no checkout."""
    root = fields.get("worktree")
    if not root:
        if writes:
            return ("this task was queued by an older compress, before it recorded the checkout it belongs to: it "
                    "could read or write the runner's own checkout. Requeue it where the text is "
                    "(`python _echo/echo.py set ...` or `run compress add ...` in that checkout)")
        return None
    if not Path(root).exists():
        if writes:
            return (f"the checkout this task belongs to is gone ({root}). Requeue the compression where the text is "
                    "now")
        return None
    now = slot_reservation(Path(root))
    if now is None:
        return None  # not a slot: the path is the checkout itself
    slot = Path(root).name
    if fields.get("reservation") is None:
        if writes:
            return (f"slot {slot}: this task was queued by an older compress, before a slot's reservation was "
                    "recorded. Requeue it in the slot that holds the text")
        return None
    if fields["reservation"] != now:
        state = "is free now" if now == "free" else "holds another reservation now"
        return (f"slot {slot} {state}: the text this task was queued for is not there any more. Requeue the "
                "compression in the checkout that holds it now")
    return None


def writes_files(task: dict) -> bool:
    """Whether the task reads or writes the checkout's files: a knowledge compression, any `then`, or search keys."""
    return task["type"] == "keys" or "file" in task["fields"] or bool(task["fields"].get("then"))


def echo(*args: str, compressed: bool = False, root: Path | None = None) -> str:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", **({COMPRESSED: "1"} if compressed else {})}
    for k in ("ECHO_TASK_SCOPE", "ECHO_ROOT", "ECHO_PROJECT"):
        env.pop(k, None)
    r = subprocess.run([sys.executable, str(HERE.parent / "echo.py"), *args], cwd=root or project().root,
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

def add(text: str, then: list[list[str]], title: str = "") -> str:
    facts = work_facts(project())
    tid = tasks("add", title or f"compress: {' '.join(text.split())[:60]}", "--type", "compress", "--body", text,
                "--field", f"then={json.dumps(then, ensure_ascii=False)}",
                *[f for k, v in facts.items() for f in ("--field", f"{k}={json.dumps(v)}")])
    tasks("release", tid)
    return tid


def accept_hint(hid: str, area: str, tag: str | None, text: str | None) -> str:
    proj = project()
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
               f"accept hint {hid}: {area}" + (f" / {tag}" if tag else ""))


def file_text(proj: Project, rel: str, area: str, tag: str | None) -> str:
    path = proj.root / rel
    return changes._old_text([parse_md(path)], area, tag) if path.exists() else ""


def changed(area: str, tag: str, rel: str) -> None:
    # the worktree that changed: the runner starts the task in its own checkout, and the text is this worktree's
    proj = project()
    want = {"area": area, "tag": tag or None, **work_facts(proj)}
    kind = "keys"
    if not os.environ.get(COMPRESSED) and file_text(proj, rel, area, tag or None):
        kind, want["file"] = "compress", rel
    waiting = json.loads(tasks("list", "--type", kind, "--status", "draft", "--status", "open", "--json"))
    if any({k: t["fields"].get(k) for k in want} == want for t in waiting):
        return  # not started yet: it reads the text when it starts
    title = ("compress knowledge: " if kind == "compress" else "search keys: ") + area + (f" / {tag}" if tag else "")
    tid = tasks("add", title, "--type", kind, *[f for k, v in want.items() for f in ("--field", f"{k}={json.dumps(v)}")])
    tasks("release", tid)


def knowledge_task(task: dict) -> bool:
    return task["type"] == "compress" and "file" in task["fields"]


# --- the runner's type script ---

def prepare(task: dict) -> dict:
    f = task["fields"]
    stale = why_stale(f, writes_files(task))
    if stale:
        raise Failed(stale)
    if knowledge_task(task):
        text = file_text(project_of(f), f["file"], f["area"], f["tag"])
        prompt = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT + text
    elif task["type"] == "compress":
        text = next((s["text"] for s in task["sections"] if s["name"] == "description"), "")
        prompt = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT + text
    else:
        proj = project_of(f)
        text = search.section_text(proj, f["area"], f["tag"])
        prompt = (PROMPTS / "keys.md").read_text(encoding="utf-8") + SPLIT + search.key_message(proj, f["area"], f["tag"], text)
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
        stale = why_stale(f, writes_files(task))
        if stale:
            raise Failed(stale)
        if task["type"] == "compress":
            m = re.findall(r"<<<TEXT\n(.*?)\nTEXT>>>", log_of(run), re.S)
            if not m:
                raise Failed("the model gave no <<<TEXT block (see the run log)")
            text = m[-1].strip()
            tasks("section", tid, "result", text)
            then = f.get("then") or []
            proj = project_of(f)
            if knowledge_task(task):
                head = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT
                given = Path(run["log"]).with_suffix(".prompt.md").read_text(encoding="utf-8")[len(head):]
                if file_text(proj, f["file"], f["area"], f["tag"]).strip() == given.strip():  # else a newer task does it
                    name = Path(f["file"]).relative_to("_echo/knowledge").as_posix()
                    then = [["set", f["area"], "{text}", "--file", name, "--ref", f"compress:{tid}"]
                            + (["--tag", f["tag"]] if f["tag"] else [])]
            for cmd in then:  # the slot may have been handed on while the model ran: check before every write
                stale = why_stale(f, True)
                if stale:
                    raise Failed(stale)
                echo(*[a.replace("{text}", text) for a in cmd], compressed=True, root=proj.root)
            tasks("move", tid, "done")
            return
        proj = project_of(f)
        given = Path(run["log"]).with_suffix(".prompt.md").read_text(encoding="utf-8").split("\ntext:\n", 1)[1]
        got = search.parse_keys(log_of(run))
        if not got:
            raise Failed("the model gave no <<<KEYS block (see the run log)")
        if search.section_text(proj, f["area"], f["tag"]) == given:  # else a newer keys task does it
            stale = why_stale(f, True)  # check the reservation again, just before the write
            if stale:
                raise Failed(stale)
            search.save_keys(proj, f["area"], f["tag"], given, got)
        tasks("section", tid, "result", ", ".join(got))
        tasks("move", tid, "done")
    except Failed as e:
        tasks("move", tid, "blocked", "--reason", str(e)[-500:])


def main(argv: list[str]) -> int:
    if not hasattr(gitinfo, "worktree"):  # a bundle newer than the core: say what to do, never a traceback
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
        changed(argv[1], argv[2], argv[3])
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
