"""llm-gates:validators supplies files. gates:kinds gets the answers of the enabled validators."""
import hashlib
import json
import subprocess
from pathlib import Path

from echo_ext.agents import client as agents
from echo_ext.gates import gates

from . import records, scope

SUFFIXES = {".md", ".json"}


def _validators(api):
    """(name -> unit -> {".md"/".json": file}, the names the project disabled). `disable` of either file takes a
    unit's validator out: what is disabled lies in the unit's folder and the point does not give it."""
    point = api.point("llm-gates:validators")
    given = dict(point.files())
    found, off = {}, set()
    for unit in api.units():
        folder = unit.path / point.spec["dir"]
        if not folder.is_dir():
            continue
        halves = {}
        for file in folder.iterdir():
            if file.suffix in SUFFIXES and file.is_file():
                halves.setdefault(file.stem, {})[file.suffix] = f"{unit.name}:{folder.name}/{file.name}"
        for name, files in halves.items():
            if all(fid in given for fid in files.values()):
                found.setdefault(name, {})[unit.name] = {suffix: given[fid] for suffix, fid in files.items()}
            else:
                off.add(name)
    return found, off


def _profile(owners):
    if len(owners) != 1:
        raise ValueError(f"validator given by multiple units: {', '.join(owners)}")
    pair, = owners.values()
    if not SUFFIXES <= pair.keys():
        raise ValueError("expected both .md and .json in one unit")
    profile = json.loads(pair[".json"].read_text(encoding="utf-8-sig"))
    if not isinstance(profile, dict):
        raise ValueError("expected a profile object")
    for key in ("grades", "kinds", "sources", "returns_kinds", "extensions", "exclude"):
        values = profile.get(key) if key in ("grades", "kinds", "sources") else profile.get(key, [])
        if not isinstance(values, list) or not all(isinstance(s, str) and s.strip() for s in values):
            raise ValueError(f"{key} must be a list of strings")
    if profile.get("extensions") == []:
        raise ValueError("extensions is empty: name the file endings, or leave it out for the default ones")
    return pair[".md"], profile


def _jobs(root, entries, prompt, profile, cfg, settings, folder):
    models = settings.get("models", cfg["models"])
    if not models:
        raise ValueError("no models configured")
    for i, lines in enumerate(scope.split(root, entries, cfg["max_lines"]), 1):
        for j, model in enumerate(models, 1):
            jid = f"{i}-{j}"
            message = (f"Execute the task below.\nSCOPE: {' '.join(settings.get('paths', ['.']))}\nOWN:\n"
                       + "\n".join(f"- {path}" for path in lines)
                       + f"\nOUT: {(folder / (jid + '.jsonl')).as_posix()}\nNOTES: {settings.get('notes', '')}\n"
                       "Read each whole file for context. Review only the lines specified below "
                       "(inclusive, 1-based). Use original file line numbers. Write only OUT.\n"
                       f"LINES: {json.dumps(lines, ensure_ascii=False)}\n{records.contract(profile)}")
            yield {"id": jid, **model, "prompt_file": str(prompt), "message": message, "cwd": str(root),
                   "timeout": cfg["timeout"], "log": str(folder / f"{jid}.log")}, lines


def _snapshot(root):
    """A concurrent run can remove old reports after git lists them, even during the ownership check.
    Refresh the whole listing on disappearance. A persistently unstable tree makes the check incomplete."""
    for _ in range(2):
        try:
            return _snapshot_once(root)
        except FileNotFoundError:
            continue
    return _snapshot_once(root)


def _snapshot_once(root):
    """Include dirty contents: a second edit need not change git's two status letters.

    What gates runs write inside the project is no change of the agents': this run's --out may lie there, and another
    run may go on beside it. Its lock cannot even be read on Windows, so these files are left out before reading.
    """
    status = subprocess.run(["git", "status", "--porcelain=v2", "--branch", "--no-renames", "-z",
                             "--untracked-files=all"], cwd=root, check=True, stdout=subprocess.PIPE)
    state, rows = {}, {}
    for row in status.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if not row:
            continue
        if row.startswith("# "):
            if row.startswith(("# branch.oid ", "# branch.head ")):
                state[row.split()[1]] = row
            continue
        # Ordinary entries have eight fixed fields, unmerged ten, untracked one.
        info = row.split(" ", {"1": 8, "u": 10, "?": 1}[row[0]])
        rows[info[-1]] = info[:-1]
    for name in gates.inputs(root, rows):
        path = root / name
        if name.startswith("_echo/data/"):
            continue
        digest = None
        if path.is_symlink():
            digest = str(path.readlink())
        elif path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    h.update(block)
            digest = h.digest()
        elif rows[name] == ["?"]:
            # A tracked deletion has a status of its own. An untracked entry must still exist.
            path.lstat()
        state[name] = (rows[name], digest)
    return state


