"""The kind of gate `script-gates:scripts`: every script validator of the set, each a process of its own.

The point `script-gates:validators` describes the two files of a validator and what its script reads and writes. A
validator that cannot be run, or whose answer cannot be trusted, is never dropped: it comes back in `unchecked`.
"""
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

POINT = "script-gates:validators"
PASSPORT, SCRIPT = ".json", ".py"
REQUIRED = ("kinds", "grades", "description")
OPTIONAL = ("extensions", "exclude")
RECORD = ("path", "kind", "grade", "why")
ANY_FOLDERS = re.compile(r"(?<![^/])\*\*/")  # `**/` at the start of a glob or after a slash
SHOWN = 5  # bad records and lines of stderr a reason quotes; all of both are in the run's logs


@dataclass(frozen=True)
class Validator:
    name: str
    passport: dict
    script: Path


class Broken(Exception):
    """Why a validator cannot be run."""


def run(api, payload) -> dict:
    """The answer to `gates:kinds`."""
    only, said = payload["only"], api.settings["validators"]
    found, off = _validators(api)
    if not payload["entries"]:  # only the names are asked for: nothing of a validator is read or judged
        held = [name for name in sorted(found) if said.get(name, {}).get("enabled", True)]
        return {"validators": held, "violations": [], "unchecked": []}
    held, violations, unchecked, coverage = [], [], [], {}
    for name in sorted(found.keys() | said.keys()):
        if only is not None and name not in only:
            continue
        if name not in found:
            if name in off:  # the project disabled its files: what it says about it may stay
                continue
            unchecked.append({"validator": name, "why": f"configure.script-gates.validators.{name}: no validator of "
                                                        f"this name"})
            continue
        own = said.get(name, {})
        if not own.get("enabled", True):
            continue
        held.append(name)
        coverage[name] = []
        try:
            validator = _load(api, name, found[name])
            if own.get("paths") == []:
                raise Broken(f"configure.script-gates.validators.{name}.paths is empty: name what it covers, or set "
                             f"enabled: false")
        except Broken as e:
            unchecked.append({"validator": name, "why": str(e)})
            continue
        entries = [e for e in payload["entries"] if _covers(validator.passport, own, e["path"])]
        coverage[name] = [e["path"] for e in entries]
        if not entries:
            continue
        given = {"root": str(api.project.root), "entries": entries, "all_files": payload["files"],
                 "settings": own.get("settings", {})}
        records, why = _execute(api, validator, given, Path(payload["out"]))
        violations += records
        if why:
            unchecked.append({"validator": name, "why": why})
    return {"validators": held, "violations": violations, "unchecked": unchecked, "coverage": coverage}


# what the set holds ------------------------------------------------------------------------------------------------

def _validators(api) -> tuple[dict[str, dict[str, dict[str, tuple[str, Path]]]], set[str]]:
    """(name -> unit -> {".json"/".py": (file id, file)}, the names the project disabled). `disable` of either file
    takes a unit's validator out.

    What is disabled is what lies in a unit and the point does not give: compared by id, so by the names as the disk
    spells them (on Windows `is_file` finds `Foo.py` for `foo.py`), and wherever `override` took a file from."""
    point = api.point(POINT)
    given = dict(point.files())
    found, off = {}, set()
    for unit in api.units():
        folder = unit.path / point.spec["dir"]
        if not folder.is_dir():
            continue
        halves: dict[str, list[tuple[str, str]]] = {}
        for file in folder.iterdir():
            name, suffix = os.path.splitext(file.name)
            if suffix in (PASSPORT, SCRIPT) and file.is_file():
                halves.setdefault(name, []).append((suffix, f"{unit.name}:{folder.name}/{file.name}"))
        for name, files in halves.items():
            if all(fid in given for _, fid in files):
                found.setdefault(name, {})[unit.name] = {suffix: (fid, given[fid]) for suffix, fid in files}
            else:
                off.add(name)
    return found, off


def _shown(api, fid: str, path: Path) -> str:
    """The project's own file by its path, a unit's by its id."""
    try:
        return path.resolve().relative_to(Path(api.project.root).resolve()).as_posix()
    except ValueError:
        return fid


def _load(api, name: str, units: dict) -> Validator:
    if len(units) > 1:
        files = ", ".join(_shown(api, *file) for unit in sorted(units) for _, file in sorted(units[unit].items()))
        raise Broken(f"{len(units)} units give a validator of this name ({files}): a name is one unit's, disable the "
                     f"others' files")
    (files,) = units.values()
    if len(files) == 1:
        (suffix, file), = files.items()
        missing = SCRIPT if suffix == PASSPORT else PASSPORT
        raise Broken(f"{_shown(api, *file)} has no {name}{missing} beside it: a validator is both files")
    where = _shown(api, *files[PASSPORT])
    try:
        passport = json.loads(files[PASSPORT][1].read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise Broken(f"{where}: {e}") from None
    problems = _problems(passport)
    if problems:
        raise Broken(f"{where}: {'; '.join(problems)}")
    return Validator(name, passport, files[SCRIPT][1])


def _problems(passport) -> list[str]:
    if not isinstance(passport, dict):
        return ["a passport is a JSON object"]
    out = [f"unknown key {key!r}" for key in passport if key not in REQUIRED + OPTIONAL]
    out += [f"missing key {key!r}" for key in REQUIRED if key not in passport]
    for key in ("kinds", "grades", "extensions", "exclude"):
        if key not in passport:
            continue
        value = passport[key]
        if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in value):
            out.append(f"{key!r} is a list of strings")
        elif not value and key != "exclude":
            out.append(f"{key!r} is empty")
    if "description" in passport and not isinstance(passport["description"], str):
        out.append("'description' is a string")
    return out


