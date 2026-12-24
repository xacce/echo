"""One run of the installed gates (exported: units above call `run` and read what it returns).

The base takes what to check and gives it to every kind of gate (the point `gates:kinds`), each to its end whatever
the others do, then makes one report of their answers. It checks nothing itself.
"""
import copy
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

from echo.api import EchoError, Refuse

from . import entries, report

CLEAN, VIOLATIONS, INCOMPLETE = 0, 10, 11  # 1, 2 and 3 are echo's own errors
RESULTS = {CLEAN: "clean", VIOLATIONS: "violations", INCOMPLETE: "incomplete"}
KEEP = 30 * 24 * 60 * 60  # seconds a run's folder in the clone store is kept
BASE = "gates"  # who says a thing was not checked, when it is no kind of gate


def run(api, paths=None, *, lists=(), everything: bool = False, changed_from: str | None = None, only=None,
        out: Path | str | None = None, cwd: Path | str | None = None) -> dict:
    """Run the gates on the union of what is asked: `paths` (`path`, `path:FROM-TO` or a folder), `lists` (files with
    the same, one a line; `-`: stdin), `everything`, the files `changed_from` a commit. `only`: the gates with these
    names. `out`: the report's folder (default: a new one of the clone's data). Relative paths are from `cwd`
    (default: the project's root).

    Returns the content of report.json: `exit` (CLEAN, VIOLATIONS, INCOMPLETE), `result` (its word), `only`,
    `entries`, `validators` (the gates that ran), `coverage` (selected paths per gate),
    `violations`, `unchecked` (`{"by", "validator", "path", "why"}`), and
    beside it `report` and `json`, where the two files are. Nothing asked for and no gate installed are an EchoError;
    an empty selection asks kinds for names only."""
    api = api.of("gates")
    if paths is None and not lists and not everything and changed_from is None:
        raise EchoError("nothing to check was given: name files or folders, a list, everything or a base commit")
    if only is not None:
        only = sorted(set(only))
        if not only:
            raise EchoError("only: name at least one gate")
    root = Path(api.project.root)
    cwd = Path(cwd) if cwd is not None else root
    try:
        folder = _folder(api, cwd / out if out is not None else None)
        with report.output(folder):
            return _run(api, folder, root, cwd, paths, lists, everything, changed_from, only)
    except OSError as e:
        raise EchoError(f"cannot use the report folder: {e}") from None


def canonical(root, paths):
    """Resolve file spellings with the same filesystem and Git rules as run."""
    root = Path(root)
    try:
        tree = entries.Tree(root, entries.project_files(root), root)
    except entries.GitFailed as e:
        raise EchoError(str(e)) from None
    return {path: tree.find(path) or path for path in paths}


def inputs(root: Path | str, names) -> set[str]:
    """`names` (files of the project, from `root`, with /) without what runs of gates wrote inside the project: the
    logs and the reports nobody edited, also of a run still going on. For a kind that compares the worktree."""
    return report.inputs(Path(root), set(names))


def _run(api, folder, root, cwd, paths, lists, everything, changed_from, only):
    asked, files, missed = entries.select(root, cwd, paths or (), lists, everything, changed_from)
    coverage, sources = {}, {}
    unchecked = [_unchecked(BASE, m) for m in missed]
    try:
        kinds = api.point("gates:kinds").handlers()
    except SystemExit as e:
        # Eager loading can abort before core returns any individual handlers.
        unchecked.append(_unchecked(BASE, {"why": f"loading gates:kinds {_failure(e)}"}))
        validators, found = set(), []
    else:
        validators, found, failed = _check(kinds, asked, files, only, folder, coverage, sources)
        unchecked.extend(failed)
    violations = merged(found)
    code = INCOMPLETE if unchecked else VIOLATIONS if violations else CLEAN
    doc = {"format": 1, "result": RESULTS[code], "exit": code, "only": only, "entries": asked,
           "handlers": sources, "coverage": {k: sorted(v) for k, v in coverage.items()}, "validators": sorted(validators),
           "violations": violations, "unchecked": unchecked}
    md, js = report.write(folder, doc)
    return {**doc, "report": str(md), "json": str(js)}


def _check(kinds, asked, files, only, folder, coverage, sources):
    if not kinds:
        raise EchoError("no gate is installed: no unit contributes to gates:kinds (`explain gates:kinds`)")
    validators, found, failed = _run_kinds(kinds, asked, files, only if asked else None, folder, coverage, sources)
    if not validators and not failed:
        # Discovery can prove something is installed, but cannot substitute for a missing answer.
        installed = set()
        if asked and only:
            installed, _, failed = _run_kinds(kinds, [], files, None, folder, {}, {})
        if not installed and not failed:
            raise EchoError(f"no gate is installed: {', '.join(cid for cid, _ in kinds)} hold none")
    failed += [_unchecked(BASE, {"validator": name, "why": "no gate with this name answered"})
               for name in only or () if name not in validators]
    return validators if asked else set(), found, failed


