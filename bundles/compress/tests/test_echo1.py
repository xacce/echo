"""compress' core:import: its agent becomes tasks' type agents of compress and keys; echo 1's unfinished compress
tasks are dropped."""
import json
import sqlite3

from echo.testkit import TestCase, module

store_ = module("tasks.store")


class Echo1Test(TestCase):
    def test_the_agent_moves_to_tasks_and_old_compress_tasks_are_dropped(self):
        p = self.project(units=["compress"], local={"requires": {"compress": ">=1"}})
        agent = {"agent": "claude", "model": "haiku"}
        v1 = p.echo1({"config.json": json.dumps({"compress": agent}), "tasks/runs/.keep": ""})
        c = sqlite3.connect(v1 / "tasks" / "tasks.db")
        c.executescript(store_.SCHEMA)
        t = "2026-01-01T00:00:00+00:00"
        for tid, type_, status in ((1, "compress", "open"), (2, "keys", "done"), (3, "task", "open")):
            c.execute("INSERT INTO tasks (id, type, title, status, created, updated) VALUES (?,?,?,?,?,?)",
                      (tid, type_, "t", status, t, t))
        c.commit()
        c.close()
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("not finished, dropped: 1", r.stdout)
        self.assertEqual(p.local_doc()["configure"]["tasks"], {"type_agents": {"compress": agent, "keys": agent}})
        c = sqlite3.connect(p.root / ".git" / "echo" / "data" / "tasks" / "tasks" / "tasks.db")
        self.assertEqual(c.execute("SELECT id, status FROM tasks ORDER BY id").fetchall(),
                         [(1, "dropped"), (2, "done"), (3, "open")])
        c.close()
