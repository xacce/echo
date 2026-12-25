"""The runtime: a set loaded for one worktree. Finds artifacts, exposes units' packages, resolves points."""
import copy
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import os
import sys
from pathlib import Path

from . import build, schema, sets, stores, trees, units
from .errors import EchoError
from .host import OWNER_ENV, build_roots, common_dir, git, git_dir, home

LOCAL_DIR = Path("_echo") / "local"


class Finder(importlib.abc.MetaPathFinder):
    """`echo_ext.<pkg>` for the units of the set only: nothing else on disk is importable under that name."""

    def __init__(self, pkgdirs: dict[str, Path], blocked: set[str] | None = None):
        self.pkgdirs = pkgdirs
        self.blocked = blocked or set()

    def find_spec(self, fullname, path, target=None):
        if fullname == "echo_ext":
            spec = importlib.machinery.ModuleSpec("echo_ext", None, is_package=True)
            spec.submodule_search_locations = []
            return spec
        if any(fullname == b or fullname.startswith(b + ".") for b in self.blocked):
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        d = self.pkgdirs.get(fullname)
        if d is None:
            return None
        init = d / "__init__.py"
        if init.is_file():
            return importlib.util.spec_from_file_location(fullname, init, submodule_search_locations=[str(d)])
        spec = importlib.machinery.ModuleSpec(fullname, None, is_package=True)
        spec.submodule_search_locations = [str(d)]
        return spec


def deps_of(members) -> list[str]:
    return sorted({d for u in members for d in u.data.get("python", {}).get("deps", [])})


def deps_key(deps: list[str]) -> str:
    return build.sha(build.canonical(sorted(deps)))



def _worktree_paths(root: Path, clone_common: Path) -> tuple[Path, Path]:
    """(git dir, common dir) of the worktree root at `root`, without starting git for a `.git` directory or file; a
    subdirectory or a worktree of another clone is refused."""
    bad = EchoError(f"{root} is not a worktree of this clone ({clone_common})")
    dot = root / ".git"
    if dot.is_dir():
        gd = dot.resolve()
    elif dot.is_file():
        try:
            line = dot.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            raise bad from None
        if not line.startswith("gitdir:"):
            raise bad
        target = Path(line[len("gitdir:"):].strip())
        gd = (target if target.is_absolute() else root / target).resolve()
    else:
        try:
            top = Path(git(root, "rev-parse", "--show-toplevel")).resolve()
        except EchoError:
            raise bad from None
        if os.path.normcase(str(top)) != os.path.normcase(str(root)):
            raise bad
        gd = Path(git_dir(root)).resolve()
    common = gd
    marker = gd / "commondir"
    if marker.is_file():
        try:
            line = marker.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            raise bad from None
        target = Path(line)
        common = (target if target.is_absolute() else gd / target).resolve()
    if os.path.normcase(str(common)) != os.path.normcase(str(Path(clone_common).resolve())):
        raise bad
    return gd, common


