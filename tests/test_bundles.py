import json
import shutil
import tempfile
import unittest
from pathlib import Path

from echo_lib import bundles, triggers
from catalog_lib import index
from catalog_lib.base import prompt
from catalog_lib.changes import set_text
from echo_lib.errors import EchoError
from echo_lib.install import install
from echo_lib.project import Project
from tests.helpers import make_git_dir, make_repo, tags

SOURCE = Path(__file__).resolve().parent.parent


def make_bundle(src: Path, name: str, version="1", files=None, **meta) -> None:
    d = src / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    (d / "bundle.json").write_text(json.dumps({"name": name, "version": version, "description": f"{name} bundle", **meta}),
                                   encoding="utf-8")
    for rel, text in (files or {}).items():
        p = d / "files" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name)

    def test_shipped_bundles_are_valid(self):
        self.assertEqual(bundles.validate(SOURCE / "bundles"), [])
        cat = bundles.catalog(SOURCE / "bundles")
        self.assertEqual(bundles.closure(cat, "slots"), ["core", "catalog", "pr", "slots"])
        self.assertEqual(bundles.closure(cat, "unity-limits"), ["file-limits", "unity-limits"])

    def test_validate_reports(self):
        make_bundle(self.src, "a", includes=["b"])
        make_bundle(self.src, "b", includes=["a"])
        make_bundle(self.src, "c", includes=["nope"], tags={"x": "y" * 60, "Bad name": "ok"},
                    triggers=[["git:pre-commit", "checks/missing.py"], ["git:nope", "checks/k.py"]],
                    files={"checks/k.py": "", "other/z.txt": "", "knowledge/k.md": "server\ncommon\n## t\ntext\n"})
        make_bundle(self.src, "d", version="")
        errs = "\n".join(bundles.validate(self.src))
        for part in ("include cycle", "unknown bundle 'nope'", "tag x: description 60 > 50", "bad tag name",
                     "'checks/missing.py' is not delivered", "unknown trigger 'git:nope'", "other/z.txt: must be under",
                     "include 'catalog'", "no catalog bundle in the source", "bundles/d: version and description are required"):
            self.assertIn(part, errs)


def version(name: str) -> str:
    return json.loads((SOURCE / "bundles" / name / "bundle.json").read_text(encoding="utf-8"))["version"]


def own_triggers(proj) -> list[str]:
    """Trigger lines, the catalog's left out."""
    return [b.line() for b in triggers.load(proj) if "catalog" not in b.script]


