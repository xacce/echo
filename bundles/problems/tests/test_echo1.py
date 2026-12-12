"""problems' core:import: echo 1's records into the clone's store, ids kept; the repository they go to."""
import json
import sqlite3

from echo.testkit import TestCase, module

problems = module("problems.problems")


class Echo1Test(TestCase):
    def test_records_and_the_repository_come_over(self):
        p = self.project(units=["problems"], local={"requires": {"problems": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps({"problems": {"echo_repo": "o/r"}}), "problems/.keep": ""})
        c = sqlite3.connect(v1 / "problems" / "problems.db")
        c.executescript(problems.SCHEMA)
        c.execute("INSERT INTO problems (id, time, source, text) VALUES (5, 't', 'runner', 'died')")
        c.commit()
        c.close()
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["problems"], {"echo_repo": "o/r"})
        rows = json.loads(p.run("problems", "list", "--json").stdout)
        self.assertEqual([(x["id"], x["text"]) for x in rows], [(5, "died")])