class Runtime:
    def __init__(self, root: Path, set_path: Path, echo_home: Path | None = None):
        self.root = root
        self.home = echo_home or home()
        self.git_dir = git_dir(root)
        self.common_dir = common_dir(root)
        self.set_path = set_path
        self.doc = sets.read(set_path)
        self.set_hash = sets.set_hash(self.doc)
        self.members = self._load()
        self.by = {u.name: u for u in self.members}
        sets.check(self.members)
        self._check_local()
        self.pkgdirs = {u.package: u.extra["pkgdir"] for u in self.members if u.name != "core"}
        self._finder = Finder(self.pkgdirs)
        sys.meta_path.insert(0, self._finder)
        self.pyenv = self._pyenv()
        if self.pyenv:
            sys.path.append(str(self.pyenv))
        self._settings: dict[str, dict] = {}
        self._active = self.common_dir / "echo" / "active" / f"{os.getpid()}.json"
        stores.write_atomic(self._active, json.dumps({"pid": os.getpid(), "worktree": str(root),
                                                      "set": str(set_path), "hash": self.set_hash}).encode())

    def _pyenv(self) -> Path | None:
        """The Python environment holding the set's python.deps (spec/build.md); None when no unit has deps."""
        deps = deps_of(self.members)
        if not deps:
            return None
        d = self.home / "store" / "env" / deps_key(deps)
        if not d.is_dir():
            raise EchoError(f"python packages {', '.join(deps)} are not installed: run echo-install attach")
        return d

    # loading ------------------------------------------------------------------------------------------------------

    def _load(self) -> list[units.Unit]:
        found = {}
        entries = {"core": self.doc["core"], **self.doc["units"]}
        roots = build_roots(self.common_dir, self.home)
        for name, entry in entries.items():
            u = trees.installed(name, entry, roots)
            if u.name != name:
                raise EchoError(f"{u.path}: unit {u.name!r}, the set names it {name!r}")
            u.extra["pkgdir"] = u.path / "py" / Path(*u.package.split("."))
            found[name] = u
        local = self.root / LOCAL_DIR
        if "local" not in found and (local / "unit.json").is_file():
            u = units.read(local)
            if u.name != "local":
                raise EchoError(f"{local / 'unit.json'}: the project's unit is named local")
            u.origin = f"tree:{local}"
            u.extra["pkgdir"] = local / "src"
            u.extra["source"] = True
            found["local"] = u
        order = sets.topo(set(found), {n: set(u.requires) for n, u in found.items()})
        return [found[n] for n in order]

    def _check_local(self) -> None:
        local = self.by.get("local")
        if local is None:
            return
        known = self.contribution_ids() | self.file_ids()
        for cid in local.data.get("disable", []) + list(local.data.get("override", {})):
            if cid not in known:
                raise EchoError(f"local: {cid}: no such contribution or file in the set")

    def contribution_ids(self) -> set[str]:
        return {f"{u.name}:{c['id']}" for u in self.members for items in u.contrib.values() for c in items}

    def file_ids(self) -> set[str]:
        return {fid for d in sets.point_dirs(self.members) for fid, _, _ in self._dir_files(d)}

    def _dir_files(self, d: str):
        for u in self.members:
            top = u.path / d
            if top.is_dir():
                for p in sorted(top.rglob("*")):
                    if p.is_file() and "__pycache__" not in p.parts:
                        yield f"{u.name}:{d}/{p.relative_to(top).as_posix()}", u, p

    # points -------------------------------------------------------------------------------------------------------

    def point_spec(self, qname: str) -> tuple[units.Unit, dict]:
        owner, _, name = qname.partition(":")
        u = self.by.get(owner)
        if u is None or name not in u.points:
            raise EchoError(f"no point {qname} in this set")
        return u, u.points[name]

    def effective(self, target: str) -> list[tuple[str, units.Unit, dict]]:
        """Contributions to `target` after local's disable and override."""
        local = self.by.get("local")
        disabled = set(local.data.get("disable", [])) if local else set()
        override = local.data.get("override", {}) if local else {}
        out = []
        for cid, u, c in sets.contributions(self.members, target):
            if cid in disabled:
                continue
            if cid in override and "run" in override[cid]:
                o = override[cid]
                self._check_base(cid, o, self.handler_source(u, c["run"]))
                c = {**c, "run": o["run"]}
                u = local
            out.append((cid, u, c))
        return out

    def files(self, target: str) -> list[tuple[str, Path]]:
        _, spec = self.point_spec(target)
        if not spec.get("dir"):
            raise EchoError(f"{target} takes values, not files")
        local = self.by.get("local")
        disabled = set(local.data.get("disable", [])) if local else set()
        override = local.data.get("override", {}) if local else {}
        out = []
        for fid, u, p in self._dir_files(spec["dir"]):
            if fid in disabled:
                continue
            if fid in override:
                o = override[fid]
                self._check_base(fid, o, p)
                p = local.path / o["file"]
            out.append((fid, p))
        return out

    def _check_base(self, cid: str, o: dict, original: Path | None) -> None:
        if original is None:
            return
        if build.sha(build.content(original)) != o["base"]:
            raise EchoError(f"override of {cid} is stale: the original changed, see `echo where {cid}`")

    def handler_source(self, u: units.Unit, handler: str) -> Path | None:
        module = handler.partition(":")[0]
        base = u.extra["pkgdir"] / Path(*module.split("."))
        for p in (base.with_suffix(".py"), base / "__init__.py"):
            if p.is_file():
                return p
        return None

    def handler(self, u: units.Unit, handler: str):
        module, _, func = handler.partition(":")
        mod = importlib.import_module(f"{u.package}.{module}")
        return getattr(mod, func)

    # settings -----------------------------------------------------------------------------------------------------

    def settings(self, name: str) -> dict:
        if name in self._settings:
            return self._settings[name]
        u = self.by[name]
        spec = u.data.get("settings", {})
        sch = spec.get("schema", {"type": "object"})
        props = sch.get("properties", {})
        value = {k: copy.deepcopy(v["default"]) for k, v in props.items() if isinstance(v, dict) and "default" in v}
        local = self.by.get("local")
        if local is not None:
            value.update(local.data.get("configure", {}).get(name, {}))
        machine = self._machine_settings().get(name, {})
        allowed = set(spec.get("machine", []))
        bad = sorted(set(machine) - allowed)
        if bad:
            raise EchoError(f"{self.home / 'settings.json'}: {name}: {', '.join(bad)} may not be set by a machine")
        value.update(machine)
        value = copy.deepcopy(value)
        unknown = sorted(set(value) - set(props))
        if unknown:
            raise EchoError(f"settings of {name}: unknown {', '.join(unknown)}")
        errs = schema.errors(value, sch)
        if errs:
            raise EchoError(f"settings of {name}:\n  " + "\n  ".join(errs))
        self._settings[name] = value
        return value

    def _machine_settings(self) -> dict:
        p = self.home / "settings.json"
        if not p.is_file():
            return {}
        try:
            return json.loads(p.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise EchoError(f"{p}: {e}")

    # data ---------------------------------------------------------------------------------------------------------

    def store(self, unit: str, name: str) -> stores.Store:
        u = self.by[unit]
        spec = u.stores.get(name)
        if spec is None:
            raise EchoError(f"{unit} has no store {name!r}")
        path = stores.location(spec["scope"], unit, name, self.root, self.common_dir, self.home)
        lock = self.git_dir / "echo" / "locks" / unit / f"{name}.lock" if spec["scope"] == "git" else None
        return stores.Store(unit, name, spec, path, lock).open()

    # processes ----------------------------------------------------------------------------------------------------

    def core_py(self) -> Path:
        return Path(sys.modules["echo"].__file__).resolve().parent.parent

    def target(self, build: Path | str | None = None) -> tuple[Path, Path]:
        """(set, the py of its core) a child runs on: `build` (another set's path: a chain's), this set when None.
        A set whose file or core is gone is an error: a child is never moved onto another set silently."""
        if build is None or Path(build) == self.set_path:
            return self.set_path, self.core_py()
        path = Path(build)
        core = trees.installed("core", sets.read(path)["core"], build_roots(self.common_dir, self.home))
        return path, core.path / "py"

    def env(self) -> dict:
        env = {**{k: v for k, v in os.environ.items() if k != OWNER_ENV}, "ECHO_BUILD": str(self.set_path), "ECHO_HOME": str(self.home),
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
        if self.pyenv:
            env["PYTHONPATH"] = os.pathsep.join(p for p in (str(self.pyenv), os.environ.get("PYTHONPATH")) if p)
        return env

    def scope(self, root: Path | str) -> "Runtime":
        """A runtime of this same set for the worktree at `root` (another worktree of this clone): installed units are
        reused, the worktree's `_echo/local` unit is loaded and validated, its settings cache is fresh and its local
        modules are isolated while the scope lives. The caller owns it: `close()` restores this runtime's local
        modules and never touches its active record."""
        target = Path(root).resolve()
        git_dir_, common_dir_ = _worktree_paths(target, self.common_dir)
        scope = copy.copy(self)
        scope.root, scope.git_dir, scope.common_dir = target, git_dir_, common_dir_
        scope._settings = {}
        installed = [u for u in self.members if u.name != "local"]
        found = {u.name: u for u in installed}
        local_dir = target / LOCAL_DIR
        if (local_dir / "unit.json").is_file():
            local = units.read(local_dir)
            if local.name != "local":
                raise EchoError(f"{local_dir / 'unit.json'}: the project's unit is named local")
            local.origin = f"tree:{local_dir}"
            local.extra["pkgdir"] = local_dir / "src"
            local.extra["source"] = True
            found["local"] = local
        order = sets.topo(set(found), {n: set(u.requires) for n, u in found.items()})
        scope.members = [found[n] for n in order]
        scope.by = {u.name: u for u in scope.members}
        sets.check(scope.members)
        scope._check_local()
        scope.pkgdirs = {u.package: u.extra["pkgdir"] for u in scope.members if u.name != "core"}
        scope.pyenv = scope._pyenv()
        saved = {name: mod for name, mod in sys.modules.items()
                 if name == "echo_ext.local" or name.startswith("echo_ext.local.")}
        for name in saved:
            del sys.modules[name]
        scope._saved_local = saved
        parent = sys.modules.get("echo_ext")
        missing = object()
        scope._saved_local_attr = getattr(parent, "local", missing) if parent is not None else missing
        if parent is not None and hasattr(parent, "local"):
            delattr(parent, "local")
        scope._local_sentinel = missing
        blocked = set() if "local" in found else {"echo_ext.local"}
        scope._scoped, scope._closed, scope._pyenv_added = True, False, False
        scope._finder = Finder(scope.pkgdirs, blocked)
        sys.meta_path.insert(0, scope._finder)
        if scope.pyenv and str(scope.pyenv) not in sys.path:
            sys.path.append(str(scope.pyenv))
            scope._pyenv_added = True
        return scope

    def _close_scoped(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._finder in sys.meta_path:
            sys.meta_path.remove(self._finder)
        for name in [m for m in sys.modules if m == "echo_ext.local" or m.startswith("echo_ext.local.")]:
            del sys.modules[name]
        sys.modules.update(self._saved_local)
        parent = sys.modules.get("echo_ext")
        if parent is not None:
            if self._saved_local_attr is not self._local_sentinel:
                setattr(parent, "local", self._saved_local_attr)
            elif hasattr(parent, "local"):
                delattr(parent, "local")
        if self._pyenv_added:
            try:
                sys.path.remove(str(self.pyenv))
            except ValueError:
                pass

    def close(self) -> None:
        if getattr(self, "_scoped", False):
            self._close_scoped()
            return
        try:
            self._active.unlink()
        except OSError:
            pass
        if self._finder in sys.meta_path:
            sys.meta_path.remove(self._finder)
        for name in [m for m in sys.modules if m.split(".")[0] == "echo_ext" and
                     any(m == pkg or m.startswith(pkg + ".") for pkg in self.pkgdirs)]:
            del sys.modules[name]  # another runtime in this process (a test) loads its own units
