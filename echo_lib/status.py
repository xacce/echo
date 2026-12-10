"""`echo.py status`: one picture of the pipeline (docs/design/status.md). Three blocks: in work, not in dev, in dev
and not in a version.

Core knows units of work only as the reporters report them, and branches from `branches` in _echo/config.json
(origin's ref when the clone has one, as of the last fetch). It fills what git says: which branches dev lacks
(`indev`), the dev and staging heads, what dev has since the last version (one line per first-parent commit: a
merged branch or a squashed unit), the last version and the migrations/unreleased/ files waiting for the next one.
Bundles report the rest: a script bound to the `echo:status` trigger prints JSON, `{stage, items, holds}` or a list
of them; core puts the items and holds under that stage. A missing, failing, slow or garbled reporter is one problem
line, never a crash. Every stage ends with its hold: what holds the next step, or that nothing does.
"""
import json
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from . import gitinfo, indev, triggers, versions
from .errors import EchoError

STAGES = ("chains", "dev", "staging", "version")
TRIGGER = "echo:status"
TIMEOUT = 10.0  # seconds one reporter may take
LISTED = 50  # commits kept per list
SHOWN = 10  # of them printed without -v
ITEM_TEXT = ("id", "title", "state", "detail", "link", "since", "branch")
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
    """(how many, the newest LISTED) first-parent commits `ref` has that `base` lacks: one per merged branch or
    squashed unit; a merge stands for all it brings."""
    span = f"{base}..{ref}" if base else ref
    log = indev._text(root, "log", "--first-parent", f"-n{LISTED}", "--format=%h%x1f%s%x1f%cI", span)
    items = []
    for line in log.splitlines():
        sha, subject, when = line.split("\x1f")
        items.append({"id": sha, "title": subject, "since": when, "source": CORE})
    return _count(root, base, ref), items


def _count(root, base: str | None, ref: str) -> int:
    return int(gitinfo._git(root, "rev-list", "--count", "--first-parent", f"{base}..{ref}" if base else ref))


def _unreleased(root, ref: str) -> list[dict]:
    """migrations/unreleased/*.md on `ref` (what waits for the next version), with their bumps."""
    names = gitinfo._git(root, "ls-tree", "--name-only", ref, "--", "migrations/unreleased/").splitlines()
    items = []
    for name in sorted(n for n in names if n.endswith(".md")):
        first, _, rest = indev._git(root, "show", f"{ref}:{name}").decode("utf-8", "replace").partition("\n")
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


def _dev(project, dev: str | None, dev_ref: str | None, staging_ref: str | None, last: str | None,
         same: bool, problems: list[str]) -> dict:
    """In dev, not in a version: what dev has since the last version (no version yet: all of it), and how much of
    it staging lacks (`not_in_staging`), what the next move into staging takes. Dev and staging one branch: staging."""
    st = _stage("dev", branch=dev, not_in_staging=0, same_as_staging=same)
    if not dev_ref:
        st.update(summary=_missing("dev", dev), count=None)
        return st
    try:
        st.update(ref=dev_ref, head=_head(project.root, dev_ref))
        st["count"], st["items"] = _commits(project.root, f"v{last}" if last else None, dev_ref)
        if not same:
            st["not_in_staging"] = _count(project.root, staging_ref, dev_ref) if staging_ref else st["count"]
    except EchoError as e:
        problems.append(f"dev: {e}")
        st["count"] = None
    n = st["count"]
    st["summary"] = ("unknown: see the problem below" if n is None
                     else (f"none, dev = v{last}" if last else "none") if not n
                     else (f"{n} since v{last}" if last else f"{n}, no version yet")
                     + ("" if same else f", {st['not_in_staging']} not in staging"))
    return st


