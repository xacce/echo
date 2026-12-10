"""`echo.py status`: one picture of the pipeline, chains -> dev -> staging -> version (docs/design/status.md).

Core owns the picture and fills what it knows: the dev and staging heads (`branches` in _echo/config.json, origin's
ref when the clone has one, as of the last fetch), the commits dev has since the last version (and how many staging
lacks), the commits staging has since it, the last version and the migrations/unreleased/ files waiting for the
next one. Bundles report the rest: a script bound to the `echo:status` trigger prints JSON, `{stage, items, holds}` or a list of them;
core puts the items and holds under that stage. A missing, failing, slow or garbled reporter is one problem line,
never a crash. Every stage ends with its hold: what holds the next step, or that nothing does.
"""
import json
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import gitinfo, triggers, versions
from .errors import EchoError

STAGES = ("chains", "dev", "staging", "version")
TRIGGER = "echo:status"
TIMEOUT = 10.0  # seconds one reporter may take
LISTED = 50  # commits kept per list
SHOWN = 10  # of them printed without -v
ITEM_TEXT = ("id", "title", "state", "detail", "link", "since")
CORE = "core"


# --- reporters ------------------------------------------------------------------------------------------------

def _check_report(rep) -> str | None:
    """What is wrong with one report, None when nothing is."""
    if not isinstance(rep, dict):
        return "a report must be an object {stage, items, holds}"
    if rep.get("stage") not in STAGES:
        return f"stage must be one of {', '.join(STAGES)}, not {rep.get('stage')!r}"
    items, holds = rep.get("items", []), rep.get("holds", [])
    if not isinstance(items, list) or not isinstance(holds, list):
        return "items and holds must be lists"
    if not all(isinstance(h, str) and h.strip() for h in holds):
        return "every hold must be a non-empty text"
    for n, it in enumerate(items):
        if not isinstance(it, dict):
            return f"items[{n}] must be an object"
        if not all(isinstance(it.get(k), str) and it[k].strip() for k in ("id", "title")):
            return f"items[{n}]: id and title must be non-empty texts"
        bad = [k for k in ITEM_TEXT if k in it and it[k] is not None and not isinstance(it[k], str)]
        if bad:
            return f"items[{n}]: {', '.join(bad)} must be text"
        p = it.get("progress")
        if p is not None and not (isinstance(p, dict) and all(type(p.get(k)) is int and p[k] >= 0
                                                             for k in ("done", "total"))):
            return f"items[{n}]: progress must be {{done, total}}, whole numbers"
    return None


def _first_line(text: str) -> str:
    return next((l.strip() for l in text.splitlines() if l.strip()), "")


def _run_one(project, bd: triggers.Binding, timeout: float) -> tuple[list[dict], str | None]:
    """(reports, problem) of one reporter."""
    try:
        path = triggers.script_path(project, bd.script)
    except EchoError as e:
        return [], str(e)
    if not path.exists():
        return [], "script not found"
    try:
        r = subprocess.run([sys.executable, str(path), *bd.args], cwd=project.root, capture_output=True,
                           stdin=subprocess.DEVNULL, env=triggers.script_env(project, TRIGGER), timeout=timeout)
    except subprocess.TimeoutExpired:
        return [], f"timed out after {timeout:g}s"
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        said = _first_line(r.stderr.decode("utf-8", "replace")) or _first_line(out)
        return [], f"exit code {r.returncode}" + (f": {said}" if said else "")
    try:
        data = json.loads(out)
    except ValueError as e:
        return [], f"printed no JSON ({e})"
    reps = data if isinstance(data, list) else [data]
    for rep in reps:
        bad = _check_report(rep)
        if bad:
            return [], bad
    return reps, None