def with_catalog(src: Path) -> None:
    """The shipped catalog without its knowledge: what a test serves is its own text."""
    shutil.copytree(SOURCE / "bundles" / "catalog", src / "catalog",
                    ignore=shutil.ignore_patterns("__pycache__", "knowledge"))


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        install(SOURCE, self.root)
        self.proj = Project(self.root)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name)
        with_catalog(self.src)
        make_bundle(self.src, "base", includes=["catalog"], tags={"code": "Task writes code."})
        make_bundle(self.src, "rules", includes=["base"], tags={"perf": "Performance work."},
                    files={"knowledge/rules.md": "*\n\n## code\nKeep it short.\n", "checks/c.py": "print('v1')\n"},
                    triggers=[["git:pre-commit", "checks/c.py", "5"]])

    def record(self) -> dict:
        return bundles.load_record(self.proj)

    def test_install_with_includes(self):
        out = bundles.install(self.proj, self.src, "rules")
        catalog_version = bundles.catalog(self.src)["catalog"].version  # the shipped catalog, copied by with_catalog
        self.assertEqual(out, [f"installed catalog {catalog_version}", "installed base 1", "installed rules 1",
                               "no agent hook in .codex/hooks.json: no .codex/ in the project"])
        self.assertEqual(self.proj.tags().active, ["code", "perf"])
        self.assertEqual(prompt(self.proj, [], ["code"]), "# any area\n\n## tag: code\nKeep it short.\n")
        self.assertEqual(own_triggers(self.proj), ["git:pre-commit checks/c.py 5"])
        self.assertEqual(triggers.missing_hooks(self.proj), [])
        self.assertEqual(sorted(self.record()), ["base", "catalog", "rules"])
        self.assertIn("- `perf`: Performance work.", index.render(self.proj))
        self.assertEqual(bundles.install(self.proj, self.src, "rules"), ["rules is already installed"])

    def test_upgrade_applies_untouched_items(self):
        bundles.install(self.proj, self.src, "rules")
        make_bundle(self.src, "rules", version="2", includes=["base"], tags={"perf": "Speed work."},
                    files={"checks/c.py": "print('v2')\n", "checks/d.py": "print('new')\n"},
                    triggers=[["git:pre-commit", "checks/d.py"]])
        self.assertEqual(bundles.upgrade(self.proj, self.src), ["upgraded rules 1 -> 2"])
        self.assertEqual((self.root / "_echo/checks/c.py").read_text(encoding="utf-8"), "print('v2')\n")
        self.assertFalse((self.root / "_echo/knowledge/rules.md").exists())
        self.assertEqual(self.proj.tags().description("perf"), "Speed work.")
        self.assertEqual(own_triggers(self.proj), ["git:pre-commit checks/d.py"])
        self.assertEqual(self.record()["rules"]["version"], "2")
        self.assertEqual(bundles.upgrade(self.proj, self.src), ["everything is up to date"])
        make_bundle(self.src, "rules", version="2", includes=["base"], tags={"perf": "Speed work."},
                    files={"checks/c.py": "print('v2')\n", "checks/d.py": "print('fixed')\n"},
                    triggers=[["git:pre-commit", "checks/d.py"]])
        self.assertEqual(bundles.upgrade(self.proj, self.src), ["updated rules 2 (same version)"])
        self.assertEqual((self.root / "_echo/checks/d.py").read_text(encoding="utf-8"), "print('fixed')\n")

    def test_upgrade_conflict_keep_and_take(self):
        bundles.install(self.proj, self.src, "rules")
        (self.root / "_echo/checks/c.py").write_text("print('mine')\n", encoding="utf-8")
        make_bundle(self.src, "rules", version="2", includes=["base"], tags={"perf": "Performance work."},
                    files={"knowledge/rules.md": "*\n\n## code\nKeep it shorter.\n", "checks/c.py": "print('v2')\n"},
                    triggers=[["git:pre-commit", "checks/c.py", "5"]])
        with self.assertRaises(bundles.BundleConflict) as cm:
            bundles.upgrade(self.proj, self.src)
        self.assertIn("file:checks/c.py: changed in the project", str(cm.exception))
        self.assertIn("Keep it short.", (self.root / "_echo/knowledge/rules.md").read_text(encoding="utf-8"))  # untouched
        self.assertEqual(self.record()["rules"]["version"], "1")

        out = bundles.upgrade(self.proj, self.src, mode="keep")
        self.assertIn("kept the project's file:checks/c.py", out)
        self.assertEqual((self.root / "_echo/checks/c.py").read_text(encoding="utf-8"), "print('mine')\n")
        self.assertIn("Keep it shorter.", (self.root / "_echo/knowledge/rules.md").read_text(encoding="utf-8"))

        make_bundle(self.src, "rules", version="3", includes=["base"], tags={"perf": "Performance work."},
                    files={"checks/c.py": "print('v3')\n"}, triggers=[["git:pre-commit", "checks/c.py", "5"]])
        with self.assertRaises(bundles.BundleConflict):
            bundles.upgrade(self.proj, self.src)
        bundles.upgrade(self.proj, self.src, mode="take")
        self.assertEqual((self.root / "_echo/checks/c.py").read_text(encoding="utf-8"), "print('v3')\n")

    def test_remove(self):
        bundles.install(self.proj, self.src, "rules")
        with self.assertRaises(EchoError):
            bundles.remove(self.proj, "base")
        set_text(self.proj, "*", "perf", "Project's own rule.")
        out = bundles.remove(self.proj, "rules")
        self.assertIn("removed rules", out)
        self.assertIn("base stays installed", out)
        self.assertTrue(any("kept tag 'perf'" in line for line in out))
        self.assertEqual(self.proj.tags().active, ["code", "perf"])
        self.assertFalse((self.root / "_echo/checks/c.py").exists())
        self.assertFalse((self.root / "_echo/knowledge/rules.md").exists())
        self.assertEqual(own_triggers(self.proj), [])
        bundles.remove(self.proj, "base")
        self.assertEqual(self.proj.tags().active, ["perf"])
        self.assertEqual(sorted(self.record()), ["catalog"])

    def test_skills_go_to_the_catalog(self):
        make_bundle(self.src, "sk", includes=["base"], skills=[["s1", "*", "code"]],
                    files={"skills/s1/SKILL.md": "---\nname: s1\ndescription: Does s1.\n---\n",
                           "skills/s1/ref/more.md": "more\n"})
        bundles.install(self.proj, self.src, "sk")
        skill = self.root / "_echo/skills/s1"
        self.assertEqual((skill / "ref/more.md").read_text(encoding="utf-8"), "more\n")
        self.assertIn("_echo/skills/s1/SKILL.md`: Does s1.", prompt(self.proj, [], ["code"]))
        (skill / "ref/more.md").write_text("changed\n", encoding="utf-8")
        with self.assertRaises(bundles.BundleConflict):
            bundles.remove(self.proj, "sk")
        bundles.remove(self.proj, "sk", mode="take")
        self.assertFalse(skill.exists())
        self.assertFalse(any((self.root / "_echo/bindings").glob("*")))

    def test_skill_needs_skill_md(self):
        make_bundle(self.src, "sk", files={"skills/s1/notes.md": "x\n"})
        self.assertIn("bundles/sk: files/skills/s1: no SKILL.md", bundles.validate(self.src))
        make_bundle(self.src, "sb", skills=[["nope", "*", "t"]])
        errs = "\n".join(bundles.validate(self.src))
        self.assertIn("skill 'nope' is not delivered", errs)
        self.assertIn("tag 't' is not declared", errs)

    def test_install_conflicts_with_existing_project_content(self):
        from catalog_lib.changes import tag_add
        tag_add(self.proj, "code", "Our own meaning.")
        with self.assertRaises(bundles.BundleConflict):
            bundles.install(self.proj, self.src, "base")
        bundles.install(self.proj, self.src, "base", mode="keep")
        self.assertEqual(self.proj.tags().description("code"), "Our own meaning.")


