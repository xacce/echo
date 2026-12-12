import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import install_catalog, make_repo, older_core, tags

ECHO = Path(__file__).resolve().parent.parent / "echo.py"


@tags("disk-mid")
class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        install_catalog(self.root)

    def run_echo(self, *args, check=True):
        r = subprocess.run([sys.executable, str(ECHO), "--root", str(self.root), *args],
                           capture_output=True, text=True, encoding="utf-8")
        if check:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_outside_a_repository_says_use_root(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {k: v for k, v in os.environ.items() if k != "ECHO_ROOT"}
        env["PYTHONIOENCODING"] = "utf-8"
        r = subprocess.run([sys.executable, str(ECHO), "prompt", "--tag", "code"], cwd=tmp.name,
                           capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not inside a git repository (use --root)", r.stderr)  # the CLI's message, not a traceback
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def test_an_older_core_says_how_to_update_it(self):
        """`prompt` is the command every agent runs: a catalog newer than the core must say so, not traceback."""
        older_core(self.root)
        r = self.run_echo("prompt", "--tag", "code", check=False)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("python echo.py install <project>", r.stderr)
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def test_a_relative_root_and_the_run_cwd(self):
        """`--root rel` from the parent, and `run NAME` started in the project root: one project, absolute."""
        (self.root / "_echo/scripts/where.py").write_text("import os\nprint(os.getcwd())\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_AGENT_JOB", "ECHO_AGENT_INDEX")}
        env["PYTHONIOENCODING"] = "utf-8"

        def run(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(ECHO), "--root", self.root.name, *args], cwd=self.root.parent,
                                  capture_output=True, text=True, encoding="utf-8", env=env)

        r = run("tag", "add", "zone", "Some place.")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run("prompt", "--no-count", "--tag", "zone")
        self.assertEqual(r.returncode, 0, r.stderr)  # the alias starts catalog.py in the project, so rel resolves
        self.assertIn("echo failure (a skill, script, default or rule of echo failed)", r.stdout)
        self.assertIn("A check judges the git toplevel", r.stdout)  # the catalog's new rule, served with no tags
        r = run("run", "where")  # the script is started in the project root, not the caller's folder
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(r.stdout.strip()).resolve(), self.root.resolve())
        r = run("hook", "session")  # a relative root costs the agent nothing: the hook still prints the index
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("# echo: project knowledge", r.stdout)

    def test_root_child_writes_the_child_not_its_parent_repo(self):
        """`--root DIR` names DIR even inside another repository: the catalog writes DIR's knowledge, not its parent's."""
        self.run_echo("area", "add", "server", "Server code.")
        self.run_echo("tag", "add", "code", "Code.")
        self.run_echo("set", "server", "Parent text.", "--tag", "code")
        parent_file = self.root / "_echo/knowledge/server/code.md"
        child = self.root / "child"
        shutil.copytree(self.root / "_echo", child / "_echo")
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_PROJECT", "ECHO_ROOT")}
        r = subprocess.run([sys.executable, str(ECHO), "--root", str(child), "set", "server", "Child text.",
                            "--tag", "code"], cwd=self.root, capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Child text.", (child / "_echo/knowledge/server/code.md").read_text(encoding="utf-8"))
        self.assertIn("Parent text.", parent_file.read_text(encoding="utf-8"))  # the parent's knowledge is untouched

    def test_the_catalog_on_an_older_core_uses_its_cwd_project(self):
        """A catalog newer than the core (no project_root, no ECHO_PROJECT) still takes the nested --root's cwd."""
        self.run_echo("area", "add", "server", "Server code.")
        self.run_echo("tag", "add", "code", "Code.")
        self.run_echo("set", "server", "Parent text.", "--tag", "code")
        child = self.root / "child"
        shutil.copytree(self.root / "_echo", child / "_echo")
        core = child / "_echo/echo_lib/gitinfo.py"
        core.write_text(core.read_text(encoding="utf-8").replace("def project_root(", "def was_project_root("),
                         encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_PROJECT", "ECHO_ROOT")}
        r = subprocess.run([sys.executable, str(child / "_echo/scripts/catalog.py"), "set", "server", "Child text.",
                            "--tag", "code"], cwd=child, capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Child text.", (child / "_echo/knowledge/server/code.md").read_text(encoding="utf-8"))
        self.assertIn("Parent text.", (self.root / "_echo/knowledge/server/code.md").read_text(encoding="utf-8"))

    def test_a_direct_catalog_call_ignores_a_stale_echo_project(self):
        """ECHO_PROJECT names the dispatch's project, not another process's: a direct call from elsewhere falls back to cwd."""
        self.run_echo("area", "add", "server", "Server code.")
        self.run_echo("tag", "add", "code", "Code.")
        self.run_echo("set", "server", "Parent text.", "--tag", "code")
        child = self.root / "child"
        shutil.copytree(self.root / "_echo", child / "_echo")
        env = {k: v for k, v in os.environ.items() if k != "ECHO_ROOT"}
        env["ECHO_PROJECT"] = str(self.root)  # inherited from a process of the parent project
        r = subprocess.run([sys.executable, str(child / "_echo/scripts/catalog.py"), "set", "server", "Child text.",
                            "--tag", "code"], cwd=child, capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Child text.", (child / "_echo/knowledge/server/code.md").read_text(encoding="utf-8"))
        self.assertIn("Parent text.", (self.root / "_echo/knowledge/server/code.md").read_text(encoding="utf-8"))

    def test_cli_flow(self):
        self.run_echo("area", "add", "server", "Some description.")
        self.run_echo("tag", "add", "tests", "Some description.")
        self.run_echo("set", "server", "--tag", "tests", "Use EditMode.")
        out = self.run_echo("prompt", "--area", "server", "--tag", "tests").stdout
        self.assertTrue(out.endswith("# area: server\n\n## tag: tests\nUse EditMode.\n"), out)
        self.assertTrue(out.startswith("# any area\n"), out)
        for rule in ("A check judges the git toplevel",  # the catalog's rules: any area's common text
                     "echo failure (a skill, script, default or rule of echo failed)"):
            self.assertIn(rule, out)

    def test_cli_stats(self):
        self.run_echo("area", "add", "server", "Some description.")
        for t in ("tests", "dots", "perf"):
            self.run_echo("tag", "add", t, "Some description.")
        self.run_echo("set", "server", "--tag", "tests", "T")
        self.run_echo("set", "server", "--tag", "dots", "D")
        self.run_echo("prompt", "--area", "server", "--tag", "tests", "--tag", "perf")
        self.assertEqual(self.run_echo("stats").stdout,
                         "calls: 1\n"
                         "sections (hits ascending):\n  0  server/dots  never\n  1  *\n  1  server/tests\n"
                         "requested, no text:\n  1  server/perf\n")
        self.assertEqual(self.run_echo("stats", "--low", "0").stdout,
                         "calls: 1\n"
                         "sections (hits ascending):\n  0  server/dots  never\n"
                         "requested, no text:\n  1  server/perf\n")

    def test_cli_error_exit_code(self):
        r = self.run_echo("prompt", "--area", "nope", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr)

    def test_cli_validate_reports(self):
        self.run_echo("area", "add", "server", "Some description.")
        (self.root / "_echo/knowledge/a.md").write_text("server\nпривет\n", encoding="utf-8")
        r = self.run_echo("validate", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.md:2", r.stdout)

    def test_cli_hint_roundtrip(self):
        self.run_echo("area", "add", "server", "Some description.")
        self.run_echo("hint", "add", "--area", "server", "текст хинта")
        self.run_echo("request", "tag", "perf", "need perf notes")
        lines = self.run_echo("hint", "list").stdout.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("текст хинта", lines[0])
        hid = lines[0].split()[0]
        self.run_echo("hint", "resolve", hid, "rejected", "dup")
        self.assertEqual(len(self.run_echo("hint", "list").stdout.strip().splitlines()), 1)
        self.assertEqual(len(self.run_echo("hint", "list", "--all").stdout.strip().splitlines()), 2)

    def test_cli_reports_changes_and_truncation(self):
        self.run_echo("area", "add", "server", "Some description.")
        self.run_echo("tag", "add", "tests", "Some description.")
        self.assertEqual(self.run_echo("set", "server", "--tag", "tests", "X").stdout, "set server/tests\n")
        self.assertEqual(self.run_echo("set", "server", "C").stdout, "set server\n")
        self.run_echo("hint", "add", "--area", "server", "short")
        self.run_echo("hint", "add", "--area", "server", "long " * 40)
        short, long_ = self.run_echo("hint", "list").stdout.strip().splitlines()
        self.assertTrue(short.endswith("short"))
        self.assertTrue(long_.endswith("... (full text: _echo/hints/" + long_.split()[0] + ".json)"))
        hid = short.split()[0]
        self.assertEqual(self.run_echo("hint", "resolve", hid, "applied", "ok", check=False).returncode, 2)
        self.run_echo("set", "server", "C short", "--ref", hid)
        rec = json.loads((self.root / "_echo" / "hints" / f"{hid}.json").read_text(encoding="utf-8"))
        self.assertEqual((rec["status"], rec["resolution"]["comment"]), ("applied", "set server"))

    def test_cli_unset_new_remove(self):
        self.run_echo("area", "add", "server", "Some description.")
        self.run_echo("tag", "add", "tests", "Some description.")
        self.run_echo("new", "server", "--tag", "tests")
        self.run_echo("set", "server", "--tag", "tests", "X", "--ref", "r1")
        self.run_echo("unset", "server", "--tag", "tests")
        self.run_echo("tag", "remove", "tests")
        self.run_echo("area", "remove", "server")
        self.run_echo("build")


if __name__ == "__main__":
    unittest.main()