def reporters(project, timeout: float = TIMEOUT) -> tuple[int, list[tuple[str, dict]], list[str]]:
    """Runs every `echo:status` script at once: (how many are bound, [(binding line, report)], problems)."""
    try:
        bound = [b for b in triggers.load(project) if b.trigger == TRIGGER]
    except EchoError as e:
        return 0, [], [f"status reporters: {e}"]
    if not bound:
        return 0, [], []
    with ThreadPoolExecutor(max_workers=min(8, len(bound))) as pool:
        done = list(pool.map(lambda b: _run_one(project, b, timeout), bound))
    reports, problems = [], []
    for bd, (reps, problem) in zip(bound, done):
        source = shlex.join([bd.script, *bd.args])
        if problem:
            problems.append(f"status reporter {source}: {problem}")
        reports += [(source, rep) for rep in reps]
    return len(bound), reports, problems


# --- what core knows ------------------------------------------------------------------------------------------

def _ref(root, branch: str) -> str | None:
    """origin's ref of the branch when the clone has one (what the team sees), else the local branch."""
    for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
        if gitinfo._quiet(root, "rev-parse", "--verify", "--quiet", ref):
            return ref.split("/", 2)[2] if ref.startswith("refs/remotes/") else branch
    return None


def _commits(root, base: str | None, ref: str) -> tuple[int, list[dict]]:
    """(how many, the newest LISTED) commits `ref` has that `base` lacks; merges are left out: a merge of dev into
    staging or back brings nothing of its own, the commits it brings are listed."""
    span = f"{base}..{ref}" if base else ref
    count = _count(root, base, ref)
    log = gitinfo._git(root, "log", "--no-merges", f"-n{LISTED}", "--format=%h%x1f%s%x1f%cI", span)
    items = []
    for line in log.splitlines():
        sha, subject, when = line.split("\x1f")
        items.append({"id": sha, "title": subject, "since": when, "source": CORE})
    return count, items


def _count(root, base: str | None, ref: str) -> int:
    return int(gitinfo._git(root, "rev-list", "--count", "--no-merges", f"{base}..{ref}" if base else ref))


def _unreleased(root, ref: str) -> list[dict]:
    """migrations/unreleased/*.md on `ref` (what waits for the next version), with their bumps."""
    names = gitinfo._git(root, "ls-tree", "--name-only", ref, "--", "migrations/unreleased/").splitlines()
    items = []
    for name in sorted(n for n in names if n.endswith(".md")):
        first, _, rest = gitinfo._git(root, "show", f"{ref}:{name}").partition("\n")
        m = versions.BUMP_RE.match(first)
        items.append({"id": name.rsplit("/", 1)[-1], "title": _first_line(rest)[:100] or "(no text)",
                      "state": m.group(1) if m else "no bump line", "source": CORE})
    return items


def _head(root, ref: str) -> str:
    return gitinfo._git(root, "rev-parse", "--short", ref)


def _stage(name: str, **kw) -> dict:
    return {"name": name, "branch": None, "ref": None, "head": None, "summary": "", "count": 0, "items": [],
            "holds": [], "hold": "", **kw}


def _branch(project, role: str, problems: list[str]) -> str | None:
    try:
        return project.branch(role)
    except EchoError as e:
        problems.append(f"{role}: {e}")
        return None


def _missing(role: str, branch: str | None) -> str:
    return (f"no branch {branch!r} (`branches.{role}` in _echo/config.json)" if branch
            else f"no {role} branch: see the problem below")


