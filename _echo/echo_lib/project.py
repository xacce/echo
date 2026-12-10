import json
import subprocess
from pathlib import Path

from . import gitinfo
from .errors import EchoError, has_cyrillic

ALL = "*"  # pseudo-area: tag texts that apply whatever the task's areas are
DESC_LIMIT = 50
BRANCH_ROLES = ("dev", "staging")  # `branches` in _echo/config.json


def parent(area: str) -> str | None:
    """The parent of a dot-path area (`a.b` -> `a`); None for a root."""
    return area.rpartition(".")[0] or None


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def entry_file(directory: Path, name: str, suffix: str = ".json") -> Path:
    return directory / f"{name}{suffix}"


class Dictionary:
    """Areas or tags. One file per name (`_echo/areas/NAME.json`: `{"description": ...}` is active,
    `{"removed": true}` is removed), so branches that add or change different names never touch the same file
    and merge without conflicts. Sorted by name. The old single file (`areas.txt`: `name description` per
    line, `!name` = removed) is still read under the files; `save` moves it into them."""

    def __init__(self, directory: Path, legacy: Path | None = None):
        self.dir = directory
        self.legacy = legacy
        self.descriptions: dict[str, str] = {}
        self.gone: set[str] = set()
        if legacy is not None and legacy.exists():
            self._read_legacy(legacy)
        if directory.is_dir():
            for p in sorted(directory.glob("*.json")):
                self._read_entry(p)
        self._order()

    def _read_legacy(self, path: Path) -> None:
        for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            if has_cyrillic(line):
                raise EchoError(f"{path}:{n}: cyrillic is not allowed")
            if line.startswith("!"):
                name = line[1:].split()[0]
                self.descriptions.pop(name, None)
                self.gone.add(name)
            else:
                name, *desc = line.split(None, 1)
                self.gone.discard(name)
                self.descriptions[name] = desc[0].strip() if desc else ""

    def _read_entry(self, path: Path) -> None:
        name = path.name[:-len(".json")]
        raw = path.read_text(encoding="utf-8-sig")
        if has_cyrillic(raw):
            raise EchoError(f"{path}: cyrillic is not allowed")
        try:
            rec = json.loads(raw)
        except ValueError as e:
            raise EchoError(f"{path}: {e}")
        if not isinstance(rec, dict):
            raise EchoError(f"{path}: expected an object")
        if rec.get("removed"):
            self.descriptions.pop(name, None)
            self.gone.add(name)
        else:
            self.gone.discard(name)
            self.descriptions[name] = str(rec.get("description", ""))

    def _order(self) -> None:
        self.active: list[str] = sorted(self.descriptions)
        self.removed: list[str] = sorted(self.gone)

    def is_active(self, name: str) -> bool:
        return name in self.descriptions

    def children(self, name: str) -> list[str]:
        """Active direct children of area `name`."""
        return [a for a in self.active if parent(a) == name]

    def subtree(self, name: str) -> list[str]:
        """Active descendants of area `name`, deepest first (not `name` itself)."""
        below = [a for a in self.active if a.startswith(name + ".")]
        return sorted(below, key=lambda a: -a.count("."))

    def roots(self) -> list[str]:
        """Active areas whose parent is not active: the top of the tree, and orphans left by older projects."""
        return [a for a in self.active if parent(a) is None or not self.is_active(parent(a))]

    def description(self, name: str) -> str:
        return self.descriptions.get(name, "")

    def add(self, name: str, description: str = "") -> None:
        self.gone.discard(name)
        self.descriptions[name] = description
        self._order()

    def mark_removed(self, name: str) -> None:
        self.descriptions.pop(name, None)
        self.gone.add(name)
        self._order()

    def save(self) -> None:
        """Writes the files whose content changed; the old single file is folded in and deleted."""
        for name in [*self.descriptions, *self.gone]:
            rec = {"removed": True} if name in self.gone else {"description": self.descriptions[name]}
            write_if_changed(entry_file(self.dir, name), json.dumps(rec, ensure_ascii=False) + "\n")
        if self.legacy is not None and self.legacy.exists():
            self.legacy.unlink()


def write_if_changed(path: Path, text: str) -> bool:
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    write_text(path, text)
    return True


