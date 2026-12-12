"""Problems: what went wrong in the project's machinery (a red flag a person must see), written by any script.
Studio shows the open ones on its Problems tab. Run through `python _echo/echo.py run problems ...`.

  add TEXT [--source S] [--task ID] [--echo] [--kind K]
                                      record a problem; prints its id. --echo: echo itself failed (its runner, a
                                      pipeline step, a skill, a default; not the project's own code). --kind: what
                                      failed, the same for every occurrence ("ttl-missed"): the title of its report;
                                      without it the title is the text's first line
  list [--all] [--echo] [--json]      open problems (--all: closed too; --echo: only echo's), newest first
  close ID... | --all                 a person saw to them
  send [--repo OWNER/NAME] [--yes IDS]
                                      echo's open problems not sent yet (a closed one is never sent), one report each
                                      on echo's repository via gh: a comment on an open issue with the same title,
                                      else a new issue. Without --yes it only shows the reports and their ids: nothing
                                      leaves this machine until the owner says so; then `--yes 3,5` sends exactly the
                                      ids the owner read. --yes asks a terminal (the owner's); without one it needs
                                      ECHO_OWNER=1, which an agent sets only when the owner told it to send.
                                      Repository: _echo/config.json problems.echo_repo (default xacce/echo), --repo
                                      overrides. Redacted: the project's folders, the home folder, token shapes and
                                      token=/password= pairs. NOT redacted: other paths, the project's folder name
                                      (sent as "project:"), anything else the text says: read the preview.

From Python (scripts in _echo/scripts): `import problems; problems.add("text", source="runner", task=12, echo=True, kind="ttl-missed")`.
Kept in the main checkout, `_echo/problems/problems.db` (not in git), shared by every worktree.
"""
import argparse
import functools
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = """
CREATE TABLE IF NOT EXISTS problems (id INTEGER PRIMARY KEY, time TEXT NOT NULL, source TEXT NOT NULL,
    task INTEGER, text TEXT NOT NULL, closed TEXT, echo INTEGER NOT NULL DEFAULT 0, sent TEXT,
    kind TEXT);
"""
COLUMNS = {"echo": "INTEGER NOT NULL DEFAULT 0", "sent": "TEXT", "kind": "TEXT"}  # added to a db made before them
ECHO_REPO = "xacce/echo"  # where echo is developed; a project overrides it in _echo/config.json
LABEL = "from-consumer"


def main_checkout(cwd: Path) -> Path:
    """The folder's main checkout, asked of git once per folder in a process: every record, list and report needs it,
    and a long-lived caller (the runner, at every launch) would start a git process each time."""
    return Path(_main_checkout(str(cwd)))


@functools.lru_cache(maxsize=None)
def _main_checkout(cwd: str) -> str:
    r = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8")
    if r.returncode != 0 or not r.stdout:
        return cwd
    return r.stdout.splitlines()[0].split(" ", 1)[1]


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


def add(text: str, source: str = "", task: int | None = None, root: Path | None = None, echo: bool = False,
        kind: str | None = None) -> int:
    """Records a problem; never raises (a broken record must not break the script that found the problem).
    echo: the failure is echo's own, not the project's. kind: what failed, the same for every occurrence (the text
    holds the task, the minutes, the output): it titles the report, so the same failure of every consumer lands in
    one issue."""
    try:
        with connect(root) as c:
            cur = c.execute("INSERT INTO problems (time, source, task, text, echo, kind) VALUES (?, ?, ?, ?, ?, ?)",
                            (datetime.now(timezone.utc).isoformat(timespec="seconds"), source or "?", task, text,
                             int(echo), kind))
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
    """Echo's open problems not sent yet, oldest first (a problem closed before it was sent is never sent)."""
    return [r for r in reversed(items(False, root, echo=True)) if not r["sent"]]


def echo_repo(root: Path) -> str:
    """Where echo is developed: `{"problems": {"echo_repo": "OWNER/NAME"}}` in _echo/config.json (a fork, a mirror)."""
    try:
        cfg = json.loads((main_checkout(root) / "_echo" / "config.json").read_text(encoding="utf-8-sig"))
        return str((cfg.get("problems") or {}).get("echo_repo") or ECHO_REPO)
    except (OSError, ValueError, AttributeError):
        return ECHO_REPO


def echo_version(root: Path) -> str:
    try:
        return (main_checkout(root) / "_echo" / "VERSION").read_text(encoding="utf-8").strip() or "?"
    except OSError:
        return "?"