def _dev(project, dev: str | None, staging: str | None, staging_ref: str | None, last: str | None,
         problems: list[str]) -> dict:
    """In dev, not released: the commits dev has that the last version lacks (no version yet: that staging lacks),
    and how many of them staging lacks (`not_in_staging`), what the next move into staging takes."""
    st = _stage("dev", branch=dev, not_in_staging=0)
    if dev and dev == staging:
        st.update(summary="the staging branch itself", same_as_staging=True)
        return st
    ref = _ref(project.root, dev) if dev else None
    if not ref:
        st["summary"] = _missing("dev", dev)
        return st
    try:
        st.update(ref=ref, head=_head(project.root, ref))
        st["count"], st["items"] = _commits(project.root, f"v{last}" if last else staging_ref, ref)
        st["not_in_staging"] = _count(project.root, staging_ref, ref) if staging_ref and last else st["count"]
    except EchoError as e:
        problems.append(f"dev: {e}")
        st["count"] = None
    n, lack = st["count"], st["not_in_staging"]
    st["summary"] = f"{ref} @{st['head']}: " + (
        "unknown: see the problem below" if n is None
        else (f"dev = v{last}" if last else "staging has all of it") if not n
        else f"{n} commit(s) since v{last}, {lack} not in staging" if last
        else f"{n} commit(s) staging lacks, no version yet")
    return st


def _staging(project, staging: str | None, dev_ref: str | None, problems: list[str]) -> tuple[dict, dict]:
    """The staging and version stages. The unreleased migrations are read on dev (they wait there for the next
    version; dev has staging's after the merge back), on staging when dev is unknown."""
    st, ver = _stage("staging", branch=staging), _stage("version")
    ref = _ref(project.root, staging) if staging else None
    if not ref:
        st["summary"] = _missing("staging", staging)
        ver.update(summary="unknown: no staging branch", version=None)
        return st, ver
    last = None
    try:
        st.update(ref=ref, head=_head(project.root, ref))
        scheme = versions.versioning(project)[0]
        tags = versions.tagged(project, scheme, ref)
        last = tags[-1] if tags else None
        st["count"], st["items"] = _commits(project.root, f"v{last}" if last else None, ref)
        ver["items"] = _unreleased(project.root, dev_ref or ref)
        ver["summary"] = _version_line(scheme, tags, ver["items"])
    except EchoError as e:
        problems.append(f"version: {e}")
        st["count"] = None
        ver["summary"] = ver["summary"] or "unknown: see the problem below"
    since = f"since v{last}" if last else "and no version yet"
    st["summary"] = f"{ref} @{st['head']}: " + ("unknown: see the problem below" if st["count"] is None
                                                 else f"{st['count']} commit(s) {since}" if st["count"]
                                                 else f"nothing new since v{last}" if last else "no commits")
    ver["version"] = last
    return st, ver


def _version_line(scheme: str, tags: list[str], migrations: list[dict]) -> str:
    line = f"v{tags[-1]}" if tags else "no version yet"
    bumps = [m["state"] for m in migrations if m["state"] in versions.BUMPS]
    bump = max(bumps, key=versions.BUMPS.index) if bumps else None
    if scheme != "semver" or bump:
        line += f"; next {versions.next_after(scheme, tags, bump)}"
    if migrations:
        line += f" ({len(migrations)} unreleased migration(s)" + (f", {bump}" if bump else "") + ")"
    return line


def _hold(st: dict) -> str:
    if st["holds"]:
        return "held: " + "; ".join(st["holds"])
    name = st["name"]
    if name == "chains":
        return "nothing holds them" if st["items"] else "nothing reported" if not st["reporters"] else "nothing in work"
    if name == "dev" and st["ref"] and st["count"] == 0:
        return "nothing to release"
    if name == "dev" and st["ref"] and st["not_in_staging"] == 0:
        return "nothing to move into staging"
    if name == "staging" and st["ref"] and st["count"] == 0:
        return "nothing to release"
    return "nothing holds it"


