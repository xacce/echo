"""Problems: what went wrong in the project's machinery (a red flag a person must see), recorded by any unit
(`echo_ext.problems.problems.add(api, ...)`) or the `problems add` command. Studio shows the open ones. Kept in the
clone store `problems` (sqlite, not in git), shared by every worktree of the clone."""
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS problems (id INTEGER PRIMARY KEY, time TEXT NOT NULL, source TEXT NOT NULL,
    task INTEGER, text TEXT NOT NULL, closed TEXT, echo INTEGER NOT NULL DEFAULT 0, sent TEXT, kind TEXT);
"""
LABEL = "from-consumer"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def db(api):
    c = sqlite3.connect(api.of("problems").store("problems").path / "problems.db", timeout=30)
    try:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA)
        with c:
            yield c
    finally:
        c.close()


def add(api, text: str, source: str = "", task: int | None = None, echo: bool = False,
        kind: str | None = None) -> int:
    """Records a problem; never raises (a broken record must not break what found the problem). echo: the failure
    is echo's own, not the project's. kind: what failed, the same for every occurrence (the text holds the task, the
    minutes, the output): it titles the report, so the same failure of every consumer lands in one issue."""
    try:
        with db(api) as c:
            return c.execute("INSERT INTO problems (time, source, task, text, echo, kind) VALUES (?, ?, ?, ?, ?, ?)",
                             (now(), source or "?", task, text, int(echo), kind)).lastrowid
    except (sqlite3.Error, OSError, api.EchoError) as e:
        print(f"problems: not recorded ({e}): {text}", file=sys.stderr)
        return 0


def items(api, all_: bool = False, echo: bool = False) -> list[dict]:
    where = ([] if all_ else ["closed IS NULL"]) + (["echo=1"] if echo else [])
    with db(api) as c:
        return [dict(r) for r in c.execute("SELECT * FROM problems" + (" WHERE " + " AND ".join(where) if where else "")
                                           + " ORDER BY id DESC")]


def unsent(api) -> list[dict]:
    """Echo's open problems not sent yet, oldest first (a problem closed before it was sent is never sent)."""
    return [r for r in reversed(items(api, False, echo=True)) if not r["sent"]]


def close(api, ids: list[int] | None) -> int:
    with db(api) as c:
        if ids is None:
            return c.execute("UPDATE problems SET closed=? WHERE closed IS NULL", (now(),)).rowcount
        return sum(c.execute("UPDATE problems SET closed=? WHERE id=? AND closed IS NULL", (now(), i)).rowcount
                   for i in ids)


# reports to echo's repository --------------------------------------------------------------------------------------

SECRETS = [  # the shapes of tokens and keys that commands print
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
               r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{12,}"),
]
SECRET_PAIR = re.compile(r"(?i)\b([\w.-]*(?:token|secret|passw(?:or)?d|api[_-]?key|authorization)[\w.-]*)(\s*[=:]\s*)(\S+)")


def main_checkout(api) -> Path:
    """The clone's main worktree (the common git dir's parent, unless the clone is bare)."""
    common = api.project.common_dir
    return common.parent if common.name == ".git" else api.project.root


def redact(api, text: str) -> str:
    """What leaves the machine carries no paths of the owner and no obvious secrets: the project's folders become
    <project>, the home folder ~, token shapes and `token=...` pairs <redacted>. The owner still reads the report."""
    folders = [(api.project.root, "<project>"), (main_checkout(api), "<project>"), (Path.home(), "~")]
    for path, name in sorted(folders, key=lambda f: -len(str(f[0]))):
        forms = {str(path), path.as_posix()}
        if path.drive:  # Git Bash writes the drive as /c/...
            forms.add("/" + path.drive[0].lower() + path.as_posix()[len(path.drive):])
        for form in sorted(forms, key=len, reverse=True):
            text = re.sub(re.escape(form), name, text, flags=re.IGNORECASE if os.name == "nt" else 0)
    for rx in SECRETS:
        text = rx.sub("<redacted>", text)
    return SECRET_PAIR.sub(lambda m: m.group(1) + m.group(2) + "<redacted>", text)


def versions(api) -> tuple[str, str]:
    """(echo's version, the units with their hashes): the set the project runs."""
    doc = json.loads(api.set.path.read_text(encoding="utf-8"))
    return doc["core"]["from"], ", ".join(f"{n} {e['hash'][:12]}" for n, e in sorted(doc["units"].items())) or "?"


