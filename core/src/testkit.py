"""echo.testkit: what a unit's tests run in (spec/build.md, Tests). Never the real ECHO_HOME, never the clone's data.

`echo test` builds the tree and gives every test process ECHO_TEST_SET (the dev set under test) and
ECHO_TEST_BUILDS (where its artifacts lie). `Project()` makes a temporary ECHO_HOME holding a copy of that set and a
temporary git project whose client is pinned to it; `run(...)` calls the project's client.

    class MyTest(testkit.TestCase):
        def test_it(self):
            p = self.project(local={"requires": {"tasks": ">=1"}})
            r = p.run("tasks", "list")
            self.assertEqual(r.returncode, 0, r.stderr)
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

from . import build, sets, trees
from .host import remove_tree
from . import units as units_

CLIENT = Path(__file__).resolve().parent / "client.py"
_TEMPLATES: dict[str, Path] = {}
_TEMPLATES_ROOT: Path | None = None
_TEMPLATES_LOCK = threading.Lock()
TEMP_PREFIX = "echo-test-"  # every testkit temporary root; sweep_temp_dirs removes only these
LEGACY_TESTS_PREFIX = "echo-tests-"  # bundles/tests fixtures made before testkit.temp_root
TEMP_MAX_AGE = 24 * 60 * 60  # a day: old enough that no run still owns it


def temp_root() -> Path:
    """A new temporary directory for a test fixture. Its name marks it as testkit's, so an old one left by a
    killed run is removed by sweep_temp_dirs; remove it with remove_tree when the test ends."""
    return Path(tempfile.mkdtemp(prefix=TEMP_PREFIX))


def cleanup_temp_root(path: Path) -> None:
    """Remove a fixture's temporary root at teardown. A file another process still holds is left for a later
    sweep_temp_dirs instead of failing the test."""
    try:
        remove_tree(path)
    except OSError:
        pass


def _rename_legacy_root(path: Path) -> Path:
    """Move a verified stale legacy fixture root under testkit's prefix before deleting it, so a partial deletion
    stays recognizable to the next sweep."""
    for n in range(10):
        target = path.with_name(f"{TEMP_PREFIX}legacy-{os.getpid()}-{time.time_ns()}-{n}")
        if target.exists():
            continue
        try:
            os.rename(path, target)
        except FileExistsError:
            continue
        return target
    raise OSError(f"no free name to claim legacy root {path}")


def sweep_temp_dirs(root: Path | None = None, max_age: float = TEMP_MAX_AGE) -> int:
    """Remove testkit's temporary roots older than `max_age` seconds from a previous run. Only directories named
    with TEMP_PREFIX, and legacy bundles/tests fixture directories with the old prefix and its clone layout, are
    touched: a fresh directory of a concurrent run and anything else are left alone. Returns how many were removed."""
    base = Path(root) if root is not None else Path(tempfile.gettempdir())
    cutoff = time.time() - max_age
    removed = 0
    try:
        with os.scandir(base) as it:
            entries = list(it)
    except OSError:
        return 0
    for entry in entries:
        if not entry.name.startswith((TEMP_PREFIX, LEGACY_TESTS_PREFIX)):
            continue
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            stat = entry.stat(follow_symlinks=False)
            if stat.st_mtime >= cutoff:
                continue
            path = Path(entry.path)
            if entry.name.startswith(LEGACY_TESTS_PREFIX):
                if not ((path / "origin.git").is_dir() and (path / "project").is_dir()):
                    continue
                path = _rename_legacy_root(path)
        except OSError:
            continue
        try:
            remove_tree(path)
        except OSError:
            try:
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # keep a partial deletion retryable
            except OSError:
                pass
            continue
        removed += 1
    return removed


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr}")
    return r.stdout.strip()


def under_test() -> tuple[dict, Path]:
    """(the dev set under test, the store layout its artifacts lie in)."""
    s, b = os.environ.get("ECHO_TEST_SET"), os.environ.get("ECHO_TEST_BUILDS")
    if not s or not b:
        raise RuntimeError("not under `echo test`: ECHO_TEST_SET and ECHO_TEST_BUILDS are not set")
    return json.loads(Path(s).read_text(encoding="utf-8")), Path(b)


def _template_root() -> Path:
    global _TEMPLATES_ROOT
    if _TEMPLATES_ROOT is None:
        _TEMPLATES_ROOT = Path(tempfile.mkdtemp(prefix="echo-test-templates-"))
        atexit.register(remove_tree, _TEMPLATES_ROOT)
    return _TEMPLATES_ROOT


def _store_project(base: Path, set_doc: dict, available: dict, fixtures: dict, builds: Path) -> None:
    """Write one project's store and its empty git project into `base`: the store of `set_doc`, the client and its
    pin, no commit (every Project commits its own files); fixtures built into the store."""
    store = base / "home" / "store"
    store.mkdir(parents=True)
    trees.build_units(fixtures, available, store, "release:0.0.0")
    entries = {"core": set_doc["core"], **set_doc["units"]}
    for n, entry in entries.items():
        if n not in fixtures:
            src = build.artifact_dir(builds, available[n], entry["hash"])
            shutil.copytree(src, build.artifact_dir(store, available[n], entry["hash"]))
    sets.write(set_doc, store)
    root = base / "project"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@echo")
    _git(root, "config", "user.name", "echo test")
    client = root / "_echo" / "client"
    client.mkdir(parents=True)
    shutil.copyfile(CLIENT, client / "echo.py")
    (client / "echo.pin").write_text(json.dumps({"client": 1, **set_doc}, indent=1) + "\n", encoding="utf-8")


def _build_template(set_doc: dict, available: dict, fixtures: dict, builds: Path) -> Path:
    """One project template built under the process's template root."""
    base = Path(tempfile.mkdtemp(prefix="tpl-", dir=_template_root()))
    try:
        _store_project(base, set_doc, available, fixtures, builds)
        return base
    except BaseException:
        remove_tree(base)
        raise


