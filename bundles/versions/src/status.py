"""`versions status`: one picture of the pipeline, three blocks: in work, done and not in dev, in dev and not in a
version.

This unit knows units of work only as `versions:report` contributions report them (it gives the tasks one itself),
and branches from pr (`dev`, `staging`; origin's ref when the clone has one, as of the last fetch). It fills what git
says: the branches dev lacks (not merged into it), the dev and staging heads, dev's commits since the last version tag
on staging, the next version and what `versions:notes` says waits for it. A report is `{stage, items, holds}`,
`stage` being `work` (the units in work), `dev` (in dev, not yet in staging) or `staging` (the release and what the
staging head holds). A failing, slow or wrong report is one problem line, never a crash; so is a git or settings
fault."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from echo_ext.pr import branches

from . import versions

REPORT = "versions:report"
TIMEOUT = 10.0  # seconds the reports may take
ITEM_TEXT = ("id", "title", "state", "detail", "link", "since", "branch", "commit")


def _said(api, e: BaseException, cid: str = "") -> str:
    """A failure as one line: an EchoError's message, anything else with its type."""
    text = str(e) if isinstance(e, api.EchoError) else f"{type(e).__name__}: {e}"
    text = text.removeprefix(f"{cid}: ") if cid else text
    return " ".join(line.strip() for line in text.splitlines() if line.strip())


# --- reports --------------------------------------------------------------------------------------------------

def reporters(api, timeout: float = TIMEOUT) -> tuple[int, list[tuple[str, dict]], list[str]]:
    """Every `versions:report` contribution at once, each alone (a failure or a hang is its own):
    (how many there are, [(contribution id, report)], problems)."""
    try:
        handlers = api.point(REPORT).handlers()
    except Exception as e:  # a set that cannot give the reports: one problem
        return 0, [], [f"status reporters: {_said(api, e)}"]
    done: dict[str, tuple[list, str | None]] = {}

    def run(cid: str, report) -> None:
        try:
            done[cid] = (report({}), None)
        except Exception as e:  # one reporter's fault is its line
            done[cid] = ([], _said(api, e, cid))

    threads = [threading.Thread(target=run, args=h, daemon=True) for h in handlers]  # a hung one is left behind
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    reports, problems = [], []
    for cid, _ in handlers:
        reps, problem = done.get(cid, ([], f"timed out after {timeout:g}s"))
        if problem:
            problems.append(f"status reporter {cid}: {problem}")
        reports += [(cid, rep) for rep in reps]
    return len(handlers), reports, problems


# --- what git says --------------------------------------------------------------------------------------------

def _branch(api, role: str, problems: list[str]) -> str | None:
    try:
        return branches.role(api, role)
    except Exception as e:  # a bad setting is a problem of the picture
        problems.append(f"{role}: {_said(api, e)}")
        return None


def not_in_dev(api, dev_ref: str | None, skip: set[str], problems: list[str]) -> dict:
    """Done, not in dev: every branch, local and origin's, but `skip` (dev, staging), with commits dev lacks
    (`git log DEV..BRANCH` not empty: not merged into dev), newest first. A local branch and origin's at the same
    head are one, under the local name. {dev, title, items: [{branch, head, since, unit}] (None: unknown), summary,
    hold}: `title` and `summary` are the block's line, `hold` what keeps them there (nothing does: they wait for the
    merge), every word this unit's, for every view to lay out."""
    block = {"dev": dev_ref, "title": "done, not in dev", "items": None,
             "summary": "unknown, no dev branch", "hold": "unknown, no dev branch"}
    if not dev_ref:
        return block
    fmt = "%(refname)%00%(objectname:short)%00%(committerdate:iso-strict)"
    try:
        lines = api.git("for-each-ref", f"--no-merged={dev_ref}", f"--format={fmt}", "refs/heads",
                        "refs/remotes/origin").splitlines()
    except Exception as e:  # git's fault: a problem line
        problems.append(f"not in dev: {_said(api, e)}")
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
    block["summary"] = f"{n} branch(es) {dev_ref} lacks" if n else f"none, every branch is in {dev_ref}"
    block["hold"] = "nothing holds them"
    return block


def _commits(api, base: str | None, ref: str) -> list[dict]:
    """Every first-parent commit `ref` has that `base` lacks, newest first: one per merged branch or squashed unit;
    a merge stands for all it brings."""
    log = api.git("log", "--first-parent", "--format=%H%x1f%h%x1f%s%x1f%cI", f"{base}..{ref}" if base else ref)
    return [dict(zip(("commit", "id", "title", "since"), line.split("\x1f"))) for line in log.splitlines()]


def _missing(role: str, branch: str | None) -> str:
    return (f"no branch {branch!r} (pr setting {role})" if branch else f"no {role} branch: see the problem below")


