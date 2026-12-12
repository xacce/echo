"""`echo.py status`: one picture of the pipeline (docs/design/status.md), three blocks: in work, done and not in
dev, in dev and not in a version.

Core knows units of work only as reporters report them, and branches from `branches` in _echo/config.json (origin's
ref when the clone has one, as of the last fetch). It fills what git says: the branches dev lacks (not merged into
it), the dev and staging heads, dev's commits since the last version tag on staging, the next version and the
migrations/unreleased/ files waiting for it. Bundles report the rest: a script bound to the `echo:status` trigger
prints JSON, `{stage, items, holds}` or a list of them, `stage` being `work` (the units in work), `dev` (chains merged
into dev, not yet in staging) or `staging` (the release task and what the staging head holds). A missing, failing,
slow or garbled reporter is one problem line, never a crash.
"""
import json
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from . import gitinfo, triggers, versions
from .errors import EchoError

STAGES = ("work", "dev", "staging")  # what a reporter reports on: the units in work, dev's next release, staging
TRIGGER = "echo:status"
TIMEOUT = 10.0  # seconds one reporter may take
ITEM_TEXT = ("id", "title", "state", "detail", "link", "since", "branch", "commit")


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
    return gitinfo.branch_ref(root, branch)


def _branch(project, role: str, problems: list[str]) -> str | None:
    try:
        return project.branch(role)
    except EchoError as e:
        problems.append(f"{role}: {e}")
        return None


def not_in_dev(root, dev_ref: str | None, skip: set[str], problems: list[str]) -> dict:
    """Done, not in dev: every branch, local and origin's, but `skip` (dev, staging), with commits dev lacks
    (`git log DEV..BRANCH` not empty: not merged into dev), newest first. A local branch and origin's at the same
    head are one, under the local name. {dev, title, items: [{branch, head, since, unit}] (None: unknown), summary,
    hold}: `title` and `summary` are the block's line, `hold` what keeps them there (nothing does: they wait for the
    merge), all core's words, for every view to lay out."""
    block = {"dev": dev_ref, "title": "done, not in dev", "items": None,
             "summary": "unknown, no dev branch", "hold": "unknown, no dev branch"}
    if not dev_ref:
        return block
    fmt = "%(refname)%00%(objectname:short)%00%(committerdate:iso-strict)"
    try:
        lines = gitinfo.read(root, "for-each-ref", f"--no-merged={dev_ref}", f"--format={fmt}", "refs/heads",
                             "refs/remotes/origin").splitlines()
    except EchoError as e:
        problems.append(f"not in dev: {e}")
        block["summary"] = block["hold"] = "unknown: see the problem below"
        return block
    local, items = {}, []
    for line in lines:
        ref, head, since = line.split("\0")
        if ref.startswith("refs/heads/"):
            name = local_name = ref[len("refs/heads/"):]
            local[name] = head
        else:
            local_name = ref[len("refs/remotes/origin/"):]
            name = f"origin/{local_name}"
        if local_name not in skip and local_name != "HEAD":
            items.append({"branch": name, "head": head, "since": since, "unit": None})
    block["items"] = sorted((b for b in items if not (b["branch"].startswith("origin/")
                                                       and local.get(b["branch"][len("origin/"):]) == b["head"])),
                            key=lambda b: b["since"], reverse=True)
    n = len(block["items"])
    block["summary"] = (f"{n} branch(es) {dev_ref} lacks" if n else f"none, every branch is in {dev_ref}")
    block["hold"] = "nothing holds them"
    return block


def _commits(root, base: str | None, ref: str) -> list[dict]:
    """Every first-parent commit `ref` has that `base` lacks, newest first: one per merged branch or squashed
    unit; a merge stands for all it brings."""
    log = gitinfo.read(root, "log", "--first-parent", "--format=%H%x1f%h%x1f%s%x1f%cI",
                       f"{base}..{ref}" if base else ref)
    return [dict(zip(("commit", "id", "title", "since"), line.split("\x1f"))) for line in log.splitlines()]


def _migrations(root, ref: str) -> list[dict]:
    """migrations/unreleased/*.md on `ref` (what waits for the next version), with their bumps."""
    names = gitinfo.read(root, "ls-tree", "--name-only", ref, "--", "migrations/unreleased/").splitlines()
    items = []
    for name in sorted(n for n in names if n.endswith(".md")):
        first, _, rest = gitinfo.read(root, "show", f"{ref}:{name}").partition("\n")
        m = versions.BUMP_RE.match(first)
        items.append({"id": name.rsplit("/", 1)[-1], "title": _first_line(rest)[:100] or "(no text)",
                      "bump": m.group(1) if m else "no bump line"})
    return items


def _missing(role: str, branch: str | None) -> str:
    return (f"no branch {branch!r} (`branches.{role}` in _echo/config.json)" if branch
            else f"no {role} branch: see the problem below")


