"""Problems: what went wrong in the project's machinery (a red flag a person must see), written by any script.
Studio shows the open ones in red at the top. Run through `python _echo/echo.py run problems ...`.

  add TEXT [--source S] [--task ID] [--echo]
                                      record a problem; prints its id. --echo: echo itself failed (its runner, a
                                      pipeline step, a skill, a default; not the project's own code)
  list [--all] [--echo] [--json]      open problems (--all: closed too; --echo: only echo's), newest first
  close ID... | --all                 a person saw to them
  send [--repo OWNER/NAME] [--yes]    echo's open problems not sent yet, one issue each on echo's repository via gh.
                                      Without --yes it only shows the issues: nothing leaves this machine until the
                                      owner says so; then run it with --yes

From Python (scripts in _echo/scripts): `import problems; problems.add("text", source="runner", task=12, echo=True)`.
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
    task INTEGER, text TEXT NOT NULL, closed TEXT, echo INTEGER NOT NULL DEFAULT 0, sent TEXT);
"""
COLUMNS = {"echo": "INTEGER NOT NULL DEFAULT 0", "sent": "TEXT"}  # added to a db made before them
ECHO_REPO = "xacce/echo"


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
    have = {r["name"] for r in c.execute("PRAGMA table_info(problems)")}
    for name, kind in COLUMNS.items():
        if name not in have:
            try:
                c.execute(f"ALTER TABLE problems ADD COLUMN {name} {kind}")
            except sqlite3.OperationalError:  # another process added it first
                pass
    c.commit()
    return c


def add(text: str, source: str = "", task: int | None = None, root: Path | None = None, echo: bool = False) -> int:
    """Records a problem; never raises (a broken record must not break the script that found the problem).
    echo: the failure is echo's own, not the project's."""
    try:
        with connect(root) as c:
            cur = c.execute("INSERT INTO problems (time, source, task, text, echo) VALUES (?, ?, ?, ?, ?)",
                            (datetime.now(timezone.utc).isoformat(timespec="seconds"), source or "?", task, text,
                             int(echo)))
            return cur.lastrowid
    except (sqlite3.Error, OSError) as e:
        print(f"problems: not recorded ({e}): {text}", file=sys.stderr)
        return 0


def items(all_: bool = False, root: Path | None = None, echo: bool = False) -> list[dict]:
    where = ([] if all_ else ["closed IS NULL"]) + (["echo=1"] if echo else [])
    with connect(root) as c:
        rows = c.execute("SELECT * FROM problems" + (" WHERE " + " AND ".join(where) if where else "")
                         + " ORDER BY id DESC")
        return [dict(r) for r in rows]


def unsent(root: Path | None = None) -> list[dict]:
    """Echo's open problems not sent yet, oldest first."""
    return [r for r in reversed(items(False, root, echo=True)) if not r["sent"]]


def echo_version(root: Path) -> str:
    try:
        return (main_checkout(root) / "_echo" / "VERSION").read_text(encoding="utf-8").strip() or "?"
    except OSError:
        return "?"


def issue(row: dict, project: str, version: str) -> tuple[str, str]:
    """Title and body of one report for echo's repository. Only what the record says; the owner reads it before it goes."""
    first = row["text"].strip().splitlines()[0] if row["text"].strip() else "?"
    title = f"echo failure [{row['source']}]: {first[:80]}"
    head = [f"project: {project}", f"echo: {version}", f"source: {row['source']}", f"recorded: {row['time']}"]
    if row["task"]:
        head.append(f"task: #{row['task']}")
    return title, chr(10).join(head) + chr(10) * 2 + row["text"]


def send(repo: str = ECHO_REPO, yes: bool = False, root: Path | None = None) -> tuple[int, str]:
    """(count, text): one issue per problem. Without yes nothing leaves the machine: the text is what would be opened.
    count -1: it failed (no gh, gh refused); the problems it did not send stay unsent."""
    root = root or Path.cwd()
    rows = unsent(root)
    if not rows:
        return 0, "no echo problems to send"
    project, version = main_checkout(root).name, echo_version(root)
    reports = [(r, *issue(r, project, version)) for r in rows]
    nl = chr(10)
    if not yes:
        shown = (nl * 2).join(f"{title}{nl}{body}" for _, title, body in reports)
        return 0, (f"would open {len(reports)} issue{'s' * (len(reports) != 1)} on {repo}:{nl * 2}{shown}{nl * 2}"
                   "Nothing sent. When the owner agrees: python _echo/echo.py run problems send --yes")
    sent, urls = 0, []
    for row, title, body in reports:
        try:
            r = subprocess.run(["gh", "issue", "create", "--repo", repo, "--title", title, "--body", body],
                               capture_output=True, text=True, encoding="utf-8", cwd=root)
        except FileNotFoundError:
            return -1, (f"gh (GitHub CLI) is not installed or not on PATH ({sent} sent, the rest kept): "
                        "install gh, run `gh auth login`, send again")
        if r.returncode != 0:
            return -1, (f"gh issue create failed: {(r.stderr or r.stdout).strip()} "
                        f"({sent} sent, the rest kept to send again)")
        with connect(root) as c:
            c.execute("UPDATE problems SET sent=? WHERE id=?",
                      (datetime.now(timezone.utc).isoformat(timespec="seconds"), row["id"]))
        sent += 1
        urls.append(r.stdout.strip())
    return sent, f"sent {sent} to {repo}:{nl}" + nl.join(urls)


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
    s.add_argument("--echo", action="store_true", help="echo itself failed, not the project's code")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("list")
    s.add_argument("--all", action="store_true")
    s.add_argument("--echo", action="store_true", help="only echo's problems")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("send")
    s.add_argument("--repo", default=ECHO_REPO)
    s.add_argument("--yes", action="store_true", help="the owner agreed to send")
    s = sub.add_parser("close")
    s.add_argument("ids", nargs="*", type=int)
    s.add_argument("--all", action="store_true")
    s.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    root = Path.cwd()
    if a.cmd == "add":
        pid = add(a.text, a.source or "cli", a.task, root, a.echo)
        print(json.dumps({"id": pid}) if a.json else pid)
        return 0 if pid else 1
    if a.cmd == "list":
        rows = items(a.all, root, a.echo)
        if a.json:
            print(json.dumps(rows, ensure_ascii=False, indent=1))
        else:
            for r in rows:
                task = f" #{r['task']}" if r["task"] else ""
                marks = (" echo" if r["echo"] else "") + (" sent" if r["sent"] else "") + (" closed" if r["closed"] else "")
                print(f"{r['id']} {r['time']} [{r['source']}{task}]{marks} {r['text']}")
            print(f"{len(rows)} problem{'s' * (len(rows) != 1)}")
        return 0
    if a.cmd == "send":
        n, text = send(a.repo, a.yes, root)
        print(text)
        return 1 if n < 0 else 0
    if not a.ids and not a.all:
        p.error("close: give ids or --all")
    n = close(None if a.all else a.ids, root)
    print(json.dumps({"closed": n}) if a.json else f"{n} closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
