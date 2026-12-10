import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from catalog_lib import index
from echo_lib import bundles, local, triggers, versions
from echo_lib.errors import EchoError
from echo_lib.install import install
from echo_lib.project import Project, skill_lines
from tests.helpers import git, make_git_dir
from tests.test_bundles import make_bundle, with_catalog

SOURCE = Path(__file__).resolve().parent.parent
OLD = "v0.6.1"  # the last echo with the catalog in its core


def echo(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "_echo/echo.py"), "--root", str(root), *args],
                          capture_output=True, text=True, encoding="utf-8")


class AreaMappingTests(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        install(SOURCE, self.root)
        self.proj = Project(self.root)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name)
        with_catalog(self.src)
        self.kit(1, "Name tests after the behavior.")

    def kit(self, version: int, text: str) -> None:
        make_bundle(self.src, "kit", version=str(version), includes=["catalog"], areas={"tests": "Test code."},
                    tags={"code": "Task writes code."}, skills=[["s1", "tests", "code"]],
                    files={"knowledge/kit.md": f"tests\nTests live in tests/.\n\n## code\n{text}\n",
                           "skills/s1/SKILL.md": "---\nname: s1\ndescription: Does s1.\n---\n"})

    def prompt(self, *args: str) -> str:
        r = echo(self.root, "prompt", "--no-count", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_upgrade_moves_knowledge_from_a_tag_to_an_area(self):
        make_bundle(self.src, "board", version="1", includes=["catalog"], tags={"board": "Task uses the board."},
                    skills=[["s2", "*", "board"]],
                    files={"knowledge/board.md": "*\n\n## board\nUse the board.\n",
                           "skills/s2/SKILL.md": "---\nname: s2\ndescription: Does s2.\n---\n"})
        bundles.install(self.proj, self.src, "board")
        make_bundle(self.src, "board", version="2", includes=["catalog"], areas={"board": "The board."},
                    skills=[["s2", "board", "*"]],
                    files={"knowledge/board.md": "board\n\nUse the board.\n",
                           "skills/s2/SKILL.md": "---\nname: s2\ndescription: Does s2.\n---\n"})
        self.assertEqual(bundles.upgrade(self.proj, self.src, ["board"]), ["upgraded board 1 -> 2"])
        self.assertNotIn("board", self.proj.tags().active)
        self.assertEqual(self.proj.areas().active, ["board"])
        self.assertIn("Use the board.", self.prompt("--area", "board"))

    def test_prompt_fires_bundles_changed_no_hook_saw(self):
        bundles.install(self.proj, self.src, "kit")
        log = self.root / ".git" / "fired.log"
        script = self.root / "_echo" / "checks" / "fired.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("import sys\nprint('fired', file=open(sys.argv[1], 'a'))\nsys.exit('boom')\n",
                          encoding="utf-8")
        triggers.add(self.proj, triggers.Binding("echo:bundles-changed", "checks/fired.py", (log.as_posix(),)))
        (self.root / ".git" / triggers.SEEN).unlink(missing_ok=True)  # as a fresh clone: no state seen
        r = echo(self.root, "prompt", "--no-count", "--area", "tests")
        self.assertEqual(r.returncode, 0, r.stderr)  # a failed script never fails prompt
        self.assertIn("echo: echo:bundles-changed failed (ignored): checks/fired.py: boom", r.stderr)
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])  # prompt wrote the state it saw
        self.assertEqual(log.read_text(encoding="utf-8"), "fired\n")

    def test_bundle_area_goes_where_the_consumer_says(self):
        out = bundles.install(self.proj, self.src, "kit", areas={"tests": "qa"})
        self.assertIn("installed kit 1", out)
        self.assertEqual(self.proj.areas().active, ["qa"])
        self.assertEqual(self.proj.areas().description("qa"), "Test code.")
        self.assertEqual((self.root / "_echo/knowledge/kit.md").read_text(encoding="utf-8").splitlines()[0], "qa")
        self.assertEqual(skill_lines(self.proj), ["s1 qa code"])
        self.assertIn("## tag: code\nName tests after the behavior.", self.prompt("--area", "qa", "--tag", "code"))
        self.assertIn("- `qa`: Test code.", echo(self.root, "index").stdout)
        self.assertEqual(bundles.load_record(self.proj)["kit"]["areas"], {"tests": "qa"})
        self.assertEqual(echo(self.root, "validate").returncode, 0)

        self.kit(2, "Name tests after what they prove.")  # the upgrade keeps the mapping
        self.assertEqual(bundles.upgrade(self.proj, self.src, ["kit"]), ["upgraded kit 1 -> 2"])
        self.assertIn("what they prove", self.prompt("--area", "qa", "--tag", "code"))
        self.assertEqual(self.proj.areas().active, ["qa"])

        bundles.remove(self.proj, "kit")
        self.assertEqual(self.proj.areas().active, [])
        self.assertFalse((self.root / "_echo/knowledge/kit.md").exists())

    def test_an_area_with_a_common_text_maps_onto_any_area(self):
        bundles.install(self.proj, self.src, "kit", areas={"tests": "*"})
        self.assertEqual(self.proj.areas().active, [])
        self.assertEqual((self.root / "_echo/knowledge/kit.md").read_text(encoding="utf-8").splitlines()[0], "*")
        self.assertIn("# any area\nTests live in tests/.\n\n## tag: code\nName tests after the behavior.\n",
                      self.prompt("--tag", "code"))
        self.assertEqual(echo(self.root, "validate").returncode, 0)

    def test_no_mapping_keeps_the_bundle_name(self):
        bundles.install(self.proj, self.src, "kit")
        self.assertEqual(self.proj.areas().active, ["tests"])
        self.assertIn("Tests live in tests/.", self.prompt("--area", "tests", "--tag", "code"))

    def test_existing_project_area_keeps_its_description(self):
        bundles.install(self.proj, self.src, "catalog")  # from the same source the upgrade compares with
        self.assertEqual(echo(self.root, "area", "add", "qa", "Our QA.").returncode, 0)
        bundles.install(self.proj, self.src, "kit", areas={"tests": "qa"})
        self.assertEqual(self.proj.areas().description("qa"), "Our QA.")
        self.assertNotIn("area:qa", bundles.load_record(self.proj)["kit"]["items"])
        self.assertEqual(bundles.upgrade(self.proj, self.src), ["everything is up to date"])
        bundles.remove(self.proj, "kit")
        self.assertEqual(self.proj.areas().active, ["qa"])  # the project's area stays

    def own_qa_text(self, text: str) -> None:
        echo(self.root, "bundle", "install", "catalog")
        echo(self.root, "area", "add", "qa", "Our QA.")
        echo(self.root, "tag", "add", "code", "Task writes code.")
        r = echo(self.root, "set", "qa", "--tag", "code", text)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_texts_in_the_same_area_sit_side_by_side(self):
        self.own_qa_text("Our rule.")
        bundles.install(self.proj, self.src, "kit", areas={"tests": "qa"})
        served = self.prompt("--area", "qa", "--tag", "code")
        self.assertIn("Name tests after the behavior.", served)
        self.assertIn("Our rule.", served)

    def test_text_over_the_limit_is_refused_before_anything_changes(self):
        self.own_qa_text("\n".join(f"Rule {i}." for i in range(199)))
        areas, record = self.proj.areas().active, bundles.load_record(self.proj)
        with self.assertRaises(EchoError) as cm:
            bundles.install(self.proj, self.src, "kit", areas={"tests": "qa"})
        self.assertIn("needs the user's decision", str(cm.exception))
        self.assertFalse((self.root / "_echo/knowledge/kit.md").exists())
        self.assertEqual(self.proj.areas().active, areas)
        self.assertEqual(bundles.load_record(self.proj), record)

    def test_bad_mappings(self):
        with self.assertRaisesRegex(EchoError, "has no area 'nope'"):
            bundles.install(self.proj, self.src, "kit", areas={"nope": "qa"})
        with self.assertRaisesRegex(EchoError, "FROM=TO"):
            bundles.parse_mapping(["tests"])
        with self.assertRaisesRegex(EchoError, "'qa' is not an area"):
            bundles.install(self.proj, self.src, "kit", areas={"tests": "qa.tests"})
        self.assertNotIn("kit", bundles.load_record(self.proj))
        self.assertEqual(self.proj.areas().active, [])

    def test_cli_mapping(self):
        r = echo(self.root, "bundle", "install", "file-limits", "--area", "tests=qa")
        self.assertEqual(r.returncode, 1)
        self.assertIn("bundle file-limits has no area 'tests'", r.stderr)


