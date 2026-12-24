"""echo-install: the only writer of ECHO_HOME's bin/, store/, trust/ and of a project's _echo/client/ (spec/build.md).

Every command that changes something shows its plan and needs `yes` typed on a terminal; without one it refuses.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from . import build, release, runtime, schema, sets, stores, sync, trees, units
from .errors import EchoError
from .commands import STDIN_HOOKS
from .host import active_runs, common_dir, git, python_launcher, remove_tree, owner_confirm
from .sync import AGENT_FILES_ID

RELEASES = "https://github.com/xacce/echo/releases/download"
REPO = "https://github.com/xacce/echo"
CLIENT = Path(__file__).resolve().parent / "client.py"
STUB_MARK = "# echo: hook dispatcher"
OLD_STUB_MARK = "# echo: trigger stub"
USAGE = """usage: echo-install get <version>
       echo-install init [--release V | --commit SHA [--repo URL]] [--units a,b,...] [--light]
       echo-install import [--release V | --commit SHA [--repo URL]] [--units a,b,...]   (once, an echo 1 project)
       echo-install attach
       echo-install use <version | commit SHA [--repo URL]>
       echo-install remove [--data]
       echo-install self <version>"""


def read_local(root: Path) -> dict:
    """The project's own unit.json as written ({} when there is none). Read by the installer itself: what it says about
    the hooks folder holds before the set's core runs."""
    path = root / "_echo" / "local" / "unit.json"
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise EchoError(f"{path}: {e}")
    if not isinstance(doc, dict):
        raise EchoError(f"{path}: not a JSON object")
    return doc


def local_unit(root: Path) -> dict:
    """`read_local`, the fields the installer reads and changes checked. Only those: the set's own core judges the
    whole unit, and it may know fields this installer does not."""
    doc = read_local(root)
    bad = [f"{field} is an object" for field in ("requires", "configure") if not isinstance(doc.get(field, {}), dict)]
    if not bad and not isinstance(doc.get("configure", {}).get("core", {}), dict):
        bad.append("configure.core is an object")
    disable = doc.get("disable", [])
    if not isinstance(disable, list) or not all(isinstance(x, str) for x in disable):
        bad.append("disable is a list of ids")
    if bad:
        raise EchoError(f"{root / '_echo' / 'local' / 'unit.json'}: {', '.join(bad)}")
    return doc


