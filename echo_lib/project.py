import json
from pathlib import Path

from .errors import EchoError, has_cyrillic

ALL = "*"  # pseudo-area: tag texts that apply whatever the task's areas are
DESC_LIMIT = 50


def parent(area: str) -> str | None:
    """The parent of a dot-path area (`a.b` -> `a`); None for a root."""
    return area.rpartition(".")[0] or None


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class Dictionary:
    """areas.txt / tags.txt: `name description` is active, `!name` is removed."""

    def __init__(self, path: Path):
        self.path = path
        self.active: list[str] = []
        self.removed: list[str] = []
        self.descriptions: dict[str, str] = {}
        if not path.exists():
            return
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        for n, line in enumerate(lines, 1):
            line = line.strip()
            if not line:
                continue
            if has_cyrillic(line):
                raise EchoError(f"{path}:{n}: cyrillic is not allowed")
            if line.startswith("!"):
                self.removed.append(line[1:].split()[0])
            else:
                name, *desc = line.split(None, 1)
                self.active.append(name)
                self.descriptions[name] = desc[0].strip() if desc else ""

    def is_active(self, name: str) -> bool:
        return name in self.active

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
        if name in self.removed:
            self.removed.remove(name)
        if name not in self.active:
            self.active.append(name)
        self.descriptions[name] = description

    def mark_removed(self, name: str) -> None:
        if name in self.active:
            self.active.remove(name)
        self.descriptions.pop(name, None)
        if name not in self.removed:
            self.removed.append(name)

    def save(self) -> None:
        active = "".join(f"{a} {self.descriptions[a]}\n" if self.descriptions.get(a) else f"{a}\n" for a in self.active)
        write_text(self.path, active + "".join(f"!{r}\n" for r in self.removed))


class Project:
    def __init__(self, root: Path):
        self.root = Path(root)

    @property
    def echo_dir(self) -> Path:
        return self.root / "_echo"

    @property
    def areas_path(self) -> Path:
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
    def history_path(self) -> Path:
        return self.echo_dir / "history.jsonl"

    @property
    def hits_path(self) -> Path:
        return self.echo_dir / "hits.jsonl"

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
        their settings there too (`slots`)."""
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

    @property
    def private(self) -> bool:
        return self.config().get("mode") == "private"

    def areas(self) -> Dictionary:
        return Dictionary(self.areas_path)

    def tags(self) -> Dictionary:
        return Dictionary(self.tags_path)