def bundle_versions(root: Path) -> str:
    """The installed bundles with their versions: the failing thing is usually a bundle."""
    try:
        data = json.loads((main_checkout(root) / "_echo" / "bundles.json").read_text(encoding="utf-8-sig"))
        found = [f"{n} {b['version']}" for n, b in sorted(data.items()) if isinstance(b, dict) and b.get("version")]
        return ", ".join(found) or "?"
    except (OSError, ValueError, AttributeError):
        return "?"


SECRETS = [  # the shapes of tokens and keys that commands print
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
               r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{12,}"),
]
SECRET_PAIR = re.compile(r"(?i)\b([\w.-]*(?:token|secret|passw(?:or)?d|api[_-]?key|authorization)[\w.-]*)(\s*[=:]\s*)(\S+)")


def redact(text: str, root: Path) -> str:
    """What leaves the machine carries no paths of the owner and no obvious secrets: the project's folders become
    <project>, the home folder ~, token shapes and `token=...` pairs <redacted>. The owner still reads the report."""
    root = Path(root)
    folders = [(root, "<project>"), (main_checkout(root), "<project>"), (Path.home(), "~")]
    for path, name in sorted(folders, key=lambda f: -len(str(f[0]))):
        forms = {str(path), path.as_posix()}
        if path.drive:  # Git Bash writes the drive as /c/...
            forms.add("/" + path.drive[0].lower() + path.as_posix()[len(path.drive):])
        for form in sorted(forms, key=len, reverse=True):
            text = re.sub(re.escape(form), name, text, flags=re.IGNORECASE if os.name == "nt" else 0)
    for rx in SECRETS:
        text = rx.sub("<redacted>", text)
    return SECRET_PAIR.sub(lambda m: m.group(1) + m.group(2) + "<redacted>", text)


def issue(row: dict, root: Path) -> tuple[str, str]:
    """Title and body of one report for echo's repository. Only what the record says, redacted, with where it
    happened: the owner reads it before it goes."""
    text = redact(row["text"].strip(), root)
    what = redact(row["kind"], root) if row["kind"] else (text.splitlines() or ["?"])[0][:80]
    title = f"echo failure [{redact(row['source'], root)}]: {what}"
    project = main_checkout(root).name
    head = [f"project: {project}", f"echo: {echo_version(root)}", f"bundles: {bundle_versions(root)}",
            f"python: {platform.python_version()}, {platform.platform()}", f"source: {redact(row['source'], root)}",
            f"recorded: {row['time']}"]
    if row["task"]:
        head.append(f"task: #{row['task']}")
    head.append(f"problem: {project}#{row['id']}")  # tells the maintainer one consumer's reports apart
    return title, chr(10).join(head) + chr(10) * 2 + text


class GhError(Exception):
    pass


