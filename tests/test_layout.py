"""Knowledge in branches and worktrees: every record is a file of its own, so branches merge with plain git (no
merge driver, as on GitHub); a branch made before that is fixed by `layout` after it merges main."""
import json
import subprocess
import unittest
from pathlib import Path

from catalog_lib import changes, layout, records, search, skills
from catalog_lib.base import prompt
from catalog_lib.stats import hit_lines, stats
from echo_lib import history
from echo_lib.project import Project, skill_lines
from tests.helpers import git, make_git_dir, tags
from tests.test_skills import make_skill


def merge(root: Path, branch: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), "merge", "--no-edit", "-q", branch], capture_output=True, text=True)


def commit(root: Path, message: str) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


def unmerged(root: Path) -> str:
    return subprocess.run(["git", "-C", str(root), "ls-files", "-u"], capture_output=True, text=True).stdout


class BranchesMerge(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        git(self.root, "branch", "-M", "main")
        (self.root / ".gitignore").write_text("_echo/base.json\n", encoding="utf-8")
        self.proj = Project(self.root)
        changes.area_add(self.proj, "server", "Server code")
        changes.area_add(self.proj, "old", "Old code")
        changes.tag_add(self.proj, "tests", "Writing tests")
        changes.set_text(self.proj, "server", "tests", "Base rule.")
        changes.set_text(self.proj, "server", None, "Server common.")
        commit(self.root, "main")

    @tags("slow")
    def test_two_branches_change_knowledge_and_merge_without_conflicts(self):
        git(self.root, "checkout", "-q", "-b", "a")
        changes.area_add(self.proj, "client", "Client code")
        changes.set_text(self.proj, "client", None, "Client common.")
        changes.set_text(self.proj, "server", "tests", "Rule from a.")
        records.add_hint(self.proj, ["server"], ["tests"], "hint from a")
        skills.add(self.proj, make_skill(self.root, "tdd"))
        skills.bind(self.proj, skills.Binding("tdd", "*", "tests"))
        prompt(self.proj, ["server"], ["tests"])
        commit(self.root, "a")

        git(self.root, "checkout", "-q", "main")
        git(self.root, "checkout", "-q", "-b", "b")
        changes.tag_add(self.proj, "docs", "Writing docs")
        changes.set_text(self.proj, "server", "docs", "Docs rule.")
        changes.set_text(self.proj, "*", "docs", "Docs anywhere.")
        changes.describe(self.proj, "area", "server", "Server side")
        changes.area_remove(self.proj, "old")
        records.add_request(self.proj, "area", "infra", "deploys")
        prompt(self.proj, ["server"], ["docs"])
        search.search(self.proj, ["docs"])
        commit(self.root, "b")

        git(self.root, "checkout", "-q", "main")
        prompt(self.proj, ["server"], ["tests"])
        commit(self.root, "main uses it")

        for branch in ("a", "b"):
            r = merge(self.root, branch)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(unmerged(self.root), "")

        areas, tags = self.proj.areas(), self.proj.tags()
        self.assertEqual(areas.active, ["client", "server"])
        self.assertEqual(areas.description("server"), "Server side")
        self.assertEqual(tags.active, ["docs", "tests"])
        out = prompt(self.proj, ["server", "client"], ["tests", "docs"], count=False)
        for text in ("Server common.", "Rule from a.", "Docs rule.", "Docs anywhere.", "Client common.", "tdd"):
            self.assertIn(text, out)
        self.assertNotIn("Base rule.", out)
        self.assertEqual(sorted(r["kind"] for r in records.list_records(self.proj)), ["area", "hint"])
        self.assertEqual(skill_lines(self.proj), ["tdd * tests"])
        events = [e["event"] for e in history.events(self.proj)]
        for e in ("set", "created", "skill_bind", "area_marked_removed"):
            self.assertIn(e, events)
        self.assertEqual({p.name for p in self.proj.hits_dir.iterdir()}, {"a.jsonl", "b.jsonl", "main.jsonl"})
        self.assertEqual(len(hit_lines(self.proj)), 4)
        self.assertTrue(stats(self.proj))
        self.assertEqual(layout.legacy_files(self.proj), [])

    @tags("medium")
    def test_hits_of_a_branch_stay_in_its_own_file(self):
        git(self.root, "checkout", "-q", "-b", "slot/1")
        prompt(self.proj, ["server"], ["tests"])
        self.assertEqual([p.name for p in self.proj.hits_dir.iterdir()], ["slot_1.jsonl"])


OLD_AREAS = "server Server code\n"
OLD_TAGS = "tests Writing tests\ndocs Writing docs\n"
OLD_SERVER = "server\n\nServer common.\n\n## tests\nBase rule.\n"


def event(n: int, what: str) -> str:
    return json.dumps({"time": f"2026-01-0{n}T00:00:00+00:00", "event": what, "sha": None}) + "\n"


class OldBranch(unittest.TestCase):
    """A branch made before one file per record keeps writing the old shared files."""

    def setUp(self):
        self.root = make_git_dir(self)
        git(self.root, "branch", "-M", "main")
        (self.root / ".gitignore").write_text("_echo/base.json\n", encoding="utf-8")
        echo = self.root / "_echo"
        (echo / "knowledge").mkdir(parents=True)
        (echo / "search").mkdir()
        (echo / "areas.txt").write_text(OLD_AREAS, encoding="utf-8")
        (echo / "tags.txt").write_text(OLD_TAGS, encoding="utf-8")
        (echo / "knowledge" / "server.md").write_text(OLD_SERVER, encoding="utf-8")
        (echo / "history.jsonl").write_text(event(1, "base"), encoding="utf-8")
        (echo / "hits.jsonl").write_text('{"n": 1}\n', encoding="utf-8")
        (echo / "skills.txt").write_text("", encoding="utf-8")
        (echo / "index.md").write_text("# old index\n", encoding="utf-8")
        (echo / "search" / "keys.json").write_text(json.dumps({"server\ttests": {"hash": "h", "keys": ["k"]}}),
                                                  encoding="utf-8")
        commit(self.root, "old layout")
        self.proj = Project(self.root)

    def old_branch(self, server: str) -> None:
        echo = self.root / "_echo"
        git(self.root, "checkout", "-q", "-b", "old")
        (echo / "areas.txt").write_text(OLD_AREAS + "client Client code\n", encoding="utf-8")
        (echo / "knowledge" / "server.md").write_text(server, encoding="utf-8")
        with (echo / "history.jsonl").open("a", encoding="utf-8") as f:
            f.write(event(2, "old"))
        with (echo / "hits.jsonl").open("a", encoding="utf-8") as f:
            f.write('{"n": 2}\n')
        (echo / "skills.txt").write_text("tdd * tests\n", encoding="utf-8")
        (echo / "index.md").write_text("# old index, client\n", encoding="utf-8")
        keys = {"server\ttests": {"hash": "h", "keys": ["k"]}, "client\t": {"hash": "c", "keys": ["c"]}}
        (echo / "search" / "keys.json").write_text(json.dumps(keys), encoding="utf-8")
        commit(self.root, "old branch")
        git(self.root, "checkout", "-q", "main")

    def main_moves(self) -> None:
        done, conflicts = layout.run(self.proj)
        self.assertEqual(conflicts, [])
        self.assertIn("knowledge/server.md", done)
        self.assertEqual(layout.legacy_files(self.proj), [])
        changes.set_text(self.proj, "server", "docs", "Docs rule.")
        commit(self.root, "layout")

    @tags("medium")
    def test_layout_moves_the_old_files(self):
        self.main_moves()
        self.assertEqual(self.proj.areas().active, ["server"])
        self.assertEqual(self.proj.tags().active, ["docs", "tests"])
        out = prompt(self.proj, ["server"], ["tests", "docs"], count=False)
        self.assertEqual(out, "# area: server\nServer common.\n\n## tag: tests\nBase rule.\n\n## tag: docs\nDocs rule.\n")
        self.assertEqual(hit_lines(self.proj), ['{"n": 1}'])
        self.assertIn("server\ttests", search.load_keys(self.proj))
        self.assertFalse((self.proj.echo_dir / "index.md").exists())
        self.assertEqual(layout.run(self.proj), ([], []))  # twice: nothing left

    @tags("medium")
    def test_events_of_one_second_keep_their_order(self):
        names = [f"e{i}" for i in range(8)]
        (self.proj.echo_dir / "history.jsonl").write_text("".join(event(1, n) for n in names), encoding="utf-8")
        layout.run(self.proj)
        self.assertEqual([e["event"] for e in history.events(self.proj)], names)

    @tags("slow")
    def test_old_branch_merges_main_then_layout(self):
        self.old_branch(OLD_SERVER.replace("Base rule.", "Rule from old.") + "\n## docs\nOld docs.\n")
        self.main_moves()
        main_docs = "Docs rule."
        git(self.root, "checkout", "-q", "old")
        self.assertNotEqual(merge(self.root, "main").returncode, 0)  # git stops on the old files
        done, conflicts = layout.run(self.proj)
        self.assertIn("areas.txt", done)
        self.assertEqual(conflicts, ["_echo/knowledge/server/docs.md"])  # both added a docs text
        path = self.proj.knowledge_dir / "server" / "docs.md"
        text = path.read_text(encoding="utf-8")
        self.assertIn("<<<<<<<", text)
        self.assertIn(main_docs, text)
        self.assertIn("Old docs.", text)
        path.write_text("server\n\n## docs\nMerged docs.\n", encoding="utf-8")
        git(self.root, "add", "--", str(path))
        self.assertEqual(unmerged(self.root), "")
        git(self.root, "commit", "-q", "--no-edit")

        self.assertEqual(self.proj.areas().active, ["client", "server"])
        out = prompt(self.proj, ["server"], ["tests", "docs"], count=False)
        self.assertEqual(out, "# area: server\nServer common.\n\n## tag: tests\nRule from old.\n\n## tag: docs\n"
                              "Merged docs.\n")
        self.assertEqual(skill_lines(self.proj), ["tdd * tests"])
        self.assertEqual([e["event"] for e in history.events(self.proj) if e["event"] in ("base", "old")],
                         ["base", "old"])
        self.assertEqual(sorted(hit_lines(self.proj)), ['{"n": 1}', '{"n": 2}'])
        self.assertIn("client\t", search.load_keys(self.proj))
        self.assertEqual(layout.legacy_files(self.proj), [])

        git(self.root, "checkout", "-q", "main")
        r = merge(self.root, "old")  # and back into main: nothing left to conflict
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(layout.legacy_files(self.proj), [])

    @tags("slow")
    def test_old_branch_without_overlap_needs_no_hand_fix(self):
        self.old_branch(OLD_SERVER.replace("Base rule.", "Rule from old."))
        self.main_moves()
        git(self.root, "checkout", "-q", "old")
        merge(self.root, "main")
        self.assertEqual(layout.run(self.proj)[1], [])
        self.assertEqual(unmerged(self.root), "")
        git(self.root, "commit", "-q", "--no-edit")
        out = prompt(self.proj, ["server"], ["tests", "docs"], count=False)
        self.assertEqual(out, "# area: server\nServer common.\n\n## tag: tests\nRule from old.\n\n## tag: docs\n"
                              "Docs rule.\n")

    @tags("medium")
    def test_problems_name_the_old_files(self):
        self.assertIn("run `python _echo/echo.py layout`", layout.problems(self.proj)[0])


if __name__ == "__main__":
    unittest.main()