def in_dev(project, dev: str | None, staging: str | None, problems: list[str]) -> dict:
    """In dev, not in a version: dev's commits since the last version tag on staging (no version yet: all of
    them), how many of them staging lacks, the version, the next one and the unreleased migrations (read on dev:
    they wait there). Dev and staging one branch: staging's."""
    root, same = project.root, bool(dev) and dev == staging
    staging_ref = _ref(root, staging) if staging else None
    dev_ref = staging_ref if same else _ref(root, dev) if dev else None
    block = {"title": "in dev, not in a version", "dev": {"branch": dev, "ref": dev_ref, "head": None},
             "staging": {"branch": staging, "ref": staging_ref, "head": None}, "same_as_staging": same,
             "version": None, "next": None, "count": None, "not_in_staging": 0, "commits": [], "migrations": [],
             "items": [], "holds": [], "staging_report": {"items": [], "holds": [], "label": "staging"},
             "summary": "", "hold": "", "where": "", "version_known": False}
    if staging and not staging_ref:
        problems.append(f"staging: {_missing('staging', staging)}")
    if staging_ref:
        try:
            block["staging"]["head"] = gitinfo.read(root, "rev-parse", "--short", staging_ref)
            scheme = versions.versioning(project)[0]
            tags = versions.tagged(project, scheme, staging_ref)
            block["version"] = tags[-1] if tags else None
            block["migrations"] = _migrations(root, dev_ref or staging_ref)
            bumps = [m["bump"] for m in block["migrations"] if m["bump"] in versions.BUMPS]
            bump = max(bumps, key=versions.BUMPS.index) if bumps else None
            if scheme != "semver" or bump:
                block["next"] = versions.next_after(scheme, tags, bump)
            block["version_known"] = True
        except EchoError as e:
            problems.append(f"version: {e}")
    last = block["version"]
    if not dev_ref:
        block["summary"] = _missing("dev", dev)
    elif not block["version_known"]:
        block["summary"] = "unknown: see the problem below"
    else:
        try:
            block["dev"]["head"] = gitinfo.read(root, "rev-parse", "--short", dev_ref)
            block["commits"] = _commits(root, f"v{last}" if last else None, dev_ref)
            block["count"] = len(block["commits"])
            if not same:
                block["not_in_staging"] = int(gitinfo.read(root, "rev-list", "--count", "--first-parent",
                                                           f"{staging_ref}..{dev_ref}"))
        except EchoError as e:
            problems.append(f"dev: {e}")
        n = block["count"]
        block["summary"] = ("unknown: see the problem below" if n is None
                            else (f"none, dev = v{last}" if last else "none") if not n
                            else (f"{n} since v{last}" if last else f"{n}, no version yet")
                            + ("" if same else f", {block['not_in_staging']} not in staging"))
    block["where"] = _where(block)
    return block


def _in_dev_hold(block: dict) -> str:
    """The next release's hold: what dev's and staging's reporters say holds it, or that nothing does."""
    holds = block["holds"] + block["staging_report"]["holds"]
    if holds:
        return "held: " + "; ".join(holds)
    if block["count"] == 0:
        return "nothing to release"
    if block["count"] and not block["same_as_staging"] and block["not_in_staging"] == 0:
        return "nothing to move into staging"
    return "nothing holds it"


def collect(project, timeout: float = TIMEOUT) -> dict:
    """The picture, the three blocks as the text shows them: {"in_work", "not_in_dev", "in_dev", "problems"}.

    in_work: {summary, reporters (how many are bound), items, holds, hold}; not_in_dev: see `not_in_dev` (summary
    and hold too), an item's `unit` is the reported unit whose `branch` it is; in_dev: see `in_dev` (summary, hold
    and where too), plus the reporters' `dev` items and holds, their `staging` items in `staging_report`. A `dev`
    item that names one of core's commits is hung there (`commits[i].items`) and leaves `items`; every view lays the
    same picture out. Never raises for a git, config or reporter fault: it is a problem."""
    problems: list[str] = []
    dev, staging = _branch(project, "dev", problems), _branch(project, "staging", problems)
    with ThreadPoolExecutor(max_workers=1) as pool:  # reporters run while git is asked
        pending = pool.submit(reporters, project, timeout)
        dev_block = in_dev(project, dev, staging, problems)
        lacked = not_in_dev(project.root, dev_block["dev"]["ref"], {b for b in (dev, staging) if b}, problems)
        bound, reports, failed = pending.result()
    work = {"title": "in work", "summary": "", "reporters": bound, "items": [], "holds": [], "hold": ""}
    blocks = {"work": work, "dev": dev_block, "staging": dev_block["staging_report"]}
    for source, rep in reports:
        block = blocks[rep["stage"]]
        block["items"] += [{**{k: it.get(k) for k in ITEM_TEXT}, **({"progress": it["progress"]}
                                                                    if it.get("progress") else {}), "source": source}
                           for it in rep.get("items", [])]
        block["holds"] += [h.strip() for h in rep.get("holds", [])]
    n = len(work["items"])
    work["summary"] = (f"{n} unit(s)" if n else "no reporter: a bundle binds `echo:status` (echo README: Status)"
                       if not bound else "none")
    work["hold"] = ("held: " + "; ".join(work["holds"]) if work["holds"] else "nothing holds them" if n
                    else "nothing in work" if bound else "nothing reported")
    dev_block["hold"] = _in_dev_hold(dev_block)
    units = {it["branch"]: f"{it['id']} {it['title']}" for b in blocks.values() for it in b["items"]
             if it.get("branch")}
    for b in lacked["items"] or []:
        b["unit"] = units.get(b["branch"]) or units.get(b["branch"].removeprefix("origin/"))
    # a reporter's `dev` item that names one of core's commits hangs there (`commit.items`); `items` keeps the rest,
    # so every view lays out the same picture without repeating this join, and two items on one commit both stay
    by_commit = {c["commit"]: c for c in dev_block["commits"]}
    rest = []
    for it in dev_block["items"]:
        commit = by_commit.get(it.get("commit"))
        if commit is None:
            rest.append(it)
        else:
            commit.setdefault("items", []).append(it)
    dev_block["items"] = rest
    return {"in_work": work, "not_in_dev": lacked, "in_dev": dev_block, "problems": problems + failed}