def gh(args: list[str], root: Path) -> str:
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", cwd=root)
    except FileNotFoundError:
        raise GhError("gh (GitHub CLI) is not installed or not on PATH: install it and run `gh auth login`")
    if r.returncode != 0:
        raise GhError(f"gh {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def open_report(repo: str, title: str, body: str, root: Path, seen: dict[str, str]) -> str:
    """The url of the issue for this report: an open issue with the same title (from another consumer, or from a
    run that died before it marked the record) gets the report as a comment; otherwise a new one is opened."""
    url = seen.get(title)
    if not url:
        found = json.loads(gh(["issue", "list", "--repo", repo, "--state", "open", "--search", f"{title} in:title",
                               "--json", "title,url", "--limit", "30"], root) or "[]")
        url = next((i["url"] for i in found if i["title"] == title), "")
    if url:
        gh(["issue", "comment", url, "--body", body], root)
    else:
        create = ["issue", "create", "--repo", repo, "--title", title, "--body", body]
        try:
            url = gh(create + ["--label", LABEL], root)
        except GhError as e:
            if "label" not in str(e).lower():
                raise
            url = gh(create, root)  # the repository has no such label
    seen[title] = url
    return url


def claim(pid: int, root: Path, release: bool = False) -> bool:
    """Marks the problem sent before gh is called, so two `send` at once cannot both open it (False: it was taken);
    release: gh failed, it is unsent again. A crash between the claim and gh's answer leaves it marked sent."""
    with connect(root) as c:
        if release:
            return c.execute("UPDATE problems SET sent=NULL WHERE id=?", (pid,)).rowcount == 1
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return c.execute("UPDATE problems SET sent=? WHERE id=? AND sent IS NULL", (at, pid)).rowcount == 1


def send(repo: str | None = None, yes: list[int] | None = None, root: Path | None = None) -> tuple[int, str]:
    """(count, text): one report per problem. yes None: nothing leaves the machine, the text is what the owner reads
    and the command to run. yes = the ids the owner read: exactly those are sent (an id that is not an unsent echo
    problem refuses the whole send: a problem recorded after the preview goes out only after its own preview).
    count -1: refused or failed (no gh, gh refused); what was not sent stays unsent."""
    root = Path(root or Path.cwd())
    repo = repo or echo_repo(root)
    rows = unsent(root)
    nl = chr(10)
    if yes is None:
        if not rows:
            return 0, "no echo problems to send"
        reports = [(r["id"], *issue(r, root)) for r in rows]
        shown = (nl * 2).join(f"#{i}: {title}{nl}{body}" for i, title, body in reports)
        ids = ",".join(str(r["id"]) for r in rows)
        return 0, (f"would open {len(rows)} issue{'s' * (len(rows) != 1)} on {repo} (or comment on an open one with "
                   f"the same title):{nl * 2}{shown}{nl * 2}The project's folder name and any path outside the project and "
                   f"the home folder go out as they are. Nothing sent. Only the owner's word sends exactly these "
                   f"(the owner runs it in a terminal; an agent needs ECHO_OWNER=1, set only when the owner said so): "
                   f"python _echo/echo.py run problems send --yes {ids}")
    by_id = {r["id"]: r for r in rows}
    bad = sorted(set(yes) - set(by_id))
    if not yes:
        return -1, "refused, nothing sent: --yes takes the ids the owner read in the preview"
    if bad:
        return -1, (f"refused, nothing sent: {', '.join('#' + str(i) for i in bad)} not among the unsent echo problems "
                    "(closed, sent already, or recorded after the preview); run `send` for a new preview")
    sent, urls, seen = 0, [], {}
    for i in sorted(set(yes)):
        title, body = issue(by_id[i], root)
        if not claim(i, root):  # another `send` took it between the check and now
            continue
        try:
            url = open_report(repo, title, body, root, seen)
        except GhError as e:
            claim(i, root, release=True)
            return -1, f"{e} ({sent} sent, the rest kept unsent)"
        except BaseException:
            claim(i, root, release=True)
            raise
        sent += 1
        urls.append(url)
    return sent, f"sent {sent} to {repo}:{nl}" + nl.join(urls)


def close(ids: list[int] | None, root: Path | None = None) -> int:
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with connect(root) as c:
        if ids is None:
            return c.execute("UPDATE problems SET closed=? WHERE closed IS NULL", (at,)).rowcount
        return sum(c.execute("UPDATE problems SET closed=? WHERE id=? AND closed IS NULL", (at, i)).rowcount
                   for i in ids)


def at_terminal() -> bool:
    """stdin is a person's terminal (not a pipe, not the null device: on Windows `isatty` says yes to NUL)."""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt
    try:
        return bool(ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(sys.stdin.fileno()),
                                                          ctypes.byref(ctypes.c_uint32())))
    except (OSError, ValueError):
        return False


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
    s.add_argument("--kind", help="what failed, the same for every occurrence: the title of its report")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("list")
    s.add_argument("--all", action="store_true")
    s.add_argument("--echo", action="store_true", help="only echo's problems")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("send")
    s.add_argument("--repo", help=f"OWNER/NAME of echo's repository (default: _echo/config.json problems.echo_repo, "
                                  f"else {ECHO_REPO})")
    s.add_argument("--yes", metavar="IDS", help="the ids the owner read in the preview, comma separated")
    s = sub.add_parser("close")
    s.add_argument("ids", nargs="*", type=int)
    s.add_argument("--all", action="store_true")
    s.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    root = Path.cwd()
    if a.cmd == "add":
        pid = add(a.text, a.source or "cli", a.task, root, a.echo, a.kind)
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
        try:
            ids = None if a.yes is None else [int(x) for x in a.yes.replace(" ", "").split(",") if x]
        except ValueError:
            p.error("send --yes: ids like 3,5, the ones the preview printed")
        if ids is not None and not at_terminal() and os.environ.get("ECHO_OWNER") != "1":
            print("refused, nothing sent: --yes is the owner's. Run it in a terminal; an agent the owner told to send "
                  "sets ECHO_OWNER=1 for the command")
            return 1
        n, text = send(a.repo, ids, root)
        print(text)
        return 1 if n < 0 else 0
    if not a.ids and not a.all:
        p.error("close: give ids or --all")
    n = close(None if a.all else a.ids, root)
    print(json.dumps({"closed": n}) if a.json else f"{n} closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
