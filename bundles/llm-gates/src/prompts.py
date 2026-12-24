"""llm-gates:validators supplies files. gates:kinds gets the answers of the enabled validators."""
import hashlib
import json
import subprocess
from pathlib import Path, PurePosixPath

from echo_ext.agents import client as agents

from . import records, scope


def _validators(api):
    found = {}
    for fid, path in api.point("llm-gates:validators").files():
        unit, _, rel = fid.partition(":")
        file = PurePosixPath(rel)
        if file.parent != PurePosixPath("llm-gates") or file.suffix not in (".md", ".json"):
            continue
        found.setdefault(file.stem, {}).setdefault(unit, {})[file.suffix] = path
    return found


def _profile(owners):
    if len(owners) != 1:
        raise ValueError(f"validator given by multiple units: {', '.join(owners)}")
    pair, = owners.values()
    if not {".md", ".json"} <= pair.keys():
        raise ValueError("expected both .md and .json in one unit")
    profile = json.loads(pair[".json"].read_text(encoding="utf-8-sig"))
    if not isinstance(profile, dict):
        raise ValueError("expected a profile object")
    for key in ("grades", "kinds", "sources", "returns_kinds", "extensions", "exclude"):
        values = profile.get(key) if key in ("grades", "kinds", "sources") else profile.get(key, [])
        if not isinstance(values, list) or not all(isinstance(s, str) and s.strip() for s in values):
            raise ValueError(f"{key} must be a list of strings")
    return pair[".md"], profile


def _jobs(root, entries, prompt, cfg, settings, folder):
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
                       f"LINES: {json.dumps(lines, ensure_ascii=False)}")
            yield {"id": jid, **model, "prompt_file": str(prompt), "message": message, "cwd": str(root),
                   "timeout": cfg["timeout"], "log": str(folder / f"{jid}.log")}, lines


def _snapshot(root, folder):
    """Include dirty contents: a second edit need not change git's two status letters.

    With --out inside the project, the agent's own output and logs are expected writes.
    """
    status = subprocess.run(["git", "status", "--porcelain=v2", "--branch", "--no-renames", "-z",
                             "--untracked-files=all"], cwd=root, check=True, stdout=subprocess.PIPE)
    state = {}
    for row in status.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if not row:
            continue
        if row.startswith("# "):
            if row.startswith(("# branch.oid ", "# branch.head ")):
                state[row.split()[1]] = row
            continue
        # Ordinary entries have eight fixed fields, unmerged ten, untracked one.
        info = row.split(" ", {"1": 8, "u": 10, "?": 1}[row[0]])
        name = info[-1]
        path = root / name
        if name.startswith("_echo/data/") or path.is_relative_to(folder):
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
        state[name] = (info[:-1], digest)
    return state


def _check(api, payload, name, owners, settings, folder, answer):
    prompt, profile = _profile(owners)
    cfg, root = api.settings, api.project.root
    entries = scope.select(payload["entries"], profile, settings)
    jobs, own = [], {}
    for job, lines in _jobs(root, entries, prompt, cfg, settings, folder):
        jobs.append(job)
        own[job["id"]] = lines
    if not jobs:
        return
    folder.mkdir(parents=True)
    (folder / "jobs.json").write_text(json.dumps(own, indent=1), encoding="utf-8")
    src = records.Source(root, set(payload["files"]))
    for attempt in range(cfg["retries"] + 1):
        before = _snapshot(root, folder)
        results, _ = agents.batch(api, jobs, cfg["parallel"])
        after = _snapshot(root, folder)
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        if changed:
            answer["unchecked"].append({"validator": name, "why": "agents changed the working tree: "
                                        + ", ".join(changed)})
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
            answer["violations"].extend(dict(p, validator=name) for p in problems)
            if errors:
                answer["unchecked"].append({"validator": name, "why": f"{output}: {', '.join(errors)}"})
        if not redo:
            break
        jobs = redo


def run(api, payload):
    answer = {"validators": [], "violations": [], "unchecked": []}
    for index, (name, owners) in enumerate(sorted(_validators(api).items()), 1):
        settings = api.settings["validators"].get(name, {})
        if settings.get("off") or (payload["only"] is not None and name not in payload["only"]):
            continue
        answer["validators"].append(name)
        if not payload["entries"]:
            continue
        try:
            _check(api, payload, name, owners, settings, Path(payload["out"]) / str(index), answer)
        except (Exception, SystemExit) as exc:
            answer["unchecked"].append({"validator": name, "why": f"{type(exc).__name__}: {exc}"})
    return answer
