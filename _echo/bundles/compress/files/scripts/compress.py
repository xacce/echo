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
(fields area, tag, file, worktree; it reads the text from the worktree that changed and sets the result back into
that worktree's file — the runner starts it in its own checkout, which may be another worktree), or a `keys` task
when the change comes from a compress task (ECHO_COMPRESSED in the environment) or the text is gone.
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


def echo(*args: str, compressed: bool = False, root: Path | None = None) -> str:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", **({COMPRESSED: "1"} if compressed else {})}
    for k in ("ECHO_TASK_SCOPE", "ECHO_ROOT"):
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
    tid = tasks("add", title or f"compress: {' '.join(text.split())[:60]}", "--type", "compress", "--body", text,
                "--field", f"then={json.dumps(then, ensure_ascii=False)}",
                "--field", f"worktree={json.dumps(str(project().root))}")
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
    want = {"area": area, "tag": tag or None, "worktree": str(project().root)}
    kind = "keys"
    if not os.environ.get(COMPRESSED) and file_text(project(), rel, area, tag or None):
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
    try:
        if task["type"] == "compress":
            m = re.findall(r"<<<TEXT\n(.*?)\nTEXT>>>", log_of(run), re.S)
            if not m:
                raise Failed("the model gave no <<<TEXT block (see the run log)")
            text = m[-1].strip()
            tasks("section", tid, "result", text)
            then = task["fields"].get("then") or []
            proj = project_of(task["fields"])
            if knowledge_task(task):
                f = task["fields"]
                head = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT
                given = Path(run["log"]).with_suffix(".prompt.md").read_text(encoding="utf-8")[len(head):]
                if file_text(proj, f["file"], f["area"], f["tag"]).strip() == given.strip():  # else a newer task does it
                    name = Path(f["file"]).relative_to("_echo/knowledge").as_posix()
                    then = [["set", f["area"], "{text}", "--file", name, "--ref", f"compress:{tid}"]
                            + (["--tag", f["tag"]] if f["tag"] else [])]
            for cmd in then:
                echo(*[a.replace("{text}", text) for a in cmd], compressed=True, root=proj.root)
            tasks("move", tid, "done")
            return
        f = task["fields"]
        proj = project_of(f)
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
    if not hasattr(gitinfo, "worktree"):  # a bundle newer than the core: say what to do, never a traceback
        print("echo's core is older than this bundle: `python echo.py install <project>` first, then "
              "`python _echo/echo.py bundle upgrade`", file=sys.stderr)
        return 1
    if argv[:1] in (["prepare"], ["finish"]):
        data = json.loads(sys.stdin.read())
        if argv[0] == "prepare":
            print(json.dumps(prepare(data["task"])))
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