@tags("disk-mid")
class ProjectInstallTests(unittest.TestCase):
    def test_install_with_bundles(self):
        repo = make_git_dir(self)
        out = install(SOURCE, repo, ["slots", "unity-limits"])
        self.assertEqual([l for l in out if l.startswith("installed ")][:6], [
            f"installed core {version('core')}", f"installed catalog {version('catalog')}",
            f"installed pr {version('pr')}", f"installed slots {version('slots')}",
            "installed file-limits 2", "installed unity-limits 2"])
        self.assertEqual(out.count("no agent hook in .codex/hooks.json: no .codex/ in the project"), 1)
        for p in ("_echo/bundles/slots/bundle.json", "_echo/scripts/slots.py", "_echo/checks/slot_guard.py",
                  "_echo/checks/core_validation.py", "_echo/checks/max_assembly_lines_unity.py", "_echo/knowledge/slots.md",
                  "_echo/scripts/pr.py", "_echo/knowledge/pull-requests.md", "_echo/knowledge/merging.md",
                  "_echo/knowledge/branches.md", "_echo/checks/pr_push_guard.py",
                  "_echo/knowledge/echo-failure.md"):
            self.assertTrue((repo / p).exists(), p)
        proj = Project(repo)
        self.assertEqual(proj.tags().active, ["code", "feature", "merge", "pr"])
        self.assertEqual(len(triggers.load(proj)), 10)
        self.assertEqual(triggers.run(proj, "git:pre-commit", []), [])

    def test_a_selective_upgrade_refuses_an_incompatible_pair(self):
        """catalog 15 beside compress 12, or compress 13 beside slots 17, would read the parent or release without
        the guard: the upgrade refuses to leave them apart."""
        repo = make_git_dir(self)
        install(SOURCE, repo, ["compress", "slots"])
        record = bundles.load_record(Project(repo))
        record["compress"]["version"] = "12"
        (repo / "_echo/bundles.json").write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(bundles.BundleConflict, "compress 13"):
            bundles.upgrade(Project(repo), SOURCE / "bundles", ["catalog"])
        record["compress"]["version"] = version("compress")
        record["slots"]["version"] = "17"
        (repo / "_echo/bundles.json").write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(bundles.BundleConflict, "slots 19"):
            bundles.upgrade(Project(repo), SOURCE / "bundles", ["compress"])
        record["slots"]["version"] = version("slots")
        (repo / "_echo/bundles.json").write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(bundles.upgrade(Project(repo), SOURCE / "bundles", ["compress", "slots"]),
                         ["everything is up to date"])


if __name__ == "__main__":
    unittest.main()
