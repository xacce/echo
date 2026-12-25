"""echo.api: all a unit gets from core (spec/api.md). A handler or command receives an `Api` bound to its unit."""
import json
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import schema
from .errors import Busy, EchoError, Refuse, Refused
from .host import gh_command, owner_confirm, python_launcher, python_m

__all__ = ["Api", "Busy", "EchoError", "Refuse", "Refused"]


@dataclass(frozen=True)
class UnitInfo:
    name: str
    version: str
    contract: int
    path: Path

    def resource(self, rel: str) -> Path:
        p = self.path / rel
        if not p.exists():
            raise EchoError(f"{self.name}: no resource {rel}")
        return p


@dataclass(frozen=True)
class ProjectInfo:
    root: Path
    git_dir: Path
    common_dir: Path


@dataclass(frozen=True)
class SetInfo:
    hash: str
    path: Path


class Point:
    def __init__(self, api: "Api", qname: str):
        self.api, self.qname = api, qname
        self.owner, self.spec = api._rt.point_spec(qname)

    def _mode(self, *modes: str) -> None:
        if self.spec["mode"] not in modes:
            raise EchoError(f"{self.qname} is a {self.spec['mode']} point")

    def values(self) -> list[tuple[str, object]]:
        self._mode("data")
        if self.spec.get("dir"):
            raise EchoError(f"{self.qname} takes files: use files()")
        return [(cid, c["value"]) for cid, _, c in self.api._rt.effective(self.qname)]

    def files(self) -> list[tuple[str, Path]]:
        self._mode("data")
        return self.api._rt.files(self.qname)

    def _check_payload(self, payload) -> None:
        if "schema" in self.spec:
            errs = schema.errors(payload, self.spec["schema"])
            if errs:
                raise EchoError(f"{self.qname}: payload:\n  " + "\n  ".join(errs))

    def _run(self, cid: str, unit, c: dict, payload, fn=None):
        rt = self.api._rt
        if c.get("exec") == "process":
            r = subprocess.run([*python_m("echo.run"), str(rt.root), cid, self.qname],
                               input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                               env={**rt.env(), "PYTHONPATH": str(rt.core_py())})
            if r.returncode == 2:
                raise Refuse(r.stderr.strip())
            if r.returncode != 0:
                raise EchoError(f"{cid}: failed (exit code {r.returncode}):\n{r.stderr.strip()}")
            return json.loads(r.stdout) if r.stdout.strip() else None
        result = (fn or rt.handler(unit, c["run"]))(Api(rt, unit.name), payload)
        if "result" in self.spec and self.spec["mode"] in ("call", "provide"):
            errs = schema.errors(result, self.spec["result"])
            if errs:
                raise EchoError(f"{cid}: result for {self.qname}:\n  " + "\n  ".join(errs))
        return result

    def call(self, payload=None) -> list[tuple[str, object]]:
        self._mode("call")
        self._check_payload(payload)
        return [(cid, self._run(cid, u, c, payload)) for cid, u, c in self.api._rt.effective(self.qname)]

    def handlers(self) -> list[tuple[str, object]]:
        """call: every contribution in order as `(id, run)`; `run(payload)` calls that one alone (payload and result
        checked as `call` does): for an owner that runs them its own way, each failure its own. In-process handlers
        are loaded here, in the caller's thread, so runs in threads never import at once (Python hands a thread that
        imports beside another a partly initialized module); one that fails to load fails its own run."""
        self._mode("call")

        def one(cid, u, c):
            fn, fault = None, None
            if c.get("exec") != "process":
                try:
                    fn = self.api._rt.handler(u, c["run"])
                except SystemExit as e:
                    code = 0 if e.code is None else e.code
                    if not isinstance(code, int):
                        code = 1  # as for a message passed to sys.exit
                    fault = EchoError(f"{cid}: SystemExit while loading handler (exit code {code})")
                except Exception as e:  # its own failure, raised by its run
                    fault = e

            def run(payload=None):
                if fault is not None:
                    raise fault
                self._check_payload(payload)
                return self._run(cid, u, c, payload, fn)
            return run
        return [(cid, one(cid, u, c)) for cid, u, c in self.api._rt.effective(self.qname)]

    def veto(self, payload=None, units: list[str] | None = None) -> None:
        """`units`: only the contributions of these units (all when None)."""
        self._mode("veto")
        self._check_payload(payload)
        reasons = []
        for cid, u, c in self.api._rt.effective(self.qname):
            if units is not None and u.name not in units:
                continue
            try:
                self._run(cid, u, c, payload)
            except Refuse as e:
                reasons.append((cid, str(e)))
                if not self.spec.get("collect"):
                    break
        if reasons:
            raise Refused(self.qname, reasons)

    def provider(self):
        self._mode("provide")
        found = self.api._rt.effective(self.qname)
        if len(found) > 1:
            raise EchoError(f"{self.qname}: {len(found)} providers ({', '.join(c for c, _, _ in found)}); one may "
                            f"provide it: local disables the others")
        if not found:
            if self.spec.get("optional", True) is False:
                raise EchoError(f"{self.qname}: no provider in this set")
            return None
        cid, u, c = found[0]

        def provide(payload=None):
            self._check_payload(payload)
            return self._run(cid, u, c, payload)
        return provide