class NestedBundleTests(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        install(SOURCE, self.root, ["catalog"])
        self.proj = Project(self.root)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name)
        with_catalog(self.src)
        make_bundle(self.src, "kit", includes=["catalog"], tags={"code": "Task writes code."},
                    areas={"tests": "Test code.", "tests.unit": "Unit tests."},
                    skills=[["s1", "tests.unit", "code"]],
                    files={"knowledge/kit-unit.md": "tests.unit\n\n## code\nOne behavior per test.\n",
                           "skills/s1/SKILL.md": "---\nname: s1\ndescription: Does s1.\n---\n"})

    def test_mapping_takes_the_children_along(self):
        self.assertEqual(echo(self.root, "area", "add", "qa", "Our QA.").returncode, 0)
        bundles.install(self.proj, self.src, "kit", areas={"tests": "qa.tests"})
        self.assertEqual(self.proj.areas().active, ["qa", "qa.tests", "qa.tests.unit"])
        self.assertEqual((self.root / "_echo/knowledge/kit-unit.md").read_text(encoding="utf-8").splitlines()[0],
                         "qa.tests.unit")
        self.assertEqual(skill_lines(self.proj), ["s1 qa.tests.unit code"])
        self.assertIn("- `qa.tests.unit`: Unit tests.", echo(self.root, "prompt", "--area", "qa.tests").stdout)
        self.assertEqual(echo(self.root, "validate").returncode, 0)
        bundles.remove(self.proj, "kit")
        self.assertEqual(self.proj.areas().active, ["qa"])

    def test_any_area_cannot_take_children(self):
        with self.assertRaisesRegex(EchoError, "children"):
            bundles.install(self.proj, self.src, "kit", areas={"tests": "*"})

    def test_remove_keeps_an_area_the_project_grew_under_it(self):
        bundles.install(self.proj, self.src, "kit")
        self.assertEqual(echo(self.root, "area", "add", "tests.mine", "Our own tests.").returncode, 0)
        with self.assertRaises(bundles.BundleConflict) as cm:
            bundles.remove(self.proj, "kit")
        self.assertIn("tests.mine", str(cm.exception))
        self.assertIn("kit", bundles.load_record(self.proj))
        bundles.remove(self.proj, "kit", mode="keep")
        self.assertEqual(self.proj.areas().active, ["tests", "tests.mine"])

    def test_remove_take_removes_the_subtree(self):
        bundles.install(self.proj, self.src, "kit")
        echo(self.root, "area", "add", "tests.mine", "Our own tests.")
        bundles.remove(self.proj, "kit", mode="take")
        self.assertEqual(self.proj.areas().active, [])

    def test_keep_on_a_child_keeps_its_parent(self):
        bundles.install(self.proj, self.src, "kit")
        self.assertEqual(echo(self.root, "area", "describe", "tests.unit", "Our unit tests.").returncode, 0)
        bundles.remove(self.proj, "kit", mode="keep")
        self.assertEqual(self.proj.areas().active, ["tests", "tests.unit"])

    def test_missing_parent_stops_the_install_before_its_includes(self):
        make_bundle(self.src, "suite", includes=["kit"], areas={"own": "Own."})
        with self.assertRaisesRegex(EchoError, "'qa' is not an area"):
            bundles.install(self.proj, self.src, "suite", areas={"own": "qa.own"})
        self.assertNotIn("kit", bundles.load_record(self.proj))
        self.assertEqual(self.proj.areas().active, [])

    def test_validate_wants_the_parent_declared(self):
        make_bundle(self.src, "orphan", includes=["catalog"], areas={"a.b": "Child."})
        self.assertTrue(any("'a.b'" in e and "parent" in e for e in bundles.validate(self.src)))