def collect(project, timeout: float = TIMEOUT) -> dict:
    """The picture: {"stages": [stage, ...] in STAGES order, "problems": [text]}; a stage is {name, branch, ref,
    head, summary, count (None: unknown), items, holds, hold}; dev adds not_in_staging, version its version. Never
    raises for a git, config or reporter fault: it is a problem."""
    problems: list[str] = []
    with ThreadPoolExecutor(max_workers=1) as pool:  # reporters run while git is asked
        pending = pool.submit(reporters, project, timeout)
        dev, staging = _branch(project, "dev", problems), _branch(project, "staging", problems)
        dev_ref = _ref(project.root, dev) if dev and dev != staging else None
        stages = {"chains": _stage("chains", reporters=0)}
        stages["staging"], stages["version"] = _staging(project, staging, dev_ref, problems)
        stages["dev"] = _dev(project, dev, staging, stages["staging"]["ref"], stages["version"]["version"], problems)
        bound, reports, failed = pending.result()
    stages["chains"]["reporters"] = bound
    for source, rep in reports:
        st = stages[rep["stage"]]
        st["items"] += [{**{k: it.get(k) for k in ITEM_TEXT}, **({"progress": it["progress"]} if it.get("progress")
                                                                   else {}), "source": source}
                        for it in rep.get("items", [])]
        st["holds"] += [h.strip() for h in rep.get("holds", [])]
    stages["chains"]["summary"] = (f"{len(stages['chains']['items'])} in work" if stages["chains"]["items"] else
                                   "no reporter: a bundle binds `echo:status` (docs/design/status.md)" if not bound
                                   else "none in work")
    for st in stages.values():
        st["hold"] = _hold(st)
    if stages["dev"].get("same_as_staging") and not stages["dev"]["holds"]:
        stages["dev"]["hold"] = stages["staging"]["hold"]
    return {"stages": [stages[n] for n in STAGES], "problems": problems + failed}


# --- text -----------------------------------------------------------------------------------------------------

def _age(since: str | None, now: datetime) -> str:
    try:
        t = datetime.fromisoformat(since)
    except (TypeError, ValueError):
        return ""
    s = max(0, int((now - (t if t.tzinfo else t.replace(tzinfo=timezone.utc))).total_seconds()))
    return next(f"{s // d}{u}" for d, u in ((86400, "d"), (3600, "h"), (60, "m"), (1, "s")) if s >= d or u == "s")


def _bar(p: dict) -> str:
    done, total = p["done"], p["total"]
    if not total:
        return f"{done}/{total}"
    full = min(10, round(10 * done / total))
    return f"[{'#' * full}{'-' * (10 - full)}] {done}/{total}"


def card(it: dict, now: datetime, verbose: bool = False) -> list[str]:
    """One item, one line: id, title, progress, state: detail, age; -v adds its link."""
    parts = [f"{it['id']} {it['title']}"]
    if it.get("progress"):
        parts.append(_bar(it["progress"]))
    said = ": ".join(x for x in (it.get("state"), it.get("detail")) if x)
    parts += [x for x in (said, _age(it.get("since"), now)) if x]
    lines = ["  " + " · ".join(parts)]
    if verbose and it.get("link"):
        lines.append(f"    {it['link']}")
    return lines


def render(data: dict, verbose: bool = False, now: datetime | None = None) -> list[str]:
    """Reporters' items are cards and always shown; core's lists (commits, migrations) show SHOWN lines, all with
    -v (migrations only with -v). A stage with nothing listed is one line: its summary and its hold."""
    now = now or datetime.now(timezone.utc)
    out = []
    for st in data["stages"]:
        items = st["items"]
        if not verbose:
            items = [it for it in items if not (st["name"] == "version" and it["source"] == CORE)]
            own = [it for it in items if it["source"] == CORE]
            items = [it for it in items if it["source"] != CORE] + own[:SHOWN]
        more = (st["count"] or 0) - sum(1 for it in items if it["source"] == CORE and st["name"] in ("dev", "staging"))
        head = f"{st['name']}: {st['summary']}"
        if not items:
            out.append(f"{head} -> {st['hold']}")
            continue
        out.append(head)
        for it in items:
            out += card(it, now, verbose)
        if more > 0:
            out.append(f"  ... {more} more" + ("" if verbose else " (-v)"))
        out.append(f"  -> {st['hold']}")
    out += [f"! {p}" for p in data["problems"]]
    return out