def _template(set_doc: dict, available: dict, fixtures: dict, builds: Path) -> Path:
    """The template of `set_doc`, built once per process; every Project copies it for itself."""
    key = build.sha(build.canonical(set_doc))
    with _TEMPLATES_LOCK:
        found = _TEMPLATES.get(key)
        if found is None:
            found = _build_template(set_doc, available, fixtures, builds)
            _TEMPLATES[key] = found
        return found


def _windows_set_env(name: str, value: str | None) -> None:
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.SetEnvironmentVariableW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    kernel.SetEnvironmentVariableW.restype = wintypes.BOOL
    if not kernel.SetEnvironmentVariableW(name, value):
        err = ctypes.get_last_error()
        if value is None and err == 203:  # ERROR_ENVVAR_NOT_FOUND
            return
        raise ctypes.WinError(err)


def _set_env(name: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(name, None)
        if os.name == "nt":
            # os.environ.pop leaves a native variable that SetEnvironmentVariableW created for an empty value.
            _windows_set_env(name, None)
        return
    os.environ[name] = value
    if value == "" and os.name == "nt":
        # os.environ[name] = "" leaves the key in Python's mapping but removes it from the Windows process environment;
        # an empty inherited process variable (GIT_CONFIG_VALUE_0) must stay there for child git processes.
        _windows_set_env(name, "")


@contextmanager
def environ(changes: dict[str, str | None]):
    """Set the named environment variables (`None`: unset them) for the block, and on exit restore only those names.

    Never clear and refill os.environ: on Windows that drops a variable whose value is empty, and every later git in
    the process fails."""
    saved = {k: os.environ.get(k) for k in changes}
    try:
        for k, v in changes.items():
            _set_env(k, v)
        yield
    finally:
        for k, v in saved.items():
            _set_env(k, v)


class Project:
    """A temporary ECHO_HOME + git project on the set under test (or only `units` of it and what they require)."""

    def __init__(self, units: list[str] | None = None, local: dict | None = None, files: dict | None = None,
                 extra: list[Path] | None = None, under: tuple[dict, Path] | None = None):
        """`units`: the units of the set under test the project needs (default: all); `extra`: unit source
        directories built into the project's store and added to its set (fixture units); `local`: the project's
        unit.json beyond its name; `files`: more files of the project, committed with it; `under`: (a set, the store
        layout of its artifacts) in place of the set under test (`echo release` checks its artifacts so)."""
        doc, builds = under or under_test()
        names = list(doc["units"]) if units is None else units
        entries = {"core": doc["core"], **doc["units"]}
        available = {n: _stub(n, e, builds) for n, e in entries.items()}
        fixtures = {u.name: u for u in (units_.read(Path(d)) for d in extra or [])}
        available.update(fixtures)
        for u in fixtures.values():
            u.hash, u.origin = build.recipe(u, sets.dirs_for(u, available))[0], "release:0.0.0"
        for n, u in fixtures.items():
            entries[n] = {"from": "release:0.0.0", "api": u.contract, "hash": u.hash}
        wanted = sets.closure(available, names + list(fixtures) + list((local or {}).get("requires", {})))
        pin_entries = {n: {**entries[n], "from": "release:0.0.0"} for n in wanted}
        set_doc = {"set": 1, "core": pin_entries["core"], "units": {n: e for n, e in pin_entries.items() if n != "core"}}
        self.tmp = temp_root()
        self.home = self.tmp / "home"
        self.root = self.tmp / "project"
        try:
            if under is not None:
                # The supplied store is the test's own: never replace its artifacts with a cached template's.
                _store_project(self.tmp, set_doc, available, fixtures, builds)
            else:
                template = _template(set_doc, available, fixtures, builds)
                shutil.copytree(template / "home" / "store", self.home / "store")
                shutil.copytree(template / "project", self.root)
            self.set_path = self.home / "store" / "sets" / f"{sets.set_hash(set_doc)}.json"
            self._runtimes = []
            if local is not None:
                self.local(local)
            for rel, text in (files or {}).items():
                self.write(rel, text)
            _git(self.root, "add", "-A")
            _git(self.root, "commit", "-q", "-m", "init")
        except BaseException:
            remove_tree(self.tmp)
            raise

    def write(self, rel: str, text: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        return p

    def local(self, unit: dict) -> Path:
        """The project's unit.json written: `unit` beyond its name, description and api (not committed)."""
        return self.write("_echo/local/unit.json", json.dumps({"name": "local", "description": "the test project.",
                                                               "api": 1, **unit}, indent=1))

    def env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_") or k.startswith("ECHO_TEST_")}
        return {**env, "ECHO_HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
                **extra}

    def run(self, *argv: str, input: str | None = None, cwd: Path | None = None, env: dict | None = None):
        return subprocess.run([sys.executable, str(self.root / "_echo" / "client" / "echo.py"), *argv],
                              cwd=cwd or self.root, input=input, capture_output=True, text=True, encoding="utf-8",
                              env=self.env(**(env or {})))

    def git(self, *args: str) -> str:
        return _git(self.root, *args)

    def echo1(self, files: dict[str, str | bytes], installed: dict | None = None) -> Path:
        """An echo 1 `_echo/` beside the project, as `echo-install import` keeps it: `files` under it (text or
        bytes), `installed` its bundles.json items ({"file:<rel>": hash, "area:<name>": ..., ...}). For a core:import
        test: `run("import", str(path))`."""
        v1 = self.tmp / "v1" / "_echo"
        for rel, data in {"echo.py": "", **files}.items():
            f = v1 / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        if installed is not None:
            (v1 / "bundles.json").write_text(json.dumps({"b": {"items": installed}}), encoding="utf-8")
        return v1

    def local_doc(self) -> dict:
        """The project's `_echo/local/unit.json` as it is now."""
        return json.loads((self.root / "_echo" / "local" / "unit.json").read_text(encoding="utf-8"))

    def api(self, unit: str = "local"):
        """An echo.api of `unit` on this project, in the test's own process (for calling a unit's functions)."""
        from .api import Api
        from .runtime import Runtime
        rt = Runtime(self.root, self.set_path, self.home)
        self._runtimes.append(rt)
        return Api(rt, unit)

    def close(self) -> None:
        for rt in self._runtimes:
            rt.close()
        cleanup_temp_root(self.tmp)


# A stand-in agent (a unit command): `stand_in` puts the script
# `_echo/local/stand/<name>.py` into the project and answers the command `local stand <name>`; the local unit's command
# `stand` (STAND_COMMANDS in its commands, STAND_PY as its src/stand.py) runs that script in its process, its
# __file__ the script's path, a SystemExit its exit code. The script is read from the worktree the agent runs for:
# commit it when agents run in other worktrees (slots).
STAND_COMMANDS = {"stand": "stand:run"}
STAND_PY = """import runpy
import sys


def run(api, argv):
    path = api.project.root / "_echo" / "local" / "stand" / (argv[0] + ".py")
    sys.argv = [str(path), *argv[1:]]
    try:
        runpy.run_path(str(path), init_globals={"api": api}, run_name="__main__")
    except SystemExit as e:
        if e.code is None or isinstance(e.code, int):
            return e.code or 0
        print(e.code, file=sys.stderr)
        return 1
    finally:
        sys.stdout.flush()
    return 0
"""


def stand_in(p: Project, name: str, code: str) -> str:
    """The stand-in agent `name` running `code` in project `p` (not committed): its command."""
    p.write("_echo/local/src/stand.py", STAND_PY)
    p.write(f"_echo/local/stand/{name}.py", code)
    return f"local stand {name}"


STAND_ADAPTER = """from echo_ext.agents.adapters import common, script
from echo_ext.agents.adapters.script import export, limits, reply, safe_point, spend


def health(inst):
    return True


def start(inst, model, call, session=None):
    inst["command"] = model["model"]
    return script.start(inst, model, call, session)


resume = common.resume_with(start)


def classify(inst, log, code):
    return common.final_error(log, code, lambda event: None) if code else "other"
"""


IN_PROCESS_STAND_ADAPTER = """import io
import os
import runpy
import sys
import traceback
import uuid
from pathlib import Path
from echo_ext.agents.adapters import common, script
from echo_ext.agents.adapters.script import export, limits, reply, safe_point, spend


class Done:
    echo_group = None

    def __init__(self, code, args):
        self.pid = os.getpid()
        self.returncode = code
        self.args = args

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


def health(inst):
    return True


def _run(inst, call, session, native, argv, body):
    folder = Path(call["cwd"])
    env = {**common.environment(inst, {}), "ECHO_AGENT_SESSION": native,
           "ECHO_AGENT_RESUME": session or ""}
    saved_env = {k: os.environ.get(k) for k in env}
    saved_io = sys.stdin, sys.stdout, sys.stderr, sys.argv
    cwd = os.getcwd()
    code = 0
    try:
        os.environ.update(env)
        os.chdir(folder)
        if argv is not None:
            sys.argv = [argv]
        with open(call["log"], "w", encoding="utf-8") as out:
            sys.stdin = io.StringIO(common.prompt(inst, call, session))
            sys.stdout = out
            sys.stderr = out
            try:
                body(folder)
            except SystemExit as e:
                if e.code is None:
                    code = 0
                elif isinstance(e.code, int):
                    code = e.code
                else:
                    print(e.code, file=sys.stderr)
                    code = 1
            except BaseException:
                traceback.print_exc()
                code = 1
            finally:
                try:
                    sys.stdout.flush()
                except Exception:
                    pass
    finally:
        sys.stdin, sys.stdout, sys.stderr, sys.argv = saved_io
        os.chdir(cwd)
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return code


def start(inst, model, call, session=None):
    if model is not None:
        inst["command"] = model["model"]
    parts = inst["command"].split()
    api = inst.get("_api")
    folder = Path(call["cwd"])
    native = session or uuid.uuid4().hex
    if api is not None and len(parts) == 3 and parts[:2] == ["local", "stand"]:
        path = folder / "_echo" / "local" / "stand" / (parts[2] + ".py")
        if not path.is_file():
            root = Path(api.project.root)
            alt = root / "_echo" / "local" / "stand" / (parts[2] + ".py")
            if alt.is_file():
                path = alt
        if path.is_file():
            def body(where):
                runpy.run_path(str(path), init_globals={"api": api}, run_name="__main__")
            code = _run(inst, call, session, native, str(path), body)
            return Done(code, [sys.executable, str(path)]), native
    if api is not None and len(parts) >= 2 and parts[:2] != ["local", "stand"]:
        def body(where):
            rt = api._rt
            same = os.path.normcase(str(where.resolve())) == os.path.normcase(str(Path(rt.root).resolve()))
            scope = None if same else api.scope(where)
            try:
                code = api.dispatch(list(parts), runtime=scope or rt)
                if code:
                    raise SystemExit(code)
            finally:
                if scope is not None:
                    scope.close()
        code = _run(inst, call, session, native, None, body)
        return Done(code, [sys.executable, *parts]), native
    return script.start(inst, model, call, session)


resume = common.resume_with(start)


def classify(inst, log, code):
    return common.final_error(log, code, lambda event: None) if code else "other"
"""


def stand_registry(p: Project, models: dict, scripts=(), in_process: bool = False):
    """Private machine with a custom adapter for stand-in models and real unit command instances; in_process: the
    model adapter runs the stand script in the agent client process instead of spawning its command."""
    path = p.home / "stand.py"
    path.write_text(IN_PROCESS_STAND_ADAPTER if in_process else STAND_ADAPTER, encoding="utf-8")
    script_path = p.home / "script_stand.py"
    if in_process:
        script_path.write_text("modelless = True\n\n" + IN_PROCESS_STAND_ADAPTER, encoding="utf-8")
    instances = {unit: {"home": str(p.home), "type": "stand" if in_process else "script", "tags": [unit],
                        **({"adapter": str(script_path)} if in_process else {}),
                        "command": unit + " session", "max_parallel": 16} for unit in scripts}
    if models:
        instances["stand"] = {"home": str(p.home), "type": "stand", "adapter": str(path),
                              "tags": ["local", "work"], "max_parallel": 16}
    registry = {"instances": instances,
                "models": {tag: {"tags": [tag], "runs_on": {"stand": {"model": cmd}}} for tag, cmd in models.items()}}
    settings = {"studio": {"enabled": False}, "agents": registry}
    (p.home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")


def alone(name: str) -> int:
    """`check` of a project holding only `name` and what it requires (spec/build.md, Tests): a unit that leans on
    something it does not require fails here; prints check's output on failure."""
    p = Project([name], local={"requires": {name: ">=1"}} if name != "core" else None)
    try:
        r = p.run("check")
        if r.returncode != 0:
            print(f"{name} alone: check failed\n{r.stdout}{r.stderr}")
        return r.returncode
    finally:
        p.close()


def module(dotted: str):
    """A module of a unit of the set under test, e.g. `module("agents.client")` -> echo_ext.agents.client: for testing a
    unit's functions without a project."""
    import importlib
    from .runtime import Finder
    unit, _, rest = dotted.partition(".")
    doc, builds = under_test()
    if unit not in doc["units"]:
        raise RuntimeError(f"no unit {unit} in the set under test")
    global _finder
    if _finder is None:
        dirs = {}
        for name, entry in doc["units"].items():
            u = _stub(name, entry, builds)
            dirs[u.package] = u.path / "py" / Path(*u.package.split("."))
        _finder = Finder(dirs)
        sys.meta_path.insert(0, _finder)
    return importlib.import_module(units_.package(unit) + ("." + rest if rest else ""))


_finder = None


def _stub(name: str, entry: dict, builds: Path):
    d = build.artifact_dir(builds, units_.Unit(Path(), {"name": name}), entry["hash"])
    u = units_.read(d)
    u.hash = entry["hash"]
    return u


class TestCase(unittest.TestCase):
    def temp_root(self) -> Path:
        """A temporary root for this test, removed with remove_tree when it ends."""
        d = temp_root()
        self.addCleanup(cleanup_temp_root, d)
        return d

    def project(self, **kw) -> Project:
        p = Project(**kw)
        self.addCleanup(p.close)
        return p