def issue(api, row: dict) -> tuple[str, str]:
    """Title and body of one report for echo's repository. Only what the record says, redacted, with where it
    happened: the owner reads it before it goes."""
    text = redact(api, row["text"].strip())
    what = redact(api, row["kind"]) if row["kind"] else (text.splitlines() or ["?"])[0][:80]
    title = f"echo failure [{redact(api, row['source'])}]: {what}"
    project = main_checkout(api).name
    echo, units = versions(api)
    head = [f"project: {project}", f"echo: {echo}", f"units: {units}",
            f"python: {platform.python_version()}, {platform.platform()}", f"source: {redact(api, row['source'])}",
            f"recorded: {row['time']}"]
    if row["task"]:
        head.append(f"task: #{row['task']}")
    head.append(f"problem: {project}#{row['id']}")  # tells the maintainer one consumer's reports apart
    return title, "\n".join(head) + "\n\n" + text


class GhError(Exception):
    pass


def gh(api, args: list[str]) -> str:
    try:
        r = subprocess.run([*api.gh(), *args], capture_output=True, text=True, encoding="utf-8",
                           cwd=api.project.root)
    except FileNotFoundError:
        raise GhError("gh (GitHub CLI) is not installed or not on PATH: install it and run `gh auth login`")
    if r.returncode != 0:
        raise GhError(f"gh {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def open_report(api, repo: str, title: str, body: str, seen: dict[str, str]) -> str:
    """The url of the issue for this report: an open issue with the same title (from another consumer, or from a
    run that died before it marked the record) gets the report as a comment; otherwise a new one is opened."""
    url = seen.get(title)
    if not url:
        found = json.loads(gh(api, ["issue", "list", "--repo", repo, "--state", "open", "--search",
                                    f"{title} in:title", "--json", "title,url", "--limit", "30"]) or "[]")
        url = next((i["url"] for i in found if i["title"] == title), "")
    if url:
        gh(api, ["issue", "comment", url, "--body", body])
    else:
        create = ["issue", "create", "--repo", repo, "--title", title, "--body", body]
        try:
            url = gh(api, create + ["--label", LABEL])
        except GhError as e:
            if "label" not in str(e).lower():
                raise
            url = gh(api, create)  # the repository has no such label
    seen[title] = url
    return url


def claim(api, pid: int, release: bool = False) -> bool:
    """Marks the problem sent before gh is called, so two `send` at once cannot both open it (False: it was taken);
    release: gh failed, it is unsent again. A crash between the claim and gh's answer leaves it marked sent."""
    with db(api) as c:
        if release:
            return c.execute("UPDATE problems SET sent=NULL WHERE id=?", (pid,)).rowcount == 1
        return c.execute("UPDATE problems SET sent=? WHERE id=? AND sent IS NULL", (now(), pid)).rowcount == 1


def send(api, repo: str, yes: list[int] | None = None) -> tuple[int, str]:
    """(count, text): one report per problem. yes None: nothing leaves the machine, the text is what the owner reads
    and the command to run. yes = the ids the owner read: exactly those are sent (an id that is not an unsent echo
    problem refuses the whole send: a problem recorded after the preview goes out only after its own preview).
    count -1: refused or failed (no gh, gh refused); what was not sent stays unsent."""
    rows = unsent(api)
    if yes is None:
        if not rows:
            return 0, "no echo problems to send"
        shown = "\n\n".join(f"#{r['id']}: {title}\n{body}" for r in rows for title, body in [issue(api, r)])
        ids = ",".join(str(r["id"]) for r in rows)
        return 0, (f"would open {len(rows)} issue{'s' * (len(rows) != 1)} on {repo} (or comment on an open one with "
                   f"the same title):\n\n{shown}\n\nThe project's folder name and any path outside the project and "
                   f"the home folder go out as they are. Nothing sent. Only the owner's word sends exactly these "
                   f"(the owner runs it in a terminal; an agent needs ECHO_OWNER=1, set only when the owner said so): "
                   f"python _echo/client/echo.py problems send --yes {ids}")
    by_id = {r["id"]: r for r in rows}
    if not yes:
        return -1, "refused, nothing sent: --yes takes the ids the owner read in the preview"
    bad = sorted(set(yes) - set(by_id))
    if bad:
        return -1, (f"refused, nothing sent: {', '.join('#' + str(i) for i in bad)} not among the unsent echo problems "
                    "(closed, sent already, or recorded after the preview); run `send` for a new preview")
    sent, urls, seen = 0, [], {}
    for i in sorted(set(yes)):
        title, body = issue(api, by_id[i])
        if not claim(api, i):  # another `send` took it between the check and now
            continue
        try:
            url = open_report(api, repo, title, body, seen)
        except GhError as e:
            claim(api, i, release=True)
            return -1, f"{e} ({sent} sent, the rest kept unsent)"
        except BaseException:
            claim(api, i, release=True)
            raise
        sent += 1
        urls.append(url)
    return sent, f"sent {sent} to {repo}:\n" + "\n".join(urls)
