"""`echo test [unit ...]`: build the tree, run the named units' tests and those of every unit that requires them
(all of them when core changes), each unit in its own process (spec/build.md, Tests)."""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import build, sets, trees
from .errors import EchoError


def tree_set(tree: Path, out: Path) -> tuple[Path, dict]:
    """Every unit of `tree` built into `out`; the set of them all."""
    found = trees.discover(tree)
    if "core" not in found:
        raise EchoError(f"{tree}: no core/ to test against")
    trees.build_units(found, found, out, f"tree:{tree}")
    members = [found[n] for n in sets.closure(found, list(found))]
    sets.check(members)
    return sets.write(sets.document(members), out), found


def dependents(found: dict, names: list[str]) -> list[str]:
    if "core" in names:
        return sorted(found)
    out = set(names)
    grew = True
    while grew:
        grew = False
        for n, u in found.items():
            if n not in out and set(u.requires) & out:
                out.add(n)
                grew = True
    return sorted(out)


def run(rt, argv: list[str]) -> int:
    return run_tree(rt.root, rt.common_dir, argv)


def run_tree(root: Path, common_dir: Path, argv: list[str]) -> int:
    args = list(argv)
    tree = root
    if "--tree" in args:
        i = args.index("--tree")
        tree = Path(args[i + 1]).resolve()
        del args[i:i + 2]
    out = common_dir / "echo" / "build"
    set_path, found = tree_set(tree, out)
    unknown = [n for n in args if n not in found]
    if unknown:
        raise EchoError(f"no unit {', '.join(unknown)} in {tree}")
    selected = dependents(found, args or list(found))
    core = found["core"]
    core_py = build.artifact_dir(out, core, core.hash) / "py"
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("ECHO_")},
           "ECHO_TEST_SET": str(set_path), "ECHO_TEST_BUILDS": str(out), "PYTHONPATH": str(core_py),
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}

    def one(name: str):
        """The unit alone (its `check` with only what it requires), then its tests."""
        alone = f"import sys; from echo import testkit; sys.exit(testkit.alone({name!r}))"
        r = subprocess.run([sys.executable, "-c", alone],
                           cwd=out, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            r.stderr = r.stdout + r.stderr
            return name, r
        tests = found[name].path / "tests"
        if not tests.is_dir():
            r.stderr = "OK (alone; no tests)"
            return name, r
        r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(tests), "-t", str(tests)],
                           cwd=tests, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return name, r

    failed = []
    with ThreadPoolExecutor(max(1, min(len(selected), os.cpu_count() or 4))) as pool:
        for name, r in pool.map(one, selected):
            lines = r.stderr.splitlines()
            last = next((x for x in reversed(lines) if x.startswith(("OK", "FAILED"))), "")
            ran = next((x for x in reversed(lines) if x.startswith("Ran ")), "")
            print(f"{name}: {' '.join(x for x in (ran, last) if x) or f'exit {r.returncode}'}")
            if r.returncode != 0:
                failed.append(name)
                print(r.stderr[-6000:])
    if failed:
        print(f"failed: {', '.join(failed)}")
        return 1
    print(f"test: {len(selected)} unit(s) ok")
    return 0