# --- text -----------------------------------------------------------------------------------------------------

def _bar(p: dict) -> str:
    done, total = p["done"], p["total"]
    if not total:
        return f"{done}/{total}"
    full = min(10, round(10 * done / total))
    return f"[{'#' * full}{'-' * (10 - full)}] {done}/{total}"


def card(it: dict, verbose: bool = False, indent: int = 2) -> list[str]:
    """A unit: its id, title and progress, then one line of what happens now (state: detail); -v adds its link."""
    pad = " " * indent
    lines = [f"{pad}{it['id']} {it['title']}" + (f" {_bar(it['progress'])}" if it.get("progress") else "")]
    now = ": ".join(x for x in (it.get("state"), it.get("detail")) if x)
    return lines + [f"{pad}  {x}" for x in (now, verbose and it.get("link")) if x]


def _where(block: dict) -> str:
    """Dev's and staging's heads, the version, the next one and the unreleased migrations, one line."""
    dev, staging = block["dev"], block["staging"]
    line = f"{dev['ref']} @{dev['head']}" if dev["head"] else "dev unknown"
    if block["same_as_staging"]:
        line += " = staging"
    else:
        line += " · " + (f"staging {staging['ref']} @{staging['head']}" if staging["head"] else "staging unknown")
    line += " · " + (f"v{block['version']}" if block["version"] else "no version yet" if block["version_known"]
                     else "version unknown")
    if block["next"]:
        line += f"; next {block['next']}"
    if block["migrations"]:
        line += f" ({len(block['migrations'])} unreleased migration(s))"
    return line


def render(data: dict, verbose: bool = False) -> list[str]:
    """The three blocks, then the problems (`!` each); -v adds the units' links. Every word of a block — title,
    summary, hold, where — is the JSON's; this only lays it out."""
    work, lacked, dev = data["in_work"], data["not_in_dev"], data["in_dev"]
    out = [f"{work['title']}: {work['summary']}" + ("" if work["items"] else f" -> {work['hold']}")]
    if work["items"]:
        for it in work["items"]:
            out += card(it, verbose)
        out.append(f"  -> {work['hold']}")

    out.append(f"{lacked['title']}: {lacked['summary']}")
    if lacked["items"]:
        out += ["  " + " · ".join(x for x in (b["branch"], b["unit"], b["since"][:10]) if x) for b in lacked["items"]]
    out.append(f"  -> {lacked['hold']}")

    out += [f"{dev['title']}: {dev['summary']}", f"  {dev['where']}"]
    for c in dev["commits"]:  # a reported unit on a commit hangs on its line: one line per merge
        parts = [c["title"], c["since"][:10]]
        parts += [it.get("detail") for it in c.get("items", []) if it.get("detail")]
        parts += [it.get("link") for it in c.get("items", []) if verbose and it.get("link")]
        out.append("  " + " · ".join(p for p in parts if p))
    out += [f"  migration {m['id']}: {m['title']} ({m['bump']})" for m in dev["migrations"]]
    for it in dev["items"]:
        out += card(it, verbose)
    if dev["staging_report"]["items"]:
        out.append(f"  {dev['staging_report']['label']}:")
        for it in dev["staging_report"]["items"]:
            out += card(it, verbose, 4)
    out.append(f"  -> {dev['hold']}")
    return out + [f"! {p}" for p in data["problems"]]