def _check(api, payload, name, owners, settings, folder, best, unchecked, covered):
    """Fill `best`, (path, line, kind) -> its problem of the gravest grade by the passport's order: gates knows no order
    but A, B, C."""
    if settings.get("paths") == []:
        raise ValueError(f"configure.llm-gates.validators.{name}.paths is empty: name what it covers, or set off: true")
    prompt, profile = _profile(owners)
    rank = profile["grades"].index
    cfg, root = api.settings, api.project.root
    entries = scope.select(payload["entries"], profile, settings)
    jobs, own = [], {}
    for job, lines in _jobs(root, entries, prompt, profile, cfg, settings, folder):
        jobs.append(job)
        own[job["id"]] = lines
    covered.extend(sorted({path for lines in own.values() for path in lines}))
    if not jobs:
        return
    folder.mkdir(parents=True)
    (folder / "jobs.json").write_text(json.dumps(own, indent=1), encoding="utf-8")
    src = records.Source(root, set(payload["files"]))
    for attempt in range(cfg["retries"] + 1):
        before = _snapshot(root)
        results, _ = agents.batch(api, jobs, cfg["parallel"])
        after = _snapshot(root)
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        if changed:
            unchecked.append({"validator": name, "why": "agents changed the working tree: " + ", ".join(changed)})
        redo = []
        for job, result in zip(jobs, results, strict=True):
            jid, code = job["id"], result["code"]
            output = folder / f"{jid}.jsonl"
            problems, rejected, errors = records.read(output, profile, src, own[jid])
            if rejected:
                (folder / f"{jid}.try{attempt + 1}.rejected").write_text("\n".join(rejected), encoding="utf-8")
            if code:
                errors.insert(0, "timed out" if code == agents.TIMEOUT_CODE else f"agent exit code {code}")
            if errors and code != agents.TIMEOUT_CODE and attempt < cfg["retries"]:
                for path in (output, Path(job["log"])):
                    if path.is_file():
                        path.replace(folder / f"{jid}.try{attempt + 1}{path.suffix}")
                redo.append(job)
                continue
            for p in problems:
                key = p["path"], p["line"], p["kind"]
                if key not in best or rank(p["grade"]) < rank(best[key]["grade"]):
                    best[key] = p
            if errors:
                unchecked.append({"validator": name, "why": f"{output}: {', '.join(errors)}"})
        if not redo:
            break
        jobs = redo


def run(api, payload):
    only, said = payload["only"], api.settings["validators"]
    found, off = _validators(api)
    if not payload["entries"]:
        enabled = sorted(name for name in found if not said.get(name, {}).get("off"))
        return {"validators": enabled, "violations": [], "unchecked": []}
    held, violations, unchecked, coverage = [], [], [], {}
    for index, name in enumerate(sorted(found.keys() | said.keys()), 1):
        if only is not None and name not in only:
            continue
        if name not in found:
            if name not in off:  # the settings of a validator the project disabled may stay
                unchecked.append({"validator": name,
                                  "why": f"configure.llm-gates.validators.{name}: no validator of this name"})
            continue
        settings = said.get(name, {})
        if settings.get("off"):
            continue
        held.append(name)
        coverage[name] = []
        best = {}
        try:
            _check(api, payload, name, found[name], settings, Path(payload["out"]) / str(index), best, unchecked, coverage[name])
        except (Exception, SystemExit) as exc:
            unchecked.append({"validator": name, "why": f"{type(exc).__name__}: {exc}"})
        violations += [dict(p, validator=name) for p in best.values()]
    return {"validators": held, "violations": violations, "unchecked": unchecked, "coverage": coverage}
