"""tasks' core:import: echo 1's task database into the clone's store with ids kept. a live echo 1 runner or an unfinished run refuses."""
import io
import json
import runpy
import sqlite3
from contextlib import closing, redirect_stdout

from echo.testkit import TestCase, module

store_ = module("tasks.store")
TIERS = {t: {"agent": "claude", "model": "m"} for t in ("junior", "middle", "senior")}


def task_db(path, heartbeat="2026-01-01T00:00:00+00:00", ended="2026-01-01T00:00:00+00:00", *, echo1=True):
    """A pre-client tasks database. Echo 1 has no build columns and an unused segments table."""
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    # Create the legacy schema and rows in one transaction. Otherwise SQLite
    # flushes a separate rollback journal for each CREATE and ALTER.
    c.executescript("BEGIN;\n" + store_.SCHEMA)
    c.execute("ALTER TABLE runs DROP COLUMN request")
    if echo1:
        c.execute("ALTER TABLE chains DROP COLUMN build")
        c.execute("ALTER TABLE runs DROP COLUMN build")
        c.execute("CREATE TABLE segments (id INTEGER PRIMARY KEY, name TEXT)")
        c.execute("INSERT INTO segments (name) VALUES ('s')")
    t = "2026-01-01T00:00:00+00:00"
    for tid, type_, status in ((7, "task", "done"), (9, "task", "draft"), (12, "old-type", "open")):
        c.execute("INSERT INTO tasks (id, type, title, status, created, updated) VALUES (?,?,?,?,?,?)",
                  (tid, type_, f"t{tid}", status, t, t))
    c.executemany("INSERT INTO fields VALUES (?,?,?)", [(7, "tier", '"senior"'), (9, "agent", '"old"'),
                                                         (9, "model", '"old-model"'), (12, "fallback", '["other"]')])
    c.execute("INSERT INTO runs (id, task, started, ended, state, log) VALUES (3, 7, ?, ?, 'ok', 'C:/p/_echo/tasks/runs/3.log')",
              (t, ended))
    c.execute("INSERT INTO runner (id, pid, host, started, heartbeat, threads, stop) VALUES (1, 42, 'h', ?, ?, 8, 0)",
              (t, heartbeat))
    c.commit()
    c.close()


def repair_tasks(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE tasks SET type='tests-repair' WHERE id IN (7, 9)")
        db.executemany("INSERT INTO fields VALUES (?, 'work_tier', ?)",
                       [(7, '"middle"'), (9, '"senior"'), (12, '"custom"')])


class Echo1Test(TestCase):
    tags = ("cpu-low", "disk-low")

    def project_with(self, **db):
        p = self.project(units=["tasks"], local={"requires": {"tasks": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps({"tiers": TIERS, "type_agents": {"task": "senior"}})})
        task_db(v1 / "tasks" / "tasks.db", **db)
        return p, v1

    def test_tasks_runs_and_settings_come_over_with_their_ids(self):
        p, v1 = self.project_with()
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("tasks 3", r.stdout)
        self.assertIn("1 rows of echo 1's unused table segments not carried", r.stdout)
        self.assertIn("type old-type: 1 tasks (1 not finished), no unit gives it here", r.stdout)
        self.assertNotIn("not carried: tasks", r.stdout)
        self.assertIn("not carried: config.json", r.stdout)
        self.assertNotIn("tasks", p.local_doc().get("configure", {}))
        c = sqlite3.connect(p.root / ".git" / "echo" / "data" / "tasks" / "tasks" / "tasks.db")
        self.assertEqual(c.execute("SELECT id, status FROM tasks ORDER BY id").fetchall(),
                         [(7, "done"), (9, "draft"), (12, "open")])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM runner").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM fields").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM log WHERE event='field_removed'").fetchone()[0], 4)
        self.assertEqual(c.execute("SELECT id, build FROM runs").fetchall(), [(3, None)])
        c.close()
        self.assertEqual(p.run("tasks", "show", "9").returncode, 0)

    def test_import_names_unfinished_repairs_that_need_work_tags(self):
        p, v1 = self.project_with()
        repair_tasks(v1 / "tasks" / "tasks.db")
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('tests-repair #9 had work_tier="senior"', r.stdout)
        self.assertIn("work_model_tag", r.stdout)
        self.assertIn("work_agent_tags", r.stdout)
        self.assertNotIn("tests-repair #7", r.stdout)

    def test_format_one_archives_selectors_before_export_and_import(self):
        p = self.project(units=["tasks"])
        api = p.api("tasks")
        path = api.store("tasks").path
        task_db(path / "tasks.db", echo1=False)
        migration = runpy.run_path(str(api.unit.resource("migrate/tasks/1.py")))
        repair_tasks(path / "tasks.db")
        out = io.StringIO()
        with redirect_stdout(out):
            migration["up"](path)
        self.assertIn('tests-repair #9 had work_tier="senior"', out.getvalue())
        self.assertNotIn("tests-repair #7", out.getvalue())
        with store_.Store(api) as store:
            fresh = store.add("new", fields={"model_tag": "high", "agent_tags": ["local"]})
            records = store.export()
            restored = store.import_(records)
            self.assertEqual(store.get(restored[7])["status"], "done")
            self.assertEqual(store.get(restored[fresh])["fields"], store.get(fresh)["fields"])
            for tid, keys in [(7, {"tier": "senior", "work_tier": "middle"}),
                              (9, {"agent": "old", "model": "old-model", "work_tier": "senior"}),
                              (12, {"fallback": ["other"]})]:
                fields = {"work_tier": "custom"} if tid == 12 else {}
                self.assertEqual(store.get(restored[tid])["fields"], fields)
                history = {e["key"]: e["value"] for e in store.log(restored[tid]) if e["event"] == "field_removed"}
                self.assertEqual(history, keys)
            self.assertIsNone(store.db.execute("SELECT request FROM runs WHERE id=3").fetchone()[0])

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
