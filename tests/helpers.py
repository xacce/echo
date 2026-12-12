import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


def tags(*names):
    """Test categories for echo's tests bundle (never a speed: it is measured); read from the source."""
    return lambda obj: obj


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def older_core(root: Path) -> Path:
    """An echo core older than the bundle files: `gitinfo.worktree` is gone, as in a core before it. The bundle
    under test must say how to update the core, never traceback (compress, catalog, analysis, the checks)."""
    path = root / "_echo" / "echo_lib" / "gitinfo.py"
    path.write_text(path.read_text(encoding="utf-8").replace("def worktree(", "def was_worktree("), encoding="utf-8")
    return path


def make_git_dir(case: unittest.TestCase, commit=True) -> Path:
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    git(root, "config", "core.autocrlf", "false")
    if commit:
        (root / "README").write_text("x\n", encoding="utf-8")
        git(root, "add", "README")
        git(root, "commit", "-q", "-m", "init")
    return root


def template_of(cls: type, build) -> Path:
    """A directory made once for the class: `build(case)` makes it as `make_git_dir` or `make_repo` would."""
    holder = type("Holder", (unittest.TestCase,), {"runTest": lambda self: None})()
    root = build(holder)
    cls.addClassCleanup(holder.doCleanups)
    return root


def copy_of(case: unittest.TestCase, template: Path) -> Path:
    """The class's template, copied for one test (cheaper than building it again)."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name) / "repo"
    shutil.copytree(template, root)
    return root


def make_repo(case: unittest.TestCase, areas=(), tags=(), commit=True) -> Path:
    root = make_git_dir(case, commit)
    echo = root / "_echo"
    (echo / "knowledge").mkdir(parents=True)
    (echo / "hints").mkdir()
    for kind, names in (("areas", areas), ("tags", tags)):
        (echo / kind).mkdir()
        for n in names:
            (echo / kind / f"{n}.json").write_text('{"description": ""}\n', encoding="utf-8")
    return root


def write_md(root: Path, name: str, text: str) -> Path:
    p = root / "_echo" / "knowledge" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


SOURCE = Path(__file__).resolve().parent.parent


def install_catalog(root: Path) -> None:
    """echo with the catalog bundle, as a project gets it."""
    from echo_lib.install import install
    install(SOURCE, root, ["catalog"])
