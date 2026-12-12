"""Unit sources: unit.json read and checked against the spec, names, packages."""
import json
from dataclasses import dataclass, field
from pathlib import Path

from . import schema
from .errors import EchoError

RESERVED_DIRS = ("src", "migrate", "changes", "tests")
RESERVED_NAMES = ("core", "local", "echo", "context", "explain", "new", "where", "test", "check", "sync", "release",
                  "git-hook", "import")
LOCAL_ONLY = ("configure", "disable", "override")
IGNORED = ("__pycache__", ".pytest_cache")


def package(name: str) -> str:
    """The unit's Python package: core is `echo`, every other unit `echo_ext.<name, - as _>`."""
    return "echo" if name == "core" else "echo_ext." + name.replace("-", "_")


@dataclass
class Unit:
    """A unit as declared: its unit.json and where it lies (a source directory or an artifact)."""
    path: Path
    data: dict
    hash: str = ""
    origin: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.data["name"]

    @property
    def package(self) -> str:
        return package(self.name)

    @property
    def contract(self) -> int:
        return self.data["api"]

    @property
    def requires(self) -> dict[str, int]:
        return {n: int(v[2:]) for n, v in self.data.get("requires", {}).items()}

    @property
    def points(self) -> dict[str, dict]:
        return self.data.get("points", {})

    @property
    def contrib(self) -> dict[str, list]:
        return self.data.get("contrib", {})

    @property
    def commands(self) -> dict[str, str]:
        return self.data.get("commands", {})

    @property
    def stores(self) -> dict[str, dict]:
        return self.data.get("data", {})

    @property
    def exported_modules(self) -> list[str]:
        return self.data.get("exports", {}).get("modules", [])

    @property
    def exported_files(self) -> list[str]:
        return self.data.get("exports", {}).get("files", [])


def check(data, where: str) -> None:
    errs = schema.errors(data, schema.load_spec("unit"))
    if errs:
        raise EchoError(f"{where}: unit.json is not valid:\n  " + "\n  ".join(errs))
    name = data["name"]
    if name != "core" and name in RESERVED_NAMES and name != "local":
        raise EchoError(f"{where}: unit name {name!r} is reserved")
    if name != "local":
        used = [k for k in LOCAL_ONLY if k in data]
        if used:
            raise EchoError(f"{where}: only local may use {', '.join(used)}")
    for point, spec in data.get("points", {}).items():
        if "dir" in spec and spec["mode"] != "data":
            raise EchoError(f"{where}: point {point}: only a data point has dir")
        if spec.get("dir") in RESERVED_DIRS:
            raise EchoError(f"{where}: point {point}: dir {spec['dir']!r} is reserved")
        if "collect" in spec and spec["mode"] != "veto":
            raise EchoError(f"{where}: point {point}: only a veto point collects")
        if "optional" in spec and spec["mode"] != "provide":
            raise EchoError(f"{where}: point {point}: only a provide point is optional or not")
    for target, items in data.get("contrib", {}).items():
        for c in items:
            if ("run" in c) == ("value" in c):
                raise EchoError(f"{where}: contribution {target} {c['id']}: give run or value, one of them")


def read(path: Path) -> Unit:
    """The unit in directory `path` (source or artifact), its unit.json checked."""
    f = path / "unit.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise EchoError(f"{path}: no unit.json")
    except ValueError as e:
        raise EchoError(f"{f}: {e}")
    check(data, str(f))
    return Unit(path, data)