def _staging(project, staging: str | None, staging_ref: str | None, dev_ref: str | None,
             problems: list[str]) -> tuple[dict, dict]:
    """The staging and version stages. The unreleased migrations are read on dev (they wait there for the next
    version; dev has staging's after the merge back), on staging when dev is unknown."""
    st, ver = _stage("staging", branch=staging), _stage("version", version=None)
    ref = staging_ref
    if not ref:
        st.update(summary=_missing("staging", staging), count=None)
        ver["summary"] = "unknown: no staging branch"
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
    st["summary"] = ("unknown: see the problem below" if st["count"] is None
                     else f"{st['count']} {since}" if st["count"]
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
    if name in ("dev", "staging") and st["ref"] and st["count"] == 0:
        return "nothing to release"
    if name == "dev" and st["ref"] and not st["same_as_staging"] and st["not_in_staging"] == 0:
        return "nothing to move into staging"
    return "nothing holds it"


def _not_in_dev(project, dev_ref: str | None, skip: set[str]) -> tuple[dict | None, list[str]]:
    if not dev_ref:
        return None, []
    try:
        items, checked = indev.check(project.root, dev_ref, skip)
    except EchoError as e:
        return None, [f"not in dev: {e}"]
    return {"dev": dev_ref, "checked": checked, "items": items}, []


def collect(project, timeout: float = TIMEOUT) -> dict:
    """The picture: {"stages": [stage, ...] in STAGES order, "branches": what dev lacks, "problems": [text]}.

    A stage is {name, branch, ref, head, summary, count (None: unknown), items, holds, hold}; dev adds
    not_in_staging and same_as_staging, version its version, chains its reporters. Dev's hold is the next
    release's: the holds of dev, staging and version. "branches" is {dev, checked, items: [{branch, ref, head,
    since, found, files, state, unit}]}, None when dev is unknown; `unit` is the reported item whose `branch` it is.
    Never raises for a git, config or reporter fault: it is a problem."""
    problems: list[str] = []
    dev, staging = _branch(project, "dev", problems), _branch(project, "staging", problems)
    same = bool(dev) and dev == staging
    staging_ref = _ref(project.root, staging) if staging else None
    dev_ref = staging_ref if same else _ref(project.root, dev) if dev else None
    with ThreadPoolExecutor(max_workers=2) as pool:  # reporters and the branch check run while git is asked
        pending = pool.submit(reporters, project, timeout)
        lacked = pool.submit(_not_in_dev, project, dev_ref, {b for b in (dev, staging) if b})
        stages = {"chains": _stage("chains", reporters=0)}
        stages["staging"], stages["version"] = _staging(project, staging, staging_ref, dev_ref, problems)
        stages["dev"] = _dev(project, dev, dev_ref, staging_ref, stages["version"]["version"], same, problems)
        bound, reports, failed = pending.result()
        branches, branch_problems = lacked.result()
    stages["chains"]["reporters"] = bound
    for source, rep in reports:
        st = stages[rep["stage"]]
        st["items"] += [{**{k: it.get(k) for k in ITEM_TEXT}, **({"progress": it["progress"]} if it.get("progress")
                                                                   else {}), "source": source}
                        for it in rep.get("items", [])]
        st["holds"] += [h.strip() for h in rep.get("holds", [])]
    n = len(stages["chains"]["items"])
    stages["chains"]["summary"] = (f"{n} unit(s)" if n else
                                   "no reporter: a bundle binds `echo:status` (docs/design/status.md)" if not bound
                                   else "none")
    for st in stages.values():
        st["hold"] = _hold(st)
    release = [h for name in ("dev", "staging", "version") for h in stages[name]["holds"]]
    if release:
        stages["dev"]["hold"] = "held: " + "; ".join(release)
    if branches:
        units = {it["branch"]: f"{it['id']} {it['title']}" for st in stages.values() for it in st["items"]
                 if it["source"] != CORE and it.get("branch")}
        for b in branches["items"]:
            b["unit"] = units.get(b["branch"]) or units.get(b["branch"].removeprefix("origin/"))
    return {"stages": [stages[n] for n in STAGES], "branches": branches,
            "problems": problems + branch_problems + failed}


# --- text -----------------------------------------------------------------------------------------------------

def _bar(p: dict) -> str:
    done, total = p["done"], p["total"]
    if not total:
        return f"{done}/{total}"
    full = min(10, round(10 * done / total))
    return f"[{'#' * full}{'-' * (10 - full)}] {done}/{total}"


def card(it: dict, verbose: bool = False) -> list[str]:
    """A unit: its id, title and progress, then one line of what happens now (state: detail); -v adds its link."""
    lines = [f"  {it['id']} {it['title']}" + (f" {_bar(it['progress'])}" if it.get("progress") else "")]
    now = ": ".join(x for x in (it.get("state"), it.get("detail")) if x)
    return lines + [f"    {x}" for x in (now, verbose and it.get("link")) if x]


def _where(dev: dict, staging: dict, version: dict) -> str:
    """Dev's and staging's heads and the version, one line."""
    here = f"{dev['ref']} @{dev['head']}" if dev["ref"] else "dev unknown"
    if dev["same_as_staging"]:
        here += " = staging"
    else:
        here += " · " + (f"staging {staging['ref']} @{staging['head']}" if staging["ref"]
                         else f"staging: {staging['summary']}")
    return f"{here} · {version['summary']}"


def render(data: dict, verbose: bool = False) -> list[str]:
    """In work (the reporters' units), not in dev (the branches dev lacks), in dev and not in a version (dev's
    first-parent commits since it: SHOWN lines, all with -v; -v adds the unreleased migrations). Problems last."""
    st = {s["name"]: s for s in data["stages"]}
    chains, dev = st["chains"], st["dev"]
    out = [f"in work: {chains['summary']}" + ("" if chains["items"] else f" -> {chains['hold']}")]
    if chains["items"]:
        for it in chains["items"]:
            out += card(it, verbose)
        out.append(f"  -> {chains['hold']}")

    br = data["branches"]
    if br is None:
        out.append("not in dev: unknown: see the problem below" if dev["ref"] else "not in dev: unknown, no dev branch")
    elif not br["items"]:
        out.append(f"not in dev: none, all {br['checked']} branch(es) are in {br['dev']}" if br["checked"]
                   else "not in dev: none, no branch but dev and staging")
    else:
        out.append(f"not in dev: {len(br['items'])} of {br['checked']} branch(es), vs {br['dev']}")
        out += ["  " + " · ".join(x for x in (b["branch"], b.get("unit"), b["state"], b["since"][:10]) if x)
                for b in br["items"]]

    out += [f"in dev, not in a version: {dev['summary']}", "  " + _where(dev, st["staging"], st["version"])]
    for name in ("dev", "staging", "version"):
        for it in st[name]["items"]:
            if it["source"] != CORE:
                out += card(it, verbose)
    own = dev["items"] if verbose else dev["items"][:SHOWN]
    out += [f"  {it['title']} · {it['since'][:10]}" for it in own]
    if verbose:
        out += [f"  {it['id']} {it['title']} · {it['state']}" for it in st["version"]["items"] if it["source"] == CORE]
    if (dev["count"] or 0) > len(own):
        out.append(f"  ... {dev['count'] - len(own)} more" + ("" if verbose else " (-v)"))
    out.append(f"  -> {dev['hold']}")
    return out + [f"! {p}" for p in data["problems"]]
