"""file-limits' core:import (echo1_limit, the other limits' too): the limit of echo 1's trigger line."""
from echo.testkit import TestCase


class Echo1Test(TestCase):
    def test_a_changed_limit_comes_over_and_the_line_is_taken(self):
        p = self.project(units=["file-limits"], local={"requires": {"file-limits": ">=1"}})
        v1 = p.echo1({"triggers.txt": "git:pre-commit checks/max_file_lines.py 600 --ext .cs,.PY\n"
                                      "git:pre-commit checks/mine.py\n"})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["file-limits"], {"max_lines": 600, "extensions": [".cs", ".py"]})
        self.assertNotIn("max_file_lines", r.stdout)
        self.assertIn("not carried: triggers.txt: git:pre-commit checks/mine.py", r.stdout)

    def test_the_default_limit_sets_nothing_and_a_foreign_argument_refuses(self):
        p = self.project(units=["file-limits"], local={"requires": {"file-limits": ">=1"}})
        r = p.run("import", str(p.echo1({"triggers.txt": "git:pre-commit checks/max_file_lines.py 800\n"})))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("configure", p.local_doc())
        q = self.project(units=["file-limits"], local={"requires": {"file-limits": ">=1"}})
        r = q.run("import", str(q.echo1({"triggers.txt": "git:pre-commit checks/max_file_lines.py 800 --fast\n"})))
        self.assertIn("--fast is not an argument", r.stderr)
