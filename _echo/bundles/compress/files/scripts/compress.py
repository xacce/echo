"""Compress: a cheap model rewrites a text as telegraphic fragments (prompts/compress.md) in a runner task; what
is done with the result is the caller's (`--then`). Knowledge that changed gets its search keys the same way.

    python _echo/echo.py run compress add TEXT [--then JSON ...]   a `compress` task; prints its id
    python _echo/echo.py run compress hint ID --area A [--tag T] [--text TEXT]
                    accept a hint: the area's text plus the hint (or TEXT, the whole new text, any language) is
                    compressed, `set`, the hint resolved as applied

`--then` is an echo command as a JSON list (`["set", "billing", "{text}", "--tag", "code"]`), run in order when
the text is compressed; `{text}` is the compressed text. A failed command blocks the task. The compressed text
is the task's `result` section.
Type script of `compress` and `keys` (registered in tasks.d/compress.json): `compress.py prepare|finish`.
Trigger echo:knowledge-changed (`compress.py changed AREA TAG PATH REF`): a `keys` task for the area and tag.
Settings: "compress" in _echo/config.json: agent (claude), model (haiku), effort.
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
from echo_lib.project import Project  # noqa: E402

PROMPTS = HERE / "prompts"
SPLIT = "\n\n---\n\n"


class Failed(Exception):
    pass


def project() -> Project:
    return Project(Path(os.environ.get("ECHO_ROOT") or HERE.parent.parent))


def echo(*args: str) -> str:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    for k in ("ECHO_TASK_SCOPE", "ECHO_ROOT"):
        env.pop(k, None)
    r = subprocess.run([sys.executable, str(HERE.parent / "echo.py"), *args], cwd=project().root,
                       capture_output=True, text=True, encoding="utf-8", env=env)
    if r.returncode != 0:
        raise Failed(f"{' '.join(args[:3])}: {(r.stdout + r.stderr).strip()}")
    return r.stdout.strip()


def tasks(*args: str) -> str:
    return echo("run", "tasks", *args)


def config() -> dict:
    p = project().echo_dir / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8-sig")).get("compress", {}) if p.exists() else {}
    return {"agent": cfg.get("agent", "claude"), "model": cfg.get("model", "haiku"), "effort": cfg.get("effort")}


# --- making tasks ---

def add(text: str, then: list[list[str]], title: str = "") -> str:
    tid = tasks("add", title or f"compress: {' '.join(text.split())[:60]}", "--type", "compress", "--body", text,
                "--field", f"then={json.dumps(then, ensure_ascii=False)}")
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
        target = changes._target(proj, area, None)
        old = changes._old_text([parse_md(target)], area, tag) if target.exists() else ""
        text = "\n".join(x for x in (old, json.loads(path.read_text(encoding="utf-8"))["text"]) if x)
    setter = ["set", area, "{text}", "--ref", f"hint:{hid}"] + (["--tag", tag] if tag else [])
    return add(text,
               [setter, ["hint", "resolve", hid, "applied", "compressed and set by the runner"]],
               f"accept hint {hid}: {area}" + (f" / {tag}" if tag else ""))


def changed(area: str, tag: str) -> None:
    want = {"area": area, "tag": tag or None}
    waiting = json.loads(tasks("list", "--type", "keys", "--status", "draft", "--status", "open", "--json"))
    if any({k: t["fields"].get(k) for k in want} == want for t in waiting):
        return  # not started yet: it reads the text when it starts
    tid = tasks("add", f"search keys: {area}" + (f" / {tag}" if tag else ""), "--type", "keys",
                *[f for k, v in want.items() for f in ("--field", f"{k}={json.dumps(v)}")])
    tasks("release", tid)


# --- the runner's type script ---

def prepare(task: dict) -> dict:
    if task["type"] == "compress":
        text = next((s["text"] for s in task["sections"] if s["name"] == "description"), "")
        prompt = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT + text
    else:
        proj, f = project(), task["fields"]
        text = search.section_text(proj, f["area"], f["tag"])
        prompt = (PROMPTS / "keys.md").read_text(encoding="utf-8") + SPLIT + search.key_message(proj, f["area"], f["tag"], text)
    cfg = config()
    return {"input": prompt, "agent": cfg["agent"], "model": cfg["model"], "effort": cfg["effort"],
            "cwd": tempfile.gettempdir()}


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
            for cmd in task["fields"].get("then") or []:
                echo(*[a.replace("{text}", text) for a in cmd])
            tasks("move", tid, "done")
            return
        proj, f = project(), task["fields"]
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
    if argv[:1] in (["prepare"], ["finish"]):
        data = json.loads(sys.stdin.read())
        if argv[0] == "prepare":
            print(json.dumps(prepare(data["task"])))
        else:
            finish(data["task"], data["run"])
        return 0
    if argv[:1] == ["changed"]:
        changed(argv[1], argv[2])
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
