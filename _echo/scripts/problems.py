"""Problems: what went wrong in the project's machinery (a red flag a person must see), written by any script.
Studio shows the open ones in red at the top. Run through `python _echo/echo.py run problems ...`.

  add TEXT [--source S] [--task ID]   record a problem; prints its id
  list [--all] [--json]               open problems (--all: closed too), newest first
  close ID... | --all                 a person saw to them

From Python (scripts in _echo/scripts): `import problems; problems.add("text", source="runner", task=12)`.
Kept in the main checkout, `_echo/problems/problems.db` (not in git), shared by every worktree.
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = """
CREATE TABLE IF NOT EXISTS problems (id INTEGER PRIMARY KEY, time TEXT NOT NULL, source TEXT NOT NULL,
    task INTEGER, text TEXT NOT NULL, closed TEXT);
"""


def main_checkout(cwd: Path) -> Path:
    r = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8")
    if r.returncode != 0 or not r.stdout:
        return cwd
    return Path(r.stdout.splitlines()[0].split(" ", 1)[1])


def connect(root: Path | None = None) -> sqlite3.Connection:
    base = root or Path(os.environ.get("ECHO_ROOT") or HERE.parent.parent)
    d = main_checkout(base) / "_echo" / "problems"
    d.mkdir(parents=True, exist_ok=True)
    ignore = d / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    c = sqlite3.connect(d / "problems.db", timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def add(text: str, source: str = "", task: int | None = None, root: Path | None = None) -> int:
    """Records a problem; never raises (a broken record must not break the script that found the problem)."""
    try:
        with connect(root) as c:
            cur = c.execute("INSERT INTO problems (time, source, task, text) VALUES (?, ?, ?, ?)",
                            (datetime.now(timezone.utc).isoformat(timespec="seconds"), source or "?", task, text))
            return cur.lastrowid
    except (sqlite3.Error, OSError) as e:
        print(f"problems: not recorded ({e}): {text}", file=sys.stderr)
        return 0


def items(all_: bool = False, root: Path | None = None) -> list[dict]:
    with connect(root) as c:
        rows = c.execute("SELECT * FROM problems" + ("" if all_ else " WHERE closed IS NULL") + " ORDER BY id DESC")
        return [dict(r) for r in rows]


def close(ids: list[int] | None, root: Path | None = None) -> int:
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with connect(root) as c:
        if ids is None:
            return c.execute("UPDATE problems SET closed=? WHERE closed IS NULL", (at,)).rowcount
        return sum(c.execute("UPDATE problems SET closed=? WHERE id=? AND closed IS NULL", (at, i)).rowcount
                   for i in ids)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="problems", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add")
    s.add_argument("text")
    s.add_argument("--source", default="")
    s.add_argument("--task", type=int)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("list")
    s.add_argument("--all", action="store_true")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("close")
    s.add_argument("ids", nargs="*", type=int)
    s.add_argument("--all", action="store_true")
    s.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    root = Path.cwd()
    if a.cmd == "add":
        pid = add(a.text, a.source or "cli", a.task, root)
        print(json.dumps({"id": pid}) if a.json else pid)
        return 0 if pid else 1
    if a.cmd == "list":
        rows = items(a.all, root)
        if a.json:
            print(json.dumps(rows, ensure_ascii=False, indent=1))
        else:
            for r in rows:
                task = f" #{r['task']}" if r["task"] else ""
                print(f"{r['id']} {r['time']} [{r['source']}{task}]{' closed' if r['closed'] else ''} {r['text']}")
            print(f"{len(rows)} problem{'s' * (len(rows) != 1)}")
        return 0
    if not a.ids and not a.all:
        p.error("close: give ids or --all")
    n = close(None if a.all else a.ids, root)
    print(json.dumps({"closed": n}) if a.json else f"{n} closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