def write_local(root: Path, doc: dict) -> None:
    stores.write_atomic(root / "_echo" / "local" / "unit.json",
                        (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def core_flag(doc: dict, name: str) -> bool:
    """core's true/false setting `name` as `doc` (a local unit) sets it; unset: true, its default."""
    configure = doc.get("configure")
    core = configure.get("core") if isinstance(configure, dict) else None
    value = core.get(name, True) if isinstance(core, dict) else True
    if not isinstance(value, bool):
        raise EchoError(f"_echo/local/unit.json: configure.core.{name} is true or false, not {json.dumps(value)}")
    return value


def git_hooks_wanted(doc: dict) -> bool:
    return core_flag(doc, "git_hooks")


def agent_files_wanted(doc: dict) -> bool:
    return core_flag(doc, "agent_files")


def settle_agent_files(doc: dict, pin_units: dict) -> list[str]:
    """With `agent_files` off, local's `disable` of agents' files follows the set: there when agents is in it, gone
    when it is not (an id the set does not have is refused). Returns what changed in `doc`. With the setting on,
    `disable` is the project's own and stays as written."""
    if agent_files_wanted(doc):
        return []
    disable = doc.get("disable", [])
    if "agents" in pin_units and AGENT_FILES_ID not in disable:
        doc["disable"] = [*disable, AGENT_FILES_ID]
        return [f"disable {AGENT_FILES_ID}"]
    if "agents" not in pin_units and AGENT_FILES_ID in disable:
        doc["disable"] = [x for x in disable if x != AGENT_FILES_ID]
        if not doc["disable"]:
            del doc["disable"]
        return [f"no disable {AGENT_FILES_ID} (agents is not in the set)"]
    return []


def beside(doc: dict, pin_units: dict | None = None) -> str:
    """For a plan: what a command puts into the project beside `_echo/`; `pin_units`: the units of the set. None:
    import asks before the set is known, so only what local says counts, never that agents is not in it."""
    off = AGENT_FILES_ID in doc.get("disable", []) or (
        "agents" not in pin_units if pin_units is not None else not agent_files_wanted(doc))
    if git_hooks_wanted(doc):
        if off and not agent_files_wanted(doc):
            return "git hook dispatcher; no agent files (configure.core.agent_files)"
        return "git hook dispatcher, agent files (sync)"
    if off:
        return ("light: no git hook dispatcher (the hooks folder is not touched), no echo line in CLAUDE.md / "
                "AGENTS.md, no agent session hook, no agent skills")
    files = "sync writes agent files if agents is in the set" if pin_units is None else "agent files (sync)"
    return f"{files}; git hooks are off (configure.core.git_hooks): the hooks folder is not touched"


class Installer:
    def __init__(self, home: Path, confirm=owner_confirm, releases: str | None = None):
        self.home = home
        self.store = home / "store"
        self.confirm = confirm
        self.releases = releases or os.environ.get("ECHO_RELEASES") or RELEASES

    def ask(self, lines: list[str]) -> None:
        if not self.confirm(lines):
            raise EchoError("nothing was done")

    # artifacts ----------------------------------------------------------------------------------------------------

    def _fetch(self, url: str) -> bytes:
        if "://" not in url:
            return Path(url).read_bytes()
        with urllib.request.urlopen(url, timeout=60) as r:
            return r.read()

    def manifest(self, version: str) -> dict:
        base = f"{self.releases}/v{version}"
        raw = self._fetch(f"{base}/manifest.json")
        sig = self._fetch(f"{base}/manifest.json.sig")
        self._verify(raw, sig)
        doc = json.loads(raw)
        errs = schema.errors(doc, schema.load_spec("manifest"))
        if errs:
            raise EchoError(f"release {version}: manifest is not valid:\n  " + "\n  ".join(errs))
        if doc["release"] != version:
            raise EchoError(f"release {version}: its manifest says {doc['release']}")
        return doc

    def _verify(self, data: bytes, sig: bytes) -> None:
        signers = self.home / "trust" / "allowed_signers"
        if not signers.is_file():
            raise EchoError(f"no trusted keys in {signers}: install echo with get-echo.py")
        release.verify(data, sig, signers)

    def trust(self, signers: str) -> None:
        """Add the release keys `signers` (allowed_signers lines) to trust/allowed_signers; a key there stays."""
        path = self.home / "trust" / "allowed_signers"
        have = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        new = [x for x in signers.splitlines() if x.strip() and not x.startswith("#") and x not in have]
        if new:
            stores.write_atomic(path, ("\n".join(have + new) + "\n").encode())

    def put(self, name: str, h: str, files_dir: Path) -> None:
        """Move a built or downloaded artifact into the store after checking its contents give its hash."""
        stub = units.Unit(Path(), {"name": name})
        dest = build.artifact_dir(self.store, stub, h)
        if dest.is_dir():
            return
        got = build.verify(files_dir)
        if got != h:
            raise EchoError(f"{name}: contents hash to {got[:12]}, expected {h[:12]}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(files_dir), str(dest))
        for p in dest.rglob("*"):
            if p.is_file():
                p.chmod(0o444)

    def get_release(self, version: str) -> dict:
        """Every artifact of a release into the store; returns its set document."""
        doc = self.manifest(version)
        base = f"{self.releases}/v{version}"
        entries = {"core": doc["core"], **doc["units"]}
        for name, a in entries.items():
            stub = units.Unit(Path(), {"name": name})
            if build.artifact_dir(self.store, stub, a["hash"]).is_dir():
                continue
            data = self._fetch(f"{base}/{a['asset']}")
            if build.sha(data) != a["sha256"]:
                raise EchoError(f"{a['asset']}: sha256 does not match the manifest")
            with tempfile.TemporaryDirectory(dir=self._tmp_root()) as tmp:
                z = Path(tmp) / "a.zip"
                z.write_bytes(data)
                out = Path(tmp) / "out"
                with zipfile.ZipFile(z) as zf:
                    for info in zf.infolist():
                        target = (out / info.filename).resolve()
                        if out.resolve() not in target.parents:
                            raise EchoError(f"{a['asset']}: {info.filename} escapes the artifact")
                    zf.extractall(out)
                self.put(name, a["hash"], out)
        set_doc = {"set": 1, "core": self._entry(doc["core"], f"release:{version}"),
                   "units": {n: self._entry(a, f"release:{version}") for n, a in doc["units"].items()}}
        sets.write(set_doc, self.store)
        return set_doc

    @staticmethod
    def _entry(a: dict, origin: str) -> dict:
        return {"from": origin, "api": a["api"], "hash": a["hash"]}

    def _tmp_root(self) -> Path:
        d = self.home / "tmp"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def get_commit(self, repo: str, commit: str) -> dict:
        """A published commit of a source repo, built into the store; returns the set of its units."""
        cache = self.home / "cache" / "git" / build.sha(repo.encode())[:16]
        if not (cache / "HEAD").is_file():
            cache.parent.mkdir(parents=True, exist_ok=True)
            git(cache.parent, "init", "-q", "--bare", str(cache))
        git(cache, "fetch", "-q", "--depth=1", repo, commit)
        full = git(cache, "rev-parse", "--verify", "FETCH_HEAD^{commit}")
        with tempfile.TemporaryDirectory(dir=self._tmp_root()) as tmp:
            tree = Path(tmp) / "tree"
            trees.archive(cache, full, tree)
            found = trees.discover(tree)
            origin = f"git:{repo}@{full}"
            out = Path(tmp) / "build"
            trees.build_units(found, found, out, origin)
            for u in found.values():
                src = build.artifact_dir(out, u, u.hash)
                staged = Path(tmp) / f"stage-{u.name}"
                shutil.copytree(src, staged)
                self.put(u.name, u.hash, staged)
            members = [found[n] for n in sets.closure(found, list(found))]
        sets.check(members)
        doc = sets.document(members)
        sets.write(doc, self.store)
        return doc

    def resolve(self, source: dict) -> dict:
        if "release" in source:
            return self.get_release(source["release"])
        return self.get_commit(source.get("repo") or REPO, source["commit"])

    # projects -----------------------------------------------------------------------------------------------------

    def pin_for(self, offered: dict, wanted: list[str]) -> dict:
        """The pin: core + the closure of `wanted` among the offered set's units."""
        entries = {"core": offered["core"], **offered["units"]}
        available = {}
        for n, e in entries.items():
            u = trees.installed(n, e, [self.store])
            available[n] = u
        missing = [n for n in wanted if n not in available]
        if missing:
            raise EchoError(f"not in that echo: {', '.join(missing)}")
        names = sets.closure(available, wanted)
        sets.check([available[n] for n in names])
        return {"client": 1, "set": 1, "core": entries["core"],
                "units": {n: entries[n] for n in names if n != "core"}}

    def init(self, root: Path, source: dict, wanted: list[str] | None, asked: bool = False,
             attach: bool = True, light: bool = False) -> None:
        """asked: the person agreed to it already (import asks once for all of it); attach: False when import attaches
        after the units took echo 1's data (its agent files among them, before sync writes echo 2's); light: no git
        hooks and no agent files, said in local's unit.json so that every later command keeps it (a unit the project
        ships may say so itself)."""
        client = root / "_echo" / "client"
        if (client / "echo.pin").exists():
            raise EchoError(f"{root} already has echo: echo-install attach or use")
        offered = self.resolve(source)
        local = root / "_echo" / "local" / "unit.json"
        shipped = local.exists()
        doc = local_unit(root)
        if wanted is None and shipped:  # the project ships its unit: it says what it requires
            wanted = list(doc.get("requires", {}))
        wanted = wanted if wanted is not None else list(offered["units"])
        pin = self.pin_for(offered, wanted)
        if not shipped:
            req = {n: f">={pin['units'][n]['api']}" for n in wanted}
            doc = {"name": "local", "description": "This project's own unit.", "api": 1, "requires": req}
        changed = [*(self._lighten(doc, pin) if light else []), *settle_agent_files(doc, pin["units"])]
        plan = [f"init echo in {root}:", f"  {client / 'echo.py'}, {client / 'echo.pin'}",
                f"  {root / '_echo/local/unit.json'} requiring {', '.join(wanted) or 'nothing'}",
                *(f"  {root / '_echo/local/unit.json'}: {c}" for c in changed),
                f"  {beside(doc, pin['units'])}"]
        if not asked:
            self.ask(plan)
        self._write_client(root, pin)
        if not shipped or changed:
            write_local(root, doc)
        if attach:
            self._attach(root, pin)

    def _lighten(self, doc: dict, pin: dict) -> list[str]:
        """Put the light choice into local's `doc`; returns what changed there."""
        core = trees.installed("core", pin["core"], [self.store])
        known = core.data.get("settings", {}).get("schema", {}).get("properties", {})
        changed = []
        for name in ("git_hooks", "agent_files"):
            if name not in known:
                raise EchoError(f"that echo has no light mode (its core has no setting {name}): take a newer one, or "
                                "init without --light")
            if core_flag(doc, name):
                doc.setdefault("configure", {}).setdefault("core", {})[name] = False
                changed.append(f"configure.core.{name} = false")
        return changed

    def import_v1(self, root: Path, source: dict, wanted: list[str] | None) -> None:
        """Once: an echo 1 project to echo 2. Its `_echo/` moves out of the worktree (to the clone's
        `echo/v1/<time>/`), `init` puts the client and local there, and every unit takes its own data and settings
        out of the old `_echo/` (core:import). A `_echo/local/` already there (the project's own unit, committed with
        it) stays: it says what the project requires and gets the imported settings. Echo 1's state of the clone
        (`<git-common-dir>/echo-*`) follows to `echo/v1/<time>/git/` once the units took theirs. Any failure puts the
        old `_echo/` back."""
        old = root / "_echo"
        if not (old / "echo.py").is_file() or (old / "client").exists():
            raise EchoError(f"{old}: not an echo 1 _echo/ (no echo.py, or echo 2's client is there already)")
        moved = common_dir(root) / "echo" / "v1" / time.strftime("%Y%m%d-%H%M%S") / "_echo"
        doc = local_unit(root)
        self.ask([f"import echo 1 of {root} into echo 2:", f"  {old} moves to {moved} (kept, out of the worktree)",
                  f"  {old / 'client'}, {old / 'local/unit.json'}, {beside(doc)}",
                  "  every unit takes its data and settings from the old _echo/; you commit the result"])
        moved.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), str(moved))
        kept = (moved / "local").is_dir()  # the project's own unit, not echo 1's
        own = moved / "local" / "unit.json"
        was = own.read_bytes() if own.is_file() else None
        if kept:
            old.mkdir()
            shutil.move(str(moved / "local"), str(old / "local"))
        try:
            self.init(root, source, wanted, asked=True, attach=False)
            pin = trees.read_pin(root)
            sets.write({"set": 1, "core": pin["core"], "units": pin["units"]}, self.store)
            self._env(pin)
            r = self._client(root, "import", str(moved))
            sys.stdout.write(r.stdout)
            if r.returncode != 0:
                raise EchoError(f"import failed, echo 1 is back in place:\n{r.stdout}{r.stderr}")
        except BaseException:
            if kept:
                shutil.move(str(old / "local"), str(moved / "local"))
                if was is not None:
                    stores.write_atomic(own, was)
            remove_tree(old)
            shutil.move(str(moved), str(old))
            remove_tree(moved.parent)
            raise
        for p in sorted(common_dir(root).glob("echo-*")):  # echo 1's own state of the clone goes with its _echo/
            try:
                (moved.parent / "git").mkdir(exist_ok=True)
                shutil.move(str(p), str(moved.parent / "git" / p.name))
            except OSError as e:
                print(f"echo 1's {p} stays (move it to {moved.parent / 'git'} by hand): {e}", file=sys.stderr)
        try:  # the data is in echo 2 now; what attach lacks, `echo-install attach` finishes (it is repeatable)
            self._attach(root, pin)
        except EchoError as e:
            raise EchoError(f"imported (echo 1's _echo/ is kept at {moved}), but attach failed: {e}\n"
                            "fix it, then: echo-install attach")
        print(f"imported; echo 1's _echo/ is kept at {moved}; review and commit the worktree")

    def _write_client(self, root: Path, pin: dict) -> list[Path]:
        """The client and its pin, and every `git` store of the set that is not there yet, stamped: the worktree's
        data is whole in the commit that moves the pin, never born untracked by a later read. Returns those stores."""
        client = root / "_echo" / "client"
        client.mkdir(parents=True, exist_ok=True)
        core = trees.installed("core", pin["core"], [self.store])
        stores.write_atomic(client / "echo.py", (core.path / "py" / "echo" / "client.py").read_bytes())
        stores.write_atomic(client / "echo.pin", (json.dumps(pin, indent=1, sort_keys=True) + "\n").encode())
        born = []
        for n, e in pin["units"].items():
            for name, spec in trees.installed(n, e, [self.store]).stores.items():
                if spec["scope"] != "git":
                    continue
                path = stores.location("git", n, name, root, common_dir(root), self.home)
                if stores.stamp(path) is None:
                    stores.set_stamp(path, spec["format"])
                    born.append(path)
        return born

    def attach(self, root: Path) -> None:
        pin = trees.read_pin(root)
        if pin is None:
            raise EchoError(f"{root}: no _echo/client/echo.pin: echo-install init")
        missing = self._missing(pin)
        self.ask([f"attach {root} to echo:", *(f"  install {m}" for m in missing),
                  f"  {beside(local_unit(root), pin['units'])}"])
        for source in {self._source(pin[k] if k == "core" else pin["units"][k]) for k in missing}:
            self.resolve(json.loads(source))
        self._attach(root, pin)

    def _missing(self, pin: dict) -> list[str]:
        out = []
        for n, e in {"core": pin["core"], **pin["units"]}.items():
            try:
                trees.installed(n, e, [self.store])
            except EchoError:
                out.append(n)
        return out

    @staticmethod
    def _source(entry: dict) -> str:
        f = entry["from"]
        if f.startswith("release:"):
            return json.dumps({"release": f[8:]})
        repo, _, commit = f[4:].rpartition("@")
        return json.dumps({"repo": repo, "commit": commit.split("#")[0]})

    def _attach(self, root: Path, pin: dict) -> None:
        sets.write({"set": 1, "core": pin["core"], "units": pin["units"]}, self.store)
        self._env(pin)
        if git_hooks_wanted(local_unit(root)):
            self._hooks(root, pin)
        r = self._client(root, "sync")
        if r.returncode != 0:
            raise EchoError(f"sync failed:\n{r.stderr}")
        for line in r.stdout.splitlines():
            if line.startswith(sync.LEFT):
                print(line)

    def _env(self, pin: dict) -> None:
        deps = runtime.deps_of([trees.installed(n, e, [self.store]) for n, e in
                                {"core": pin["core"], **pin["units"]}.items()])
        if not deps:
            return
        env = self.store / "env" / runtime.deps_key(deps)
        if env.is_dir():
            return
        tmp = Path(tempfile.mkdtemp(dir=self._tmp_root()))
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", str(tmp), *deps],
                           capture_output=True, text=True)
        if r.returncode != 0:
            remove_tree(tmp)
            raise EchoError(f"pip install {' '.join(deps)}:\n{r.stderr}")
        env.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, env)

    def _client(self, root: Path, *argv: str, **kw) -> subprocess.CompletedProcess:
        env = {**os.environ, "ECHO_HOME": str(self.home)}
        env.pop("ECHO_BUILD", None)
        return subprocess.run([sys.executable, str(root / "_echo" / "client" / "echo.py"), *argv], cwd=root,
                              capture_output=True, text=True, encoding="utf-8", env=env, **kw)

    def _hooks(self, root: Path, pin: dict) -> None:
        """The dispatcher for every git hook the core has a point for; a foreign hook becomes `<hook>.local`."""
        core = trees.installed("core", pin["core"], [self.store])
        hooks = Path(git(root, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
        hooks.mkdir(parents=True, exist_ok=True)
        for hook in [k[4:] for k in core.points if k.startswith("git-")]:
            p = hooks / hook
            if p.is_file():
                text = p.read_text(encoding="utf-8", errors="replace")
                if STUB_MARK in text or OLD_STUB_MARK in text:
                    pass
                elif (hooks / f"{hook}.local").exists():
                    raise EchoError(f"{p} is not echo's and {hook}.local is taken: merge them by hand")
                else:
                    p.rename(hooks / f"{hook}.local")
            stdin = 'input=$(cat)\n' if hook in STDIN_HOOKS else ""
            feed = 'printf "%s\\n" "$input" | ' if hook in STDIN_HOOKS else ""
            stub = (f"#!/bin/sh\n{STUB_MARK}\n{stdin}"
                    f'if [ -x "$0.local" ]; then {feed}"$0.local" "$@" || exit $?; fi\n'
                    'root=$(git rev-parse --show-toplevel) || exit 0\n'
                    '[ -f "$root/_echo/client/echo.py" ] || exit 0\n'
                    f'{feed}exec {python_launcher()} "$root/_echo/client/echo.py" git-hook {hook} "$@"\n')
            p.write_bytes(stub.encode())
            p.chmod(0o755)

    def use(self, root: Path, source: dict) -> None:
        """Move the project to another echo: install it, migrate data, write the pin (spec/data.md)."""
        old = trees.read_pin(root)
        if old is None:
            raise EchoError(f"{root}: no echo here: echo-install init")
        offered = self.resolve(source)
        local = root / "_echo" / "local"
        if not (local / "unit.json").is_file():
            raise EchoError(f"{local / 'unit.json'} is missing: it lists the bundles the project uses")
        new = self.pin_for(offered, sorted(units.read(local).requires))
        doc = local_unit(root)
        was_local = (local / "unit.json").read_bytes()
        changed = settle_agent_files(doc, new["units"])
        common = common_dir(root)
        plan = self._migrations(root, common, old, new)
        was = {"core": old["core"], **old["units"]}
        others = [r for r in active_runs(common) if r["hash"] != sets.set_hash(new)]
        if others and plan:
            raise EchoError("other runs of echo in this clone read data this move migrates: "
                            + ", ".join(f"{r['worktree']} (pid {r['pid']})" for r in others))
        self.ask([f"move {root} to {source}:",
                  *(f"  {n}: {(was.get(n) or {}).get('hash', 'none')[:12]} -> {e['hash'][:12]}"
                    for n, e in {"core": new["core"], **new["units"]}.items()
                    if (was.get(n) or {}).get("hash") != e["hash"]),
                  *(f"  {n}: dropped" for n in was if n not in new["units"] and n != "core"),
                  *(f"  {local / 'unit.json'}: {c}" for c in changed),
                  *([] if git_hooks_wanted(doc) and agent_files_wanted(doc) else [f"  {beside(doc, new['units'])}"]),
                  *(f"  migrate {s.id}: format {a} -> {b}" for s, a, b in plan)])
        work = common / "echo" / "use" / time.strftime("%Y%m%d%H%M%S")
        journal = work / "journal.json"
        stores.write_atomic(journal, json.dumps({"state": "migrating", "root": str(root), "old": old,
                                                 "new": new}).encode())
        born: list[Path] = []
        try:
            for s, a, b in plan:
                before = work / "before" / s.unit / s.name
                shutil.copytree(s.path, before)
                tmp = work / "new" / s.unit / s.name
                shutil.copytree(s.path, tmp)
                art = trees.installed(s.unit, new["units"][s.unit], [self.store])
                for n in range(a, b):
                    self._migrate(art.path / "migrate" / s.name / f"{n}.py", tmp)
                stores.set_stamp(tmp, b)
            stores.write_atomic(journal, json.dumps({"state": "swapping", "root": str(root), "old": old,
                                                     "new": new}).encode())
            for s, a, b in plan:
                shutil.rmtree(s.path)
                shutil.move(str(work / "new" / s.unit / s.name), str(s.path))
            born = self._write_client(root, new)
            if changed:
                write_local(root, doc)
            self._attach(root, new)
            r = self._client(root, "check")
            if r.returncode != 0:
                raise EchoError(f"check on the new echo failed:\n{r.stderr or r.stdout}")
        except BaseException:
            for p in born:
                remove_tree(p)
            for s, a, b in plan:
                before = work / "before" / s.unit / s.name
                if before.is_dir():
                    remove_tree(s.path)
                    shutil.copytree(before, s.path)
            self._write_client(root, old)
            if changed:
                stores.write_atomic(local / "unit.json", was_local)
            try:
                self._attach(root, old)
            finally:
                stores.write_atomic(journal, json.dumps({"state": "undone"}).encode())
            raise
        stores.write_atomic(journal, json.dumps({"state": "done", "old": old, "new": new}).encode())
        print(f"echo-install: {root} is on {source}")

    def _migrations(self, root: Path, common: Path, old: dict, new: dict):
        from .stores import Store, location, stamp
        out = []
        for n, e in new["units"].items():
            u = trees.installed(n, e, [self.store])
            for name, spec in u.stores.items():
                path = location(spec["scope"], n, name, root, common, self.home)
                have = stamp(path)
                if spec["scope"] == "machine" or have is None or have >= spec["format"]:
                    continue
                if spec.get("kind", "data") != "data":
                    continue
                missing = [k for k in range(have, spec["format"]) if not (u.path / "migrate" / name / f"{k}.py").is_file()]
                if missing:
                    raise EchoError(f"{n}:{name}: no migration from format {missing[0]}")
                out.append((Store(n, name, spec, path), have, spec["format"]))
        return out

    @staticmethod
    def _migrate(script: Path, store: Path) -> None:
        import importlib.util
        spec = importlib.util.spec_from_file_location(f"echo_migration_{abs(hash(script))}", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.up(store)

    def remove(self, root: Path, data: bool) -> None:
        targets = [root / "_echo" / "client"] + ([root / "_echo" / "data"] if data else [])
        try:
            hooked = git_hooks_wanted(read_local(root))
        except EchoError:  # a broken local unit does not keep echo in the project: only echo's own stubs go
            hooked = True
        self.ask([f"remove echo from {root}:", *(f"  delete {t}" for t in targets),
                  "  git hook dispatcher" if hooked else
                  "  git hooks are off (configure.core.git_hooks): the hooks folder is not touched"])
        hooks = Path(git(root, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
        for p in sorted(hooks.iterdir()) if hooked and hooks.is_dir() else []:
            if p.is_file() and not p.name.endswith(".local") and STUB_MARK in p.read_text(encoding="utf-8",
                                                                                         errors="replace"):
                p.unlink()
                if p.with_name(p.name + ".local").exists():
                    p.with_name(p.name + ".local").rename(p)
        for t in targets:
            remove_tree(t)

    def self_update(self, version: str) -> None:
        doc = self.get_release(version)
        self.ask([f"point echo-install at core of {version} ({doc['core']['hash'][:12]})"])
        write_shim(self.home, doc["core"]["hash"])


def bootstrap(home: Path, version: str, signers: str, releases: str, confirm=owner_confirm) -> int:
    """get-echo.py: a machine without echo gets the release key, the release and bin/echo-install (spec/build.md)."""
    inst = Installer(home, confirm, releases)
    try:
        inst.ask([f"install echo {version} into {home}:", "  trust/allowed_signers: the key echo releases are signed with",
                  "  store/: every artifact of the release", "  bin/echo-install"])
        inst.trust(signers)
        doc = inst.get_release(version)
        write_shim(home, doc["core"]["hash"])
    except EchoError as e:
        print(f"get-echo: {e}", file=sys.stderr)
        return 1
    print(f"echo {version} is in {home}. In a git project: {home / 'bin' / 'echo-install'} init --release {version}")
    return 0


def write_shim(home: Path, core_hash: str) -> None:
    bin_ = home / "bin"
    bin_.mkdir(parents=True, exist_ok=True)
    py = (f'"""echo-install: the installer of core {core_hash[:12]}."""\nimport sys\nfrom pathlib import Path\n'
          f'HOME = Path(__file__).resolve().parent.parent\nCORE = "{core_hash}"\nsys.dont_write_bytecode = True\n'
          'sys.path.insert(0, str(HOME / "store" / "core" / CORE / "py"))\n'
          'from echo import install\nsys.exit(install.main(HOME, sys.argv[1:]))\n')
    stores.write_atomic(bin_ / "echo-install.py", py.encode())
    exe = python_launcher()
    stores.write_atomic(bin_ / "echo-install.cmd", f'@{exe} -P "%~dp0echo-install.py" %*\r\n'.encode())
    sh = bin_ / "echo-install"
    stores.write_atomic(sh, f'#!/bin/sh\nexec {exe} -P "$(dirname "$0")/echo-install.py" "$@"\n'.encode())
    sh.chmod(0o755)


def _take(args: list[str], flag: str) -> str | None:
    if flag in args:
        i = args.index(flag)
        if i + 1 >= len(args):
            raise EchoError(f"{flag} needs a value")
        v = args[i + 1]
        del args[i:i + 2]
        return v
    return None


def main(home: Path, argv: list[str], confirm=owner_confirm) -> int:
    args = list(argv)
    try:
        if not args or args[0] in ("-h", "--help"):
            print(USAGE)
            return 0
        cmd = args.pop(0)
        inst = Installer(home, confirm)
        root = None
        if cmd in ("init", "import", "attach", "use", "remove"):
            root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
        if cmd == "get" and len(args) == 1:
            inst.get_release(args[0])
        elif cmd == "init":
            repo, release, commit = _take(args, "--repo"), _take(args, "--release"), _take(args, "--commit")
            wanted = _take(args, "--units")
            light = "--light" in args
            if light:
                args.remove("--light")
            source = {"release": release} if release else {"commit": commit, "repo": repo} if commit else None
            if source is None or args:
                raise EchoError("init needs --release V or --commit SHA")
            inst.init(root, source, wanted.split(",") if wanted is not None else None, light=light)
        elif cmd == "import":
            repo, release, commit = _take(args, "--repo"), _take(args, "--release"), _take(args, "--commit")
            wanted = _take(args, "--units")
            source = {"release": release} if release else {"commit": commit, "repo": repo} if commit else None
            if source is None or args:
                raise EchoError("import needs --release V or --commit SHA")
            inst.import_v1(root, source, wanted.split(",") if wanted is not None else None)
        elif cmd == "attach" and not args:
            inst.attach(root)
        elif cmd == "use" and args:
            repo = _take(args, "--repo")
            if args[0] == "commit" and len(args) == 2:
                inst.use(root, {"commit": args[1], "repo": repo})
            elif len(args) == 1:
                inst.use(root, {"release": args[0]})
            else:
                raise EchoError(USAGE)
        elif cmd == "remove":
            inst.remove(root, "--data" in args)
        elif cmd == "self" and len(args) == 1:
            inst.self_update(args[0])
        else:
            raise EchoError(USAGE)
        return 0
    except EchoError as e:
        print(f"echo-install: {e}", file=sys.stderr)
        return 1