class CatalogBundleTests(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        (self.root / "CLAUDE.md").write_text("team rules\n", encoding="utf-8")
        self.proj = Project(self.root)

    def test_without_catalog_echo_stays_out_of_agent_files(self):
        install(SOURCE, self.root, ["core", "file-limits"])
        self.assertEqual((self.root / "CLAUDE.md").read_text(encoding="utf-8"), "team rules\n")
        self.assertFalse((self.root / "AGENTS.md").exists())
        self.assertFalse((self.root / "_echo/index.md").exists())
        self.assertEqual(echo(self.root, "tag", "add", "docs", "Task changes docs.").returncode, 0)  # no catalog to tell
        r = echo(self.root, "prompt", "--tag", "code")
        self.assertEqual(r.returncode, 1)
        self.assertIn("bundle install catalog", r.stderr)
        self.assertEqual(echo(self.root, "trigger", "run", "git:pre-commit").returncode, 0)

    def test_remove_takes_everything_it_placed(self):
        install(SOURCE, self.root, ["catalog"])
        echo(self.root, "area", "add", "server", "Server code.")
        echo(self.root, "set", "server", "Relay server.")
        self.assertIn(local.AGENT_FILES[0], [p.name for p in self.root.iterdir()])
        self.assertTrue((self.root / ".claude/skills/echo/SKILL.md").exists())
        out = bundles.remove(self.proj, "catalog")
        self.assertIn("removed catalog", out)
        self.assertEqual((self.root / "CLAUDE.md").read_text(encoding="utf-8"), "team rules\n")
        self.assertFalse((self.root / "AGENTS.md").exists())  # echo made it for the link only
        for p in (".claude", "_echo/index.md", "_echo/base.json", "_echo/scripts", "_echo/claude-skills"):
            self.assertFalse((self.root / p).exists(), p)
        self.assertTrue((self.root / "_echo/knowledge/server/_common.md").exists())  # the project's knowledge stays
        self.assertEqual(self.proj.areas().active, ["server"])

    def test_pr_needs_the_catalog(self):
        install(SOURCE, self.root, ["pr"])
        with self.assertRaisesRegex(EchoError, "included by pr"):
            bundles.remove(self.proj, "catalog")


def _old_echo(case: unittest.TestCase) -> Path:
    """echo as released before the catalog became a bundle."""
    r = subprocess.run(["git", "-C", str(SOURCE), "archive", "--format=tar", OLD], capture_output=True)
    if r.returncode != 0:
        case.skipTest(f"no tag {OLD} in this clone")
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as t:
        t.extractall(tmp.name, filter="data")
    return Path(tmp.name)


class UpdateFromCoreCatalogTests(unittest.TestCase):
    """A project made by echo with the catalog in its core updates with nothing lost."""

    def old_project(self, private: bool) -> Path:
        old = _old_echo(self)
        root = make_git_dir(self)
        (root / "CLAUDE.md").write_text("team rules\n", encoding="utf-8")
        r = subprocess.run([sys.executable, str(old / "echo.py"), "install", str(root), "--bundle", "pr"]
                           + (["--private"] if private else []), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        steps = [["area", "add", "server", "Server code."], ["tag", "add", "tests", "Task writes tests."],
                 ["set", "server", "Relay server."], ["set", "server", "--tag", "tests", "Use EditMode."],
                 ["set", "*", "--tag", "code", "Our own rule."], ["hint", "add", "--area", "server", "a trap"],
                 ["prompt", "--area", "server", "--tag", "tests"]]
        skill = root / "src-skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text("---\nname: src-skill\ndescription: Does it.\n---\n", encoding="utf-8")
        steps += [["skill", "add", str(skill)], ["skill", "bind", "src-skill", "--tag", "tests"]]
        for args in steps:
            r = subprocess.run([sys.executable, str(root / "_echo/echo.py"), *args], cwd=root, capture_output=True,
                               text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        git(root, "add", "-A")
        git(root, "commit", "-q", "--no-verify", "-m", "old echo")
        return root

    def snapshot(self, root: Path, legacy: bool = True) -> dict:
        r = subprocess.run([sys.executable, str(root / "_echo/echo.py"), "prompt", "--no-count", "--area", "server",
                            "--tag", "tests", "--tag", "code", "--tag", "pr"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = {rel: (root / rel).read_text(encoding="utf-8") for rel in
                ("_echo/areas.txt", "_echo/tags.txt", "_echo/skills.txt", "_echo/hits.jsonl")
                if legacy and (root / rel).exists()}
        if legacy:  # the old files until `layout` moves them
            data["knowledge"] = {p.name: p.read_text(encoding="utf-8") for p in (root / "_echo/knowledge").iterdir()}
        data["hints"] = sorted(p.name for p in (root / "_echo/hints").iterdir())
        data["skills"] = sorted(p.name for p in (root / "_echo/skills").iterdir())
        data["prompt"] = [l for l in r.stdout.splitlines() if l.strip()]  # authors are now split by a blank line
        return data

    def check_update(self, private: bool) -> Path:
        root = self.old_project(private)
        before = self.snapshot(root)
        history = (root / "_echo/history.jsonl").read_text(encoding="utf-8")
        out = install(SOURCE, root)
        self.assertIn("installed catalog 10", out)
        # the catalog brings one file of its own: the rule on echo failures, a common text of area `*` that every
        # prompt serves; nothing else changes
        rule = (SOURCE / "bundles/catalog/files/knowledge/echo-failure.md").read_text(encoding="utf-8")
        installed = self.snapshot(root)
        self.assertEqual(installed["knowledge"].pop("echo-failure.md"), rule)
        served_before = before.pop("prompt")
        served = installed.pop("prompt")
        self.assertTrue(set(served_before) < set(served), served)
        self.assertIn("An echo failure is a defect of echo for every consumer", "\n".join(served))
        self.assertEqual(installed, before)
        self.assertTrue((root / "_echo/history.jsonl").read_text(encoding="utf-8").startswith(history))
        rec = bundles.load_record(Project(root))
        self.assertEqual(rec["core"]["version"], "3")  # its old check imported what moved into the catalog
        self.assertIn(f"link:{index.LINK}", rec["catalog"]["items"])
        pr_version = json.loads((SOURCE / "bundles/pr/bundle.json").read_text(encoding="utf-8"))["version"]
        self.assertEqual(bundles.upgrade(Project(root), SOURCE / "bundles")[:1], [f"upgraded pr 1 -> {pr_version}"])
        after = self.snapshot(root)
        self.assertEqual(after["knowledge"].pop("echo-failure.md"), rule)
        for f in (SOURCE / "bundles/pr/files/knowledge").iterdir():  # pr's own knowledge is the new version
            self.assertEqual(after["knowledge"].pop(f.name), f.read_text(encoding="utf-8"))
            before["knowledge"].pop(f.name, None)
        served = after.pop("prompt")  # it serves pr's new text
        self.assertEqual(after, before)
        r = subprocess.run([sys.executable, str(root / "_echo/echo.py"), "layout"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8")  # the migration's step: one file per record
        self.assertEqual(r.returncode, 0, r.stderr)
        for rel in ("_echo/areas.txt", "_echo/tags.txt", "_echo/skills.txt", "_echo/hits.jsonl",
                    "_echo/history.jsonl", "_echo/index.md"):
            self.assertFalse((root / rel).exists(), rel)
        moved = self.snapshot(root, legacy=False)
        self.assertEqual(moved["prompt"], served)
        self.assertEqual((moved["hints"], moved["skills"]), (before["hints"], before["skills"]))
        self.assertTrue(Project(root).history_dir.is_dir())
        versions.set_migrated(Project(root), versions.installed(Project(root)))  # the agent ran `migrations`
        r = subprocess.run([sys.executable, str(root / "_echo/echo.py"), "trigger", "run", "git:pre-commit"],
                           cwd=root, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, ""))  # the core and catalog checks pass
        self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8").splitlines()[0], "team rules")
        return root

    def test_shared(self):
        root = self.check_update(private=False)
        self.assertTrue((root / ".claude/skills/echo/SKILL.md").exists())
        self.assertIn("Before any task", (root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_private(self):
        root = self.check_update(private=True)
        self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), "team rules\n")
        self.assertIn("Before any task", (root / "CLAUDE.local.md").read_text(encoding="utf-8"))
        self.assertTrue((root / ".claude/skills/echo/SKILL.md").exists())
        self.assertEqual(json.loads((root / "_echo/config.json").read_text(encoding="utf-8"))["mode"], "private")


if __name__ == "__main__":
    unittest.main()