# what a validator is given -----------------------------------------------------------------------------------------

def _matches(path: str, patterns: list[str]) -> bool:
    """A pattern is a path, a folder or a glob from the root (`.`: the root itself, a leading `./` changes nothing);
    `*` crosses folders, `**/` is any number of folders, none too, case counts on every system."""
    return any(_match(path, pattern) for pattern in patterns)


def _match(path: str, pattern: str) -> bool:
    p = pattern
    while p.startswith("./"):
        p = p[2:].lstrip("/")
    if p == "." or (pattern and not p):
        return True
    folder = p.rstrip("/")
    return path == folder or path.startswith(folder + "/") or any(fnmatchcase(path, glob) for glob in _globs(p))


def _globs(pattern: str):
    """The pattern with each `**/` kept and dropped: fnmatch reads a kept one as one folder or more."""
    found = ANY_FOLDERS.search(pattern)
    if not found:
        yield pattern
        return
    head = pattern[:found.start()]
    for tail in _globs(pattern[found.end():]):
        yield head + found[0] + tail
        yield head + tail


def _covers(passport: dict, own: dict, path: str) -> bool:
    extensions = passport.get("extensions")
    if extensions is not None and not path.lower().endswith(tuple(e.lower() for e in extensions)):
        return False
    if "paths" in own and not _matches(path, own["paths"]):
        return False
    return not _matches(path, passport.get("exclude", []) + own.get("exclude", []))


# the process -------------------------------------------------------------------------------------------------------

def _environment(api) -> dict:
    """A child of this set (without the owner's permission, which is for one command), UTF-8 whatever the machine's
    locale says, with the packages the set's units declare and not echo's own."""
    env = {**api.env(), "PYTHONUTF8": "1"}
    packages = api.machine / "store" / "env"
    deps = [p for p in sys.path if Path(p).parent == packages]
    path = os.pathsep.join(filter(None, [*deps, os.environ.get("PYTHONPATH")]))
    if path:
        env["PYTHONPATH"] = path
    else:
        env.pop("PYTHONPATH", None)
    return env


def _execute(api, validator: Validator, given: dict, out: Path) -> tuple[list[dict], str | None]:
    """(its valid violations, why they are not the whole answer). The three streams are files of the run's logs: a
    process the script leaves behind cannot hold the run open."""
    out.mkdir(parents=True, exist_ok=True)
    stdin, stdout, stderr = (out / f"{validator.name}.{end}" for end in ("in.json", "out.jsonl", "log"))
    stdin.write_text(json.dumps(given), encoding="utf-8")
    timeout, late = api.settings["timeout"], False
    try:
        with stdin.open("rb") as i, stdout.open("wb") as o, stderr.open("wb") as e:
            with subprocess.Popen([api.python(), str(validator.script)], cwd=api.project.root,
                                  env=_environment(api), stdin=i, stdout=o, stderr=e) as process:
                try:
                    process.wait(timeout)
                except subprocess.TimeoutExpired:
                    process.kill()
                    late = True
    except OSError as e:
        return [], f"cannot be started: {e}"
    records, bad = _records(validator, stdout.read_bytes(), set(given["all_files"]),
                            {e["path"] for e in given["entries"]})
    reasons = []
    if late:
        reasons.append(f"stopped after {timeout} seconds (configure.script-gates.timeout)")
    elif process.returncode != 0:
        said = stderr.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        reasons.append("\n".join([f"exit code {process.returncode}", *said[-SHOWN:]]))
    if bad:
        count = f"{len(bad)} bad record{'s' if len(bad) > 1 else ''}"
        reasons.append("\n".join([f"{count} in its output:", *bad[:SHOWN]]))
    return records, "\n".join(reasons) or None


def _records(validator: Validator, data: bytes, files: set[str], asked: set[str]) -> tuple[list[dict], list[str]]:
    records, bad = [], []
    for number, raw in enumerate(data.removeprefix(b"\xef\xbb\xbf").split(b"\n"), 1):
        if not raw.strip():
            continue
        try:
            record = json.loads(raw.decode("utf-8"))
        except ValueError:
            bad.append(f"line {number}: not a line of UTF-8 JSON")
            continue
        wrong = _wrong(validator.passport, record, files)
        if not wrong and "inputs" in record:
            paths = record["inputs"]
            if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p in asked for p in paths):
                wrong = "inputs must name selected files"
        if wrong:
            bad.append(f"line {number}: {wrong}")
        else:
            records.append({"validator": validator.name, "line": record.get("line"),
                            **record})
    return records, bad


def _wrong(passport: dict, record, files: set[str]) -> str | None:
    if not isinstance(record, dict):
        return "not an object"
    unknown = sorted(record.keys() - {*RECORD, "line", "inputs"})
    if unknown:
        return f"unknown key {', '.join(map(repr, unknown))}"
    missing = [key for key in RECORD if not isinstance(record.get(key), str) or not record[key]]
    if missing:
        return f"{', '.join(map(repr, missing))}: a non-empty string is needed"
    line = record.get("line")
    if line is not None and (type(line) is not int or line < 1):
        return f"line {line!r}: lines are numbers from 1"
    if record["path"] not in files:
        return f"{record['path']!r} is no file of the project, as all_files spells it"
    for key, listed in (("kind", "kinds"), ("grade", "grades")):
        if record[key] not in passport[listed]:
            return f"unknown {key} {record[key]!r}: its passport has {', '.join(passport[listed])}"
    return None