def in_dev(api, dev: str | None, staging: str | None, problems: list[str]) -> dict:
    """In dev, not in a version: dev's commits since the last version tag on staging (no version yet: all of
    them), how many of them staging lacks, the version, the next one and the notes waiting for it (`versions:notes`
    at dev: they wait there). Dev and staging one branch: staging's."""
    same = bool(dev) and dev == staging
    staging_ref = branches.ref(api, staging) if staging else None
    dev_ref = staging_ref if same else branches.ref(api, dev) if dev else None
    block = {"title": "in dev, not in a version", "dev": {"branch": dev, "ref": dev_ref, "head": None},
             "staging": {"branch": staging, "ref": staging_ref, "head": None}, "same_as_staging": same,
             "version": None, "next": None, "count": None, "not_in_staging": 0, "commits": [], "notes": [],
             "items": [], "holds": [], "staging_report": {"items": [], "holds": [], "label": "staging"},
             "summary": "", "hold": "", "where": "", "version_known": False}
    if staging and not staging_ref:
        problems.append(f"staging: {_missing('staging', staging)}")
    if staging_ref:
        try:
            block["staging"]["head"] = api.git("rev-parse", "--short", staging_ref)
            scheme = versions.scheme(api)
            tags = versions.tagged(api, scheme, staging_ref)
            block["version"] = tags[-1] if tags else None
            block["version_known"] = True
        except Exception as e:  # a bad setting or git's fault: a problem line
            problems.append(f"version: {_said(api, e)}")
        if block["version_known"]:
            try:
                block["notes"] = versions.notes(api, dev_ref or staging_ref)
            except Exception as e:  # a note's fault is the notes' line, the version stands
                problems.append(f"notes: {_said(api, e)}")
            bump = versions.auto_bump(block["notes"])
            if scheme != "semver" or bump:
                block["next"] = versions.next_after(scheme, tags, bump)
    last = block["version"]
    if not dev_ref:
        block["summary"] = _missing("dev", dev)
    elif not block["version_known"]:
        block["summary"] = "unknown: see the problem below"
    else:
        try:
            block["dev"]["head"] = api.git("rev-parse", "--short", dev_ref)
            block["commits"] = _commits(api, f"v{last}" if last else None, dev_ref)
            block["count"] = len(block["commits"])
            if not same:
                block["not_in_staging"] = int(api.git("rev-list", "--count", "--first-parent",
                                                      f"{staging_ref}..{dev_ref}"))
        except Exception as e:  # git's fault: a problem line
            problems.append(f"dev: {_said(api, e)}")
        n = block["count"]
        block["summary"] = ("unknown: see the problem below" if n is None
                            else (f"none, dev = v{last}" if last else "none") if not n
                            else (f"{n} since v{last}" if last else f"{n}, no version yet")
                            + ("" if same else f", {block['not_in_staging']} not in staging"))
    block["where"] = _where(block)
    return block


def _in_dev_hold(block: dict) -> str:
    """The next release's hold: what dev's and staging's reports say holds it, or that nothing does."""
    holds = block["holds"] + block["staging_report"]["holds"]
    if holds:
        return "held: " + "; ".join(holds)
    if block["count"] == 0:
        return "nothing to release"
    if block["count"] and not block["same_as_staging"] and block["not_in_staging"] == 0:
        return "nothing to move into staging"
    return "nothing holds it"


def collect(api, timeout: float = TIMEOUT) -> dict:
    """The picture, the three blocks as the text shows them: {"in_work", "not_in_dev", "in_dev", "problems"}.

    in_work: {title, summary, reporters (how many contribute), items, holds, hold}; not_in_dev: see `not_in_dev`, an
    item's `unit` is the reported unit whose `branch` it is; in_dev: see `in_dev` (summary, hold and where too), plus
    the reports' `dev` items and holds, their `staging` ones in `staging_report`. A `dev` item that names one of the
    commits is hung there (`commits[i].items`) and leaves `items`; every view lays the same picture out. An item's
    `source` is the contribution that reported it."""
    problems: list[str] = []
    dev, staging = _branch(api, "dev", problems), _branch(api, "staging", problems)
    with ThreadPoolExecutor(max_workers=1) as pool:  # the reports run while git is asked
        pending = pool.submit(reporters, api, timeout)
        dev_block = in_dev(api, dev, staging, problems)
        lacked = not_in_dev(api, dev_block["dev"]["ref"], {b for b in (dev, staging) if b}, problems)
        bound, reports, failed = pending.result()
    work = {"title": "in work", "summary": "", "reporters": bound, "items": [], "holds": [], "hold": ""}
    blocks = {"work": work, "dev": dev_block, "staging": dev_block["staging_report"]}
    for source, rep in reports:
        block = blocks[rep["stage"]]
        block["items"] += [{**{k: it.get(k) for k in ITEM_TEXT},
                            **({"progress": it["progress"]} if it.get("progress") else {}), "source": source}
                           for it in rep.get("items", [])]
        block["holds"] += [h.strip() for h in rep.get("holds", [])]
    n = len(work["items"])
    work["summary"] = (f"{n} unit(s)" if n else "none" if bound
                       else f"no reporter: a unit contributes to `{REPORT}`")
    work["hold"] = ("held: " + "; ".join(work["holds"]) if work["holds"] else "nothing holds them" if n
                    else "nothing in work" if bound else "nothing reported")
    dev_block["hold"] = _in_dev_hold(dev_block)
    units = {it["branch"]: f"{it['id']} {it['title']}" for b in blocks.values() for it in b["items"]
             if it.get("branch")}
    for b in lacked["items"] or []:
        b["unit"] = units.get(b["branch"]) or units.get(b["branch"].removeprefix("origin/"))
    # a report's `dev` item that names one of the commits hangs there (`commit.items`); `items` keeps the rest, so
    # every view lays out the same picture without repeating this join, and two items on one commit both stay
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
    """Dev's and staging's heads, the version, the next one and the notes waiting for it, one line."""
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
    if block["notes"]:
        line += f" ({len(block['notes'])} note(s) for it)"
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
    out += [f"  note {n['id']}: {n['title']} ({n['bump']})" for n in dev["notes"]]
    for it in dev["items"]:
        out += card(it, verbose)
    if dev["staging_report"]["items"]:
        out.append(f"  {dev['staging_report']['label']}:")
        for it in dev["staging_report"]["items"]:
            out += card(it, verbose, 4)
    out.append(f"  -> {dev['hold']}")
    return out + [f"! {p}" for p in data["problems"]]
