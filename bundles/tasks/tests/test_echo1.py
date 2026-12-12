"""tasks' core:import: echo 1's task database into the clone's store with ids kept, its tiers and type agents into
the settings; a live echo 1 runner or an unfinished run refuses."""
import json
import sqlite3

from echo.testkit import TestCase, module

store_ = module("tasks.store")
TIERS = {t: {"agent": "claude", "model": "m"} for t in ("junior", "middle", "senior")}


def echo1_db(path, heartbeat="2026-01-01T00:00:00+00:00", ended="2026-01-01T00:00:00+00:00"):
    """A task database as echo 1 left it: no build columns, its unused segments table."""
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript(store_.SCHEMA)
    c.execute("ALTER TABLE chains DROP COLUMN build")
    c.execute("ALTER TABLE runs DROP COLUMN build")
    c.execute("CREATE TABLE segments (id INTEGER PRIMARY KEY, name TEXT)")
    c.execute("INSERT INTO segments (name) VALUES ('s')")
    t = "2026-01-01T00:00:00+00:00"
    for tid, type_, status in ((7, "task", "done"), (9, "task", "draft"), (12, "old-type", "open")):
        c.execute("INSERT INTO tasks (id, type, title, status, created, updated) VALUES (?,?,?,?,?,?)",
                  (tid, type_, f"t{tid}", status, t, t))
    c.execute("INSERT INTO runs (id, task, started, ended, state, log) VALUES (3, 7, ?, ?, 'ok', 'C:/p/_echo/tasks/runs/3.log')",
              (t, ended))
    c.execute("INSERT INTO runner (id, pid, host, started, heartbeat, threads, stop) VALUES (1, 42, 'h', ?, ?, 8, 0)",
              (t, heartbeat))
    c.commit()
    c.close()


class Echo1Test(TestCase):
    def project_with(self, **db):
        p = self.project(units=["tasks"], local={"requires": {"tasks": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps({"tiers": TIERS, "type_agents": {"task": "senior"}})})
        echo1_db(v1 / "tasks" / "tasks.db", **db)
        return p, v1

    def test_tasks_runs_and_settings_come_over_with_their_ids(self):
        p, v1 = self.project_with()
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("tasks 3", r.stdout)
        self.assertIn("1 rows of echo 1's unused table segments not carried", r.stdout)
        self.assertIn("type old-type: 1 tasks (1 not finished), no unit gives it here", r.stdout)
        self.assertNotIn("not carried: tasks", r.stdout)
        self.assertNotIn("not carried: config.json", r.stdout)
        self.assertEqual(p.local_doc()["configure"]["tasks"], {"tiers": TIERS, "type_agents": {"task": "senior"}})
        c = sqlite3.connect(p.root / ".git" / "echo" / "data" / "tasks" / "tasks" / "tasks.db")
        self.assertEqual(c.execute("SELECT id, status FROM tasks ORDER BY id").fetchall(),
                         [(7, "done"), (9, "draft"), (12, "open")])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM runner").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT id, build FROM runs").fetchall(), [(3, None)])
        c.close()
        self.assertEqual(p.run("tasks", "show", "9").returncode, 0)

    def test_a_live_runner_refuses(self):
        p, v1 = self.project_with(heartbeat=store_.now())
        r = p.run("import", str(v1))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("echo 1's runner is running (pid 42 on h)", r.stderr)
        self.assertFalse((p.root / ".git" / "echo" / "data" / "tasks").exists())

    def test_an_unfinished_run_refuses(self):
        p, v1 = self.project_with(ended=None)
        r = p.run("import", str(v1))
        self.assertIn("echo 1 has 1 unfinished runs", r.stderr)
