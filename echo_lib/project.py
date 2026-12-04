from pathlib import Path

from .errors import EchoError, has_cyrillic


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class Dictionary:
    """areas.txt / tags.txt: `name` is active, `!name` is removed."""

    def __init__(self, path: Path):
        self.path = path
        self.active: list[str] = []
        self.removed: list[str] = []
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
                self.removed.append(line[1:])
            else:
                self.active.append(line)

    def is_active(self, name: str) -> bool:
        return name in self.active

    def add(self, name: str) -> None:
        if name in self.removed:
            self.removed.remove(name)
        if name not in self.active:
            self.active.append(name)

    def mark_removed(self, name: str) -> None:
        if name in self.active:
            self.active.remove(name)
        if name not in self.removed:
            self.removed.append(name)

    def save(self) -> None:
        write_text(self.path, "".join(f"{a}\n" for a in self.active) + "".join(f"!{r}\n" for r in self.removed))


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

    def areas(self) -> Dictionary:
        return Dictionary(self.areas_path)

    def tags(self) -> Dictionary:
        return Dictionary(self.tags_path)