class Project:
    def __init__(self, root: Path):
        self.root = Path(root)

    @property
    def echo_dir(self) -> Path:
        return self.root / "_echo"

    @property
    def areas_dir(self) -> Path:
        return self.echo_dir / "areas"

    @property
    def tags_dir(self) -> Path:
        return self.echo_dir / "tags"

    @property
    def areas_path(self) -> Path:
        """The old single file of areas; read under `areas/`, folded into it on the next change."""
        return self.echo_dir / "areas.txt"

    @property
    def tags_path(self) -> Path:
        return self.echo_dir / "tags.txt"

    @property
    def knowledge_dir(self) -> Path:
        return self.echo_dir / "knowledge"

    @property
    def hints_dir(self) -> Path:
        return self.echo_dir / "hints"

    @property
    def history_dir(self) -> Path:
        """The journal: one file per event, so branches never append to the same file."""
        return self.echo_dir / "history"

    @property
    def history_path(self) -> Path:
        """The old journal, one event per line; `layout` splits it into `history/`."""
        return self.echo_dir / "history.jsonl"

    @property
    def hits_dir(self) -> Path:
        """Usage log of `prompt` and `search`: one file per branch (`hits/BRANCH.jsonl`)."""
        return self.echo_dir / "hits"

    @property
    def hits_path(self) -> Path:
        """The old usage log of every branch in one file; still read, `layout` moves it into `hits/`."""
        return self.echo_dir / "hits.jsonl"

    @property
    def bindings_dir(self) -> Path:
        """Catalog skill bindings, one file per binding."""
        return self.echo_dir / "bindings"

    @property
    def skills_path(self) -> Path:
        """The old skill bindings, `NAME AREA TAG` per line; still read, folded into `bindings/` on a change."""
        return self.echo_dir / "skills.txt"

    @property
    def base_path(self) -> Path:
        return self.echo_dir / "base.json"

    @property
    def index_path(self) -> Path:
        return self.echo_dir / "index.md"

    @property
    def triggers_path(self) -> Path:
        return self.echo_dir / "triggers.txt"

    @property
    def scripts_dir(self) -> Path:
        return self.echo_dir / "scripts"

    @property
    def bundles_path(self) -> Path:
        return self.echo_dir / "bundles.json"

    @property
    def migrate_ignore_path(self) -> Path:
        return self.echo_dir / "migrate-ignore.txt"

    @property
    def config_path(self) -> Path:
        return self.echo_dir / "config.json"

    def config(self) -> dict:
        """`_echo/config.json`: `mode` (`private` = only one developer of the repo uses echo); bundles keep
        their settings there too (`slots`). `branches`: `dev` (chains start from it and are merged into it) and
        `staging` (what lands there is a release), both default to the repo's main branch."""
        if not self.config_path.exists():
            return {}
        try:
            cfg = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise EchoError(f"_echo/config.json: {e}")
        if not isinstance(cfg, dict):
            raise EchoError("_echo/config.json: expected an object")
        return cfg

    def save_config(self, cfg: dict) -> None:
        write_text(self.config_path, json.dumps(cfg, indent=1) + "\n")

    def branch(self, which: str) -> str:
        """The project's `dev` or `staging` branch: `branches.dev` / `branches.staging` in `_echo/config.json`, else
        the repo's main branch. The name is checked: it goes into git commands and `origin/NAME`."""
        if which not in BRANCH_ROLES:
            raise EchoError(f"unknown branch role {which!r}")
        branches = self.config().get("branches", {})
        if not isinstance(branches, dict):
            raise EchoError("_echo/config.json: branches must be an object")
        # Every role this core knows is checked, so a typo in staging fails where dev is read. A role a newer
        # config names but this core does not read yet is left alone: an old core must run a newer config.
        for role, name in branches.items():
            if role in BRANCH_ROLES:
                self._branch_name(role, name)
        if which not in branches:
            return gitinfo.main_branch(self.root)
        return branches[which]

    @staticmethod
    def _branch_name(role: str, name) -> str:
        if (not isinstance(name, str) or not name or name != name.strip() or name.startswith(("-", "refs/", "origin/"))
                or "@{" in name or subprocess.run(["git", "check-ref-format", "--branch", name],
                                                  capture_output=True).returncode != 0):
            raise EchoError(f"_echo/config.json: branches.{role} must be a branch name (no leading -, no "
                            f"refs/ or origin/ prefix), not {name!r}")
        return name

    @property
    def private(self) -> bool:
        return self.config().get("mode") == "private"

    def areas(self) -> Dictionary:
        return Dictionary(self.areas_dir, self.areas_path)

    def tags(self) -> Dictionary:
        return Dictionary(self.tags_dir, self.tags_path)


def _binding_file(project, line: str) -> Path:
    # `*` (any area or tag) cannot be in a Windows file name; `_any` cannot be a name (names start alnum)
    return project.bindings_dir / ("~".join("_any" if p == ALL else p for p in line.split()) + ".txt")


def skill_lines(project) -> list[str]:
    """Catalog skill bindings, `NAME AREA TAG` each: one file per binding in `bindings/` (branches binding
    different skills never touch the same file), under them the old `skills.txt`. Sorted."""
    lines = []
    if project.skills_path.exists():
        lines += [" ".join(l.split()) for l in project.skills_path.read_text(encoding="utf-8-sig").splitlines()
                  if l.strip() and not l.strip().startswith("#")]
    if project.bindings_dir.is_dir():
        lines += [" ".join(p.read_text(encoding="utf-8-sig").split()) for p in project.bindings_dir.glob("*.txt")]
    return sorted(dict.fromkeys(l for l in lines if l))


def save_skill_lines(project, lines: list[str]) -> None:
    want = {_binding_file(project, l): l + "\n" for l in dict.fromkeys(" ".join(l.split()) for l in lines)}
    if project.bindings_dir.is_dir():
        for p in project.bindings_dir.glob("*.txt"):
            if p not in want:
                p.unlink()
    for p, text in want.items():
        write_if_changed(p, text)
    if project.skills_path.exists():
        project.skills_path.unlink()
