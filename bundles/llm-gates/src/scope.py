"""Select project entries, group by module and pack by the number of requested lines."""
import fnmatch
import os
from pathlib import Path

MANIFESTS = ("*.asmdef", "*.csproj", "*.fsproj", "package.json", "Cargo.toml", "go.mod", "pyproject.toml",
             "setup.py", "pom.xml", "build.gradle", "build.gradle.kts", "CMakeLists.txt", "*.gemspec", "mix.exs",
             "composer.json", "Package.swift", "*.cabal")
SOURCE_EXT = {".cs", ".fs", ".java", ".kt", ".kts", ".scala", ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp",
              ".cxx", ".m", ".mm", ".swift", ".py", ".rb", ".php", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
              ".lua", ".dart", ".ex", ".exs", ".erl", ".hs", ".clj", ".zig", ".nim", ".sh"}
DEFAULT_EXCLUDE = ("*/test/*", "*/tests/*", "*/Tests/*", "*/__tests__/*", "*/spec/*", "*_test.*", "*.test.*",
                   "*.spec.*", "*/node_modules/*", "*/bin/*", "*/obj/*", "*/target/*", "*/dist/*", "*/build/*",
                   "*/vendor/*")


def _match(path: str, pattern: str) -> bool:
    """As in script-gates, a glob starts at the root and case counts on every system."""
    p = pattern
    while p.startswith("./"):
        p = p[2:].lstrip("/")
    if p == "." or (pattern and not p):
        return True
    folder = p.rstrip("/")
    return path == folder or path.startswith(folder + "/") or fnmatch.fnmatchcase(path, p)


def _matches(path: str, patterns) -> bool:
    return any(_match(path, pattern) for pattern in patterns)


def _module_of(root: Path, rel: str) -> str:
    d = Path(rel).parent
    while True:
        full = root / d
        if any(fnmatch.fnmatch(n, m) for n in os.listdir(full) for m in MANIFESTS):
            return d.as_posix()
        if d == Path(".") or d == d.parent:
            return Path(rel).parent.as_posix()
        d = d.parent


def _excluded(path, profile):
    if "exclude" in profile:
        return _matches(path, profile["exclude"])
    # Copied analysis profiles retain the platform's case rules for built-in patterns.
    return any(fnmatch.fnmatch("/" + path, pattern) for pattern in DEFAULT_EXCLUDE)


def select(entries, profile, settings):
    extensions = tuple(ext.lower() for ext in profile.get("extensions", SOURCE_EXT))
    for entry in entries:
        path = entry["path"]
        if not path.lower().endswith(extensions):
            continue
        if not _matches(path, settings.get("paths", ["*"])):
            continue
        if _excluded(path, profile) or _matches(path, settings.get("exclude", ())):
            continue
        yield entry


def _chunks(root, entries, limit):
    lines, size = {}, 0
    for entry in entries:
        path, ranges = entry["path"], entry["ranges"]
        if ranges is None:
            with (root / path).open("rb") as f:
                ranges = [(1, sum(1 for _ in f))]
        for first, last in ranges:
            while first <= last:
                end = min(last, first + limit - size - 1)
                lines.setdefault(path, []).append([first, end])
                size += end - first + 1
                if size == limit:
                    yield size, lines
                    lines, size = {}, 0
                first = end + 1
    if lines:
        yield size, lines


def split(root, entries, limit):
    modules = {}
    for entry in entries:
        modules.setdefault(_module_of(root, entry["path"]), []).append(entry)
    chunks = [chunk for group in modules.values() for chunk in _chunks(root, group, limit)]
    packed = []
    for size, lines in sorted(chunks, key=lambda pair: -pair[0]):
        if size == limit:
            yield lines
            continue
        for i, (used, group) in enumerate(packed):
            if used + size <= limit:
                group.update(lines)
                packed[i] = (used + size, group)
                break
        else:
            packed.append((size, lines))
    for _, lines in packed:
        yield lines