def _folder(api, out: Path | None) -> Path:
    if out is None:
        runs = api.store("runs").path
        for old in list(runs.iterdir()):
            try:
                if old.is_dir() and time.time() - old.stat().st_mtime > KEEP:
                    shutil.rmtree(old)
            except OSError:  # another run removes it too, or somebody reads it: the next run's
                pass
        out = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=runs))
    return Path(out).resolve()


def _unchecked(by: str, given: dict) -> dict:
    return {"by": by, "validator": given.get("validator"), "path": given.get("path"), "why": given["why"]}


def _run_kinds(kinds, asked: list[dict], files: list[str], only: list[str] | None,
               folder: Path, coverage: dict, sources: dict) -> tuple[set[str], list[dict], list[dict]]:
    """(the names of the gates that ran, their violations, what was not checked). A kind that fails is a reason."""
    validators, found, unchecked = set(), [], []
    logs = report.logs(folder)
    paths = {e["path"] for e in asked}
    for cid, kind in kinds:
        payload = {"entries": copy.deepcopy(asked), "files": list(files), "only": None if only is None else list(only),
                   "out": str(logs / cid.replace(":", "."))}
        try:
            answer = kind(payload)
            names, violations, missed = _answer(cid, answer)
            selected = answer.get("coverage", dict.fromkeys(names, paths))
            if "coverage" in answer and (not isinstance(selected, dict) or selected.keys() != names or any(
                    not isinstance(v, list) or not all(isinstance(p, str) and p in paths for p in v)
                    for v in selected.values())):
                raise EchoError("expected coverage of each validator by requested path")
            for v in violations:
                if "inputs" in v:
                    inputs = v["inputs"]
                    if not isinstance(inputs, list) or not inputs or not all(
                            isinstance(p, str) and p in selected[v["validator"]] for p in inputs):
                        raise EchoError("inputs must name selected files")
            if not asked and violations:
                raise EchoError("a request for names returned violations")
        except (Exception, SystemExit) as e:  # a kind that calls sys.exit ends itself, not the run
            unchecked.append(_unchecked(cid, {"why": _failure(e)}))
            continue
        for name, covered in selected.items():
            sources.setdefault(name, []).append(cid)
            coverage.setdefault(name, set()).update(covered)
        validators.update(names)
        found.extend(violations)
        unchecked.extend(missed)
    return validators, found, unchecked


def _answer(cid: str, answer) -> tuple[set[str], list[dict], list[dict]]:
    """Process handlers return raw JSON. Check the entire answer before accepting any of it."""
    fields = {"validators", "violations", "unchecked"}
    if (not isinstance(answer, dict) or answer.keys() - {"coverage"} != fields
            or not all(isinstance(answer[k], list) for k in fields)):
        raise EchoError("expected an object with validators, violations and unchecked arrays")
    if any(not isinstance(n, str) or not n for n in answer["validators"]):
        raise EchoError("expected nonempty validator names")
    names = set(answer["validators"])
    required = {"validator", "path", "kind", "grade", "why"}
    for i, v in enumerate(answer["violations"]):
        if (not isinstance(v, dict) or v.keys() - required - {"line", "inputs"}
                or any(not isinstance(v.get(k), str) or not v[k] for k in required)):
            raise EchoError(f"invalid violations[{i}]")
        line = v.get("line")
        if line is not None and (type(line) is not int or line < 1):
            raise EchoError(f"invalid violations[{i}].line")
        names.add(v["validator"])
    for i, u in enumerate(answer["unchecked"]):
        if (not isinstance(u, dict) or u.keys() - {"path", "validator", "why"}
                or not isinstance(u.get("why"), str) or not u["why"]
                or any(u.get(k) is not None and not isinstance(u[k], str) for k in ("path", "validator"))):
            raise EchoError(f"invalid unchecked[{i}]")
    return names, answer["violations"], [_unchecked(cid, u) for u in answer["unchecked"]]


def _failure(e: BaseException) -> str:
    if isinstance(e, (EchoError, Refuse)):
        return f"failed: {e}"
    traceback.print_exception(e, file=sys.stderr)
    at = traceback.extract_tb(e.__traceback__)[-1]
    return f"failed: {type(e).__name__}: {e} ({Path(at.filename).name}:{at.lineno})"


def merged(found: list[dict]) -> list[dict]:
    """Every violation once: those equal in validator, path, line and kind are one, with the gravest grade and its
    why. The gravest come first."""
    best: dict[tuple, dict] = {}
    for record in found:
        v = {k: record.get(k) for k in ("grade", "path", "line", "kind", "validator", "why")}
        key = (v["validator"], v["path"], v["line"], v["kind"])
        previous = best.get(key)
        if previous and previous["grade"] <= v["grade"]:
            v = previous
        if "inputs" in record or (previous and "inputs" in previous):
            paths = set(record.get("inputs", [record["path"]]))
            if previous:
                paths.update(previous.get("inputs", [previous["path"]]))
            v["inputs"] = sorted(paths)
        best[key] = v
    return sorted(best.values(), key=lambda v: (v["grade"], v["path"], v["line"] or 0, v["kind"], v["validator"]))
