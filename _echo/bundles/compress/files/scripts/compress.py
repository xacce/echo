"""Knowledge set into the catalog is compressed by a cheap model, then gets its search keys: both are tasks the
runner runs.

    compress.py changed AREA TAG PATH REF     echo:knowledge-changed: a `compress` task and a `keys` task after it
    compress.py prepare|finish                the runner's type script for `compress` and `keys` (JSON on stdin)

compress: the model rewrites the text of one knowledge file's section (prompts/compress.md); `finish` puts it back
with `set` (ref `compress #ID`, which makes no new tasks) unless the text changed meanwhile or got no shorter.
keys: the model writes the search keys of the section, all files merged (prompts/keys.md), into
_echo/search/keys.json, unless the text changed meanwhile.
Settings: "compress" in _echo/config.json: agent (claude), model (haiku), effort.
"""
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
REF = "compress #"
OPEN = ("draft", "open")


def project() -> Project:
    return Project(Path(os.environ.get("ECHO_ROOT") or HERE.parent.parent))


def tasks(*args: str) -> str:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.pop("ECHO_TASK_SCOPE", None)
    r = subprocess.run([sys.executable, str(HERE.parent / "echo.py"), "run", "tasks", *args], cwd=project().root,
                       capture_output=True, text=True, encoding="utf-8", env=env)
    if r.returncode != 0:
        raise SystemExit(f"tasks {' '.join(args[:2])}: {(r.stdout + r.stderr).strip()}")
    return r.stdout.strip()


def config() -> dict:
    p = project().echo_dir / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8-sig")).get("compress", {}) if p.exists() else {}
    return {"agent": cfg.get("agent", "claude"), "model": cfg.get("model", "haiku"), "effort": cfg.get("effort")}


def file_text(proj: Project, area: str, tag: str | None, path: str) -> str:
    p = proj.root / path
    return changes._old_text([parse_md(p)], area, tag) if p.exists() else ""


def changed(area: str, tag: str, path: str, ref: str) -> None:
    if ref.startswith(REF):
        return  # our own compressed text
    tag = tag or None
    want = {"area": area, "tag": tag, "path": path}
    waiting = json.loads(tasks("list", "--type", "compress", *[f for s in OPEN for f in ("--status", s)], "--json"))
    if any({k: t["fields"].get(k) for k in want} == want for t in waiting):
        return  # not started yet: it reads the text when it starts
    fields = [f for k, v in want.items() for f in ("--field", f"{k}={json.dumps(v)}")]
    name = f"{area}" + (f" / {tag}" if tag else "")
    cid = tasks("add", f"compress knowledge: {name}", "--type", "compress", *fields)
    kid = tasks("add", f"search keys: {name}", "--type", "keys", "--dep", cid, *fields[:4])
    tasks("release", kid)


def output(run: dict, start: str, end: str) -> str | None:
    log = Path(run["log"])
    m = re.findall(rf"{start}\n(.*?)\n{end}", log.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n"),
                   re.S) if log.exists() else []
    return m[-1].strip() if m else None


def given(run: dict) -> str:
    """The text the model was given: after the prompt."""
    return Path(run["log"]).with_suffix(".prompt.md").read_text(encoding="utf-8").split(SPLIT, 1)[1]


def done(tid: int, result: str) -> None:
    tasks("section", str(tid), "result", result)
    tasks("move", str(tid), "done")


def prepare(data: dict) -> dict:
    proj, f = project(), data["task"]["fields"]
    if data["task"]["type"] == "compress":
        text = file_text(proj, f["area"], f["tag"], f["path"])
        prompt = (PROMPTS / "compress.md").read_text(encoding="utf-8") + SPLIT + text
    else:
        text = search.section_text(proj, f["area"], f["tag"])
        prompt = (PROMPTS / "keys.md").read_text(encoding="utf-8") + SPLIT + search.key_message(proj, f["area"], f["tag"], text)
    cfg = config()
    return {"input": prompt, "agent": cfg["agent"], "model": cfg["model"], "effort": cfg["effort"],
            "cwd": tempfile.gettempdir()}


def finish(data: dict) -> None:
    proj, task, run = project(), data["task"], data["run"]
    tid, f = task["id"], task["fields"]
    if task["type"] == "compress":
        old = given(run)
        new = output(run, "<<<TEXT", "TEXT>>>")
        if new is None:
            tasks("move", str(tid), "blocked", "--reason", "the model gave no <<<TEXT block (see the run log)")
        elif file_text(proj, f["area"], f["tag"], f["path"]) != old:
            done(tid, "the text changed meanwhile: left as it is")
        elif len(new) >= len(old):
            done(tid, f"no shorter ({len(old)} -> {len(new)} chars): left as it is")
        else:
            file = (proj.root / f["path"]).relative_to(proj.knowledge_dir).as_posix()
            changes.set_text(proj, f["area"], f["tag"], new, ref=f"{REF}{tid}", file=file)
            done(tid, f"compressed {len(old)} -> {len(new)} chars")
        return
    text = given(run).split("\ntext:\n", 1)[1]
    got = search.parse_keys(Path(run["log"]).read_text(encoding="utf-8", errors="replace"))
    if not got:
        tasks("move", str(tid), "blocked", "--reason", "the model gave no <<<KEYS block (see the run log)")
    elif search.section_text(proj, f["area"], f["tag"]) != text:
        done(tid, "the text changed meanwhile: no keys")
    else:
        search.save_keys(proj, f["area"], f["tag"], text, got)
        done(tid, f"{len(got)} keys: {', '.join(got)}")


def main(argv: list[str]) -> int:
    if argv[:1] == ["changed"]:
        changed(*argv[1:5])
    elif argv[:1] == ["prepare"]:
        print(json.dumps(prepare(json.loads(sys.stdin.read()))))
    elif argv[:1] == ["finish"]:
        finish(json.loads(sys.stdin.read()))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