class Api:
    Busy = Busy
    EchoError = EchoError
    Refuse = Refuse
    Refused = Refused

    def __init__(self, rt, unit: str):
        self._rt = rt
        u = rt.by[unit]
        self.unit = UnitInfo(u.name, u.hash, u.contract, u.path)
        self.project = ProjectInfo(rt.root, rt.git_dir, rt.common_dir)
        self.set = SetInfo(rt.set_hash, rt.set_path)

    @property
    def machine(self) -> Path:
        return self._rt.home

    @property
    def settings(self) -> dict:
        return self._rt.settings(self.unit.name)

    def of(self, unit: str) -> "Api":
        """The api of a unit this one requires (directly or through others), or this one's own: what that unit's
        exported functions act as when another unit calls them (its stores, its settings). A unit not required is
        refused: its stores and settings are not this unit's to reach."""
        if unit == self.unit.name:
            return self
        seen, todo = set(), [self.unit.name]
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo += list(self._rt.by[n].requires)
        if unit not in seen:
            raise EchoError(f"{self.unit.name} does not require {unit}: {unit}'s stores and settings are not "
                            f"{self.unit.name}'s to reach")
        return Api(self._rt, unit)

    def units(self) -> list[UnitInfo]:
        return [UnitInfo(u.name, u.hash, u.contract, u.path) for u in self._rt.members]

    def point(self, qname: str) -> Point:
        return Point(self, qname)

    def store(self, name: str):
        return self._rt.store(self.unit.name, name)

    @contextmanager
    def lock(self, *names: str):
        with ExitStack() as stack:
            for n in sorted(names):
                stack.enter_context(self.store(n).lock())
            yield

    def env(self, build: Path | str | None = None) -> dict:
        """The environment a child must get to stay on this set, or on `build` (another set's path: a chain's)."""
        set_path, core_py = self._rt.target(build)
        return self._rt.env() | {"ECHO_BUILD": str(set_path), "PYTHONPATH": str(core_py)}

    def python(self) -> str:
        return sys.executable

    def python_launcher(self) -> str:
        """The Python command a generated launcher runs: `python` on Windows, `python3` elsewhere (spec/api.md)."""
        return python_launcher()

    def _worktree(self, root: Path | str | None) -> Path:
        """The project root a child runs for: this one, or another worktree of this clone (a borrowed slot)."""
        if root is None:
            return self._rt.root
        from .host import common_dir, git
        root = Path(root)
        try:
            same = (root.is_dir() and Path(git(root, "rev-parse", "--show-toplevel")).resolve() == root.resolve()
                    and common_dir(root).resolve() == Path(self._rt.common_dir).resolve())
        except EchoError:
            same = False
        if not same:
            raise EchoError(f"{root} is not a worktree of this clone ({self._rt.common_dir})")
        return root

    def command(self, unit: str, command: str, argv=(), build: Path | str | None = None,
                root: Path | str | None = None) -> list[str]:
        """The argv of a unit's command on this set or on `build`, for this worktree or `root` (another worktree of
        this clone); run it with `env(build)` (spec/api.md)."""
        set_path, _ = self._rt.target(build)
        return [*python_m("echo.boot"), str(self._worktree(root)), str(set_path), unit, command, *map(str, argv)]

    def run(self, unit: str, command: str, argv=(), build: Path | str | None = None,
            root: Path | str | None = None, **kw) -> subprocess.CompletedProcess:
        """Another unit's command in a new process on this set or on `build`, for this worktree or `root`
        (spec/api.md)."""
        argv = self.command(unit, command, argv, build, root)
        kw.setdefault("env", self.env(build))
        kw.setdefault("cwd", self._worktree(root))
        return subprocess.run(argv, **kw)

    def scope(self, root: Path | str):
        """A runtime of this set scoped to the worktree at `root` (another worktree of this clone): installed units
        reused, its `_echo/local` unit, settings and handlers loaded and isolated. The caller owns it: call
        `close()` when done (spec/api.md)."""
        return self._rt.scope(root)

    def dispatch(self, argv, runtime=None) -> int:
        """A command in this process on `runtime` (default: this runtime), with the client's error mapping: stdout
        and stderr are this process's streams; returns the exit code (Refused 2, EchoError 1, KeyboardInterrupt 130,
        an unexpected error its traceback and 1). The runtime is never closed here (spec/api.md)."""
        from .boot import run
        return run(runtime or self._rt, list(argv))

    def detach(self, argv: list[str], cwd: Path | None = None, log: Path | None = None) -> str:
        """`argv` as a process that outlives this one and its session, on this set's environment; output appended
        to `log`. "" or a warning: the process could not leave the session's job and dies with it."""
        from .detach import start
        return start(list(argv), cwd or self._rt.root, log, self.env())

    def owner_confirm(self, lines: list[str]) -> bool:
        """The owner's gate (spec/api.md): shows `lines`; True when the owner goes on, False on a no; refuses
        (EchoError) when no owner acts."""
        return owner_confirm(lines)

    def release_notes(self, ref: str = "HEAD") -> list[dict]:
        """In the echo repo: the units' changes/ notes at `ref` since the last release it holds (spec/api.md)."""
        from . import release
        root = self._rt.root
        return release.notes(root, ref, release.last_release(root, ref))

    def release_check(self, rev: str = "HEAD", since: str | None = None) -> list[str]:
        """In the echo repo: may `rev` be the next release; with `since`: does its change over BASE hold together (a
        PR's check)? Its changed units; EchoError when not (spec/api.md)."""
        from . import release
        return release.check(self._rt.root, rev, since)

    def gh(self) -> list[str]:
        """The gh command line: `gh`, or the Python script ECHO_GH names standing in for it in tests."""
        return gh_command()

    def echo1_file_hash(self, path: Path | str) -> str:
        """echo 1's hash of a file it installed (the values of `installed["files"]`)."""
        from . import echo1
        return echo1.file_hash(Path(path))

    def echo1_config(self, v1: Path | str) -> dict:
        """An importer's view of echo 1's `config.json` ({} when there is none)."""
        from . import echo1
        return echo1.config(Path(v1))

    def echo1_tables(self, src: Path | str, db, drop: tuple[str, ...] = ()) -> dict[str, int]:
        """An importer's copy of an echo 1 sqlite database into its own (spec/api.md, Import)."""
        from . import echo1
        return echo1.tables(Path(src), db, tuple(drop))

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> str:
        from .runtime import git
        return git(cwd or self._rt.root, *args, check=check)
