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
    `entries`, `validators` (the gates that ran), `violations`, `unchecked` (`{"by", "validator", "path", "why"}`), and
    beside it `report` and `json`, where the two files are. Nothing asked for and no gate installed are an EchoError;
    an empty selection (`paths=[]`, nothing changed) is clean and calls no gate."""
    api = api.of("gates")
    kinds = api.point("gates:kinds").handlers()
    if not kinds:
        raise EchoError("no gate is installed: no unit contributes to gates:kinds (`explain gates:kinds`)")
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
    except OSError as e:
        raise EchoError(f"the report's folder cannot be made: {e}") from None

    asked, files, missed = entries.select(root, cwd, paths or (), lists, everything, changed_from)
    unchecked = [_unchecked(BASE, m) for m in missed]
    validators, found = set(), []
    if asked:
        validators, found, failed = _run_kinds(kinds, asked, files, only, folder)
        if not validators and not failed and only is None:
            raise EchoError(f"no gate is installed: {', '.join(cid for cid, _ in kinds)} hold none")
        unchecked += failed
        unchecked += [_unchecked(BASE, {"validator": name, "why": "no gate with this name answered"})
                      for name in only or () if name not in validators]
    violations = _merged(found)
    code = INCOMPLETE if unchecked else VIOLATIONS if violations else CLEAN
    doc = {"format": 1, "result": RESULTS[code], "exit": code, "only": only, "entries": asked,
           "validators": sorted(validators), "violations": violations, "unchecked": unchecked}
    try:
        md, js = report.write(folder, doc)
    except OSError as e:
        raise EchoError(f"the report cannot be written: {e}") from None
    return {**doc, "report": str(md), "json": str(js)}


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
    out = Path(out).resolve()
    report.clear(out)
    return out


def _unchecked(by: str, given: dict) -> dict:
    return {"by": by, "validator": given.get("validator"), "path": given.get("path"), "why": given["why"]}


def _run_kinds(kinds, asked: list[dict], files: list[str], only: list[str] | None,
               folder: Path) -> tuple[set[str], list[dict], list[dict]]:
    """(the names of the gates that ran, their violations, what was not checked). A kind that fails is a reason."""
    validators, found, unchecked = set(), [], []
    for cid, kind in kinds:
        payload = {"entries": copy.deepcopy(asked), "files": list(files), "only": None if only is None else list(only),
                   "out": str(folder / cid.replace(":", "."))}
        try:
            answer = kind(payload)
        except (Exception, SystemExit) as e:  # a kind that calls sys.exit ends itself, not the run
            unchecked.append(_unchecked(cid, {"why": _failure(e)}))
            continue
        validators.update(answer["validators"], (v["validator"] for v in answer["violations"]))
        found += answer["violations"]
        unchecked += [_unchecked(cid, u) for u in answer["unchecked"]]
    return validators, found, unchecked


def _failure(e: BaseException) -> str:
    if isinstance(e, (EchoError, Refuse)):
        return f"failed: {e}"
    traceback.print_exception(e, file=sys.stderr)
    at = traceback.extract_tb(e.__traceback__)[-1]
    return f"failed: {type(e).__name__}: {e} ({Path(at.filename).name}:{at.lineno})"


def _merged(found: list[dict]) -> list[dict]:
    """Every violation once: those equal in validator, path, line and kind are one, with the gravest grade and its
    why. The gravest come first."""
    best: dict[tuple, dict] = {}
    for v in found:
        v = {k: v.get(k) for k in ("grade", "path", "line", "kind", "validator", "why")}
        key = (v["validator"], v["path"], v["line"], v["kind"])
        if key not in best or v["grade"] < best[key]["grade"]:
            best[key] = v
    return sorted(best.values(), key=lambda v: (v["grade"], v["path"], v["line"] or 0, v["kind"], v["validator"]))
