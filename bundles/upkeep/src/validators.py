"""Discover names without running checks. Mirror the two passport formats for preselection."""
import ast
import fnmatch
import hashlib
import json
import re
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from echo.api import Api, EchoError

SOURCE = tuple("." + ext for ext in (
    "cs fs java kt kts scala go rs c h cc cpp hpp cxx m mm swift py rb php js jsx ts tsx mjs cjs "
    "lua dart ex exs erl hs clj zig nim sh").split())
EXCLUDE = ("*/test/*", "*/tests/*", "*/Tests/*", "*/__tests__/*", "*/spec/*", "*_test.*", "*.test.*",
           "*.spec.*", "*/node_modules/*", "*/bin/*", "*/obj/*", "*/target/*", "*/dist/*", "*/build/*",
           "*/vendor/*")


def globs(pattern):
    match = re.search(r"(?<![^/])\*\*/", pattern)
    if not match:
        yield pattern
        return
    for tail in globs(pattern[match.end():]):
        yield pattern[:match.end()] + tail
        yield pattern[:match.start()] + tail


def matches(path, pattern, script):
    original = pattern
    while pattern.startswith("./"):
        pattern = pattern[2:].lstrip("/")
    folder = pattern.rstrip("/")
    if pattern == "." or (original and not pattern) or path == folder or path.startswith(folder + "/"):
        return True
    return any(fnmatch.fnmatchcase(path, p) for p in (globs(pattern) if script else [pattern]))


def modules(base, name):
    """Include package initializers executed on the way to an imported module."""
    for part in name.split("."):
        base = base / part
        if base.with_suffix(".py").is_file():
            yield base.with_suffix(".py")
            return
        yield base / "__init__.py"


def local_version(root, contribution, digest):
    """Fingerprint this contribution, its local Python imports and file resources."""
    digest.update(json.dumps(contribution, sort_keys=True).encode())
    source = root / "src"
    module = contribution["run"].partition(":")[0]
    pending = list(modules(source, module))
    visited = set()
    resources = set()
    while pending:
        path = pending.pop()
        if path in visited or not path.is_file():
            continue
        visited.add(path)
        data = path.read_bytes()
        for node in ast.walk(ast.parse(data)):
            if isinstance(node, ast.ImportFrom) and node.level:
                base = path.parents[node.level - 1]
                if not base.is_relative_to(source):
                    continue
                if node.module:
                    pending.extend(modules(base, node.module))
                    base = base.joinpath(*node.module.split("."))
                for alias in node.names:
                    if alias.name != "*":
                        pending.extend(modules(base, alias.name))
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                resources.add(node.value)
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path not in visited and rel not in resources and path.name not in resources:
            continue
        if path.is_file() and rel != "unit.json" and not path.is_symlink():
            digest.update(rel.encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())


class Validator:
    def __init__(self, api, name, handler, local):
        self.name = name
        configured = local.get("configure", {})
        override = local.get("override", {}).get(handler, {})
        owner = "local" if "run" in override else handler.partition(":")[0]
        self.script = owner == "script-gates"
        self.prompt = owner == "llm-gates"
        self.profile = {}
        self.settings = configured.get(owner, {}).get("validators", {}).get(name, {}) if self.script or self.prompt else {}
        digest = hashlib.sha256(json.dumps([handler, self.settings], sort_keys=True).encode())
        if self.script or self.prompt:
            if self.settings.get("paths") == []:
                raise EchoError(f"{name}: paths must not be empty")
            point = api.point(owner + ":validators")
            given = dict(point.files())
            providers = []
            for unit in api.units():
                folder = unit.path / point.spec["dir"]
                if not folder.is_dir():
                    continue
                ids = [f"{unit.name}:{folder.name}/{p.name}" for p in folder.iterdir()
                       if p.stem == name and p.suffix in (".json", ".py" if self.script else ".md") and p.is_file()]
                # Disabling either physical half disables this provider's entire pair.
                if ids and all(fid in given for fid in ids):
                    providers.append(ids)
            if len(providers) != 1 or len(providers[0]) != 2:
                raise EchoError(f"{name}: expected one passport and its script or prompt")
            for fid in sorted(providers[0]):
                data = given[fid].read_bytes().replace(b"\r\n", b"\n")
                digest.update(hashlib.sha256(data).digest())
                if fid.endswith(".json"):
                    try:
                        self.profile = json.loads(data.decode("utf-8-sig"))
                    except ValueError as exc:
                        raise EchoError(f"{name}: invalid passport: {exc}") from None
                    if isinstance(self.profile, dict) and self.profile.get("extensions") == []:
                        raise EchoError(f"{name}: extensions must not be empty")
                    if not isinstance(self.profile, dict) or any(
                            not isinstance(values, list) or not all(isinstance(s, str) for s in values)
                            for values in (self.profile.get("extensions", []), self.profile.get("exclude", []))):
                        raise EchoError(f"{name}: invalid passport")
        else:
            unit = next(u for u in api.units() if u.name == owner)
            digest.update(json.dumps(configured.get(owner, {}), sort_keys=True).encode())
            if owner == "local":
                contribution = override if "run" in override else next(
                    c for c in local["contrib"]["gates:kinds"] if "local:" + c["id"] == handler)
                local_version(unit.path, contribution, digest)
            else:
                digest.update(unit.version.encode())
        self.version = digest.hexdigest()

    def covers(self, path):
        extensions = self.profile.get("extensions", SOURCE if self.prompt else None)
        if extensions is not None and not path.lower().endswith(tuple(e.lower() for e in extensions)):
            return False
        if self.prompt and "exclude" not in self.profile and any(fnmatch.fnmatch("/" + path, p) for p in EXCLUDE):
            return False
        excluded = self.profile.get("exclude", []) + self.settings.get("exclude", [])
        return (any(matches(path, p, self.script) for p in self.settings.get("paths", ["*"]))
                and not any(matches(path, p, self.script) for p in excluded))


@contextmanager
def local_at(api, commit):
    """Only materialize the local unit when it differs from the caller's checkout."""
    if not api.git("status", "--porcelain", "--", "_echo/local") and not api.git(
            "diff", "--name-only", commit, "--", "_echo/local"):
        yield api
        return
    with TemporaryDirectory() as tmp:
        root = str(Path(tmp) / "dev")
        api.git("worktree", "add", "--detach", "--no-checkout", root, commit)
        try:
            if api.git("ls-tree", commit, "--", "_echo/local"):
                api.git("checkout", commit, "--", "_echo/local", cwd=Path(root))
            with closing(api.scope(root)) as scope:
                yield Api(scope, "upkeep")
        finally:
            api.git("worktree", "remove", "--force", root)


def discover(api, commit, names, paths):
    with local_at(api, commit) as dev, TemporaryDirectory() as tmp:
        sources = {}
        for cid, handler in dev.point("gates:kinds").handlers():
            answer = handler({"entries": [], "only": None, "files": list(paths),
                              "out": str(Path(tmp) / cid.replace(":", "."))})
            for name in answer["validators"]:
                sources.setdefault(name, []).append(cid)
        local = dev.project.root / "_echo/local/unit.json"
        config = json.loads(local.read_text(encoding="utf-8-sig")) if local.exists() else {}
        result = []
        for name in dict.fromkeys(names):
            if name not in sources:
                raise EchoError(f"unknown validator: {name}")
            if len(sources[name]) != 1:
                raise EchoError(f"ambiguous validator: {name}")
            result.append(Validator(dev, name, sources[name][0], config))
        return result
