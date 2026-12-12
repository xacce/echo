"""runner's core:import: echo 1's run logs into the store `logs`, the runs pointed at them, its settings."""
import json
import sqlite3
from pathlib import Path

from echo.testkit import TestCase, module

store_ = module("tasks.store")


class Echo1Test(TestCase):
    def test_logs_and_settings_come_over_and_the_runs_find_their_logs(self):
        p = self.project(units=["runner"], local={"requires": {"runner": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps({"runner": {"threads": 2, "agent": "claude", "model": "m"}}),
                      "tasks/runs/3.log": "the run\n", "tasks/runs/3.prompt.md": "prompt\n",
                      "tasks/runner.out": "out\n"})
        c = sqlite3.connect(v1 / "tasks" / "tasks.db")
        c.executescript(store_.SCHEMA)
        t = "2026-01-01T00:00:00+00:00"
        c.execute("INSERT INTO tasks (id, type, title, status, created, updated) VALUES (7, 'task', 't', 'done', ?, ?)",
                  (t, t))
        c.execute("INSERT INTO runs (id, task, started, ended, state, log) VALUES (3, 7, ?, ?, 'ok', ?)",
                  (t, t, r"C:\old\_echo\tasks\runs\3.log"))
        c.commit()
        c.close()
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("runner.agent not carried", r.stdout)
        self.assertNotIn("not carried: tasks/", r.stdout)
        self.assertEqual(p.local_doc()["configure"]["runner"], {"threads": 2})
        logs = p.root / ".git" / "echo" / "data" / "runner" / "logs"
        self.assertEqual(sorted(x.name for x in logs.iterdir() if not x.name.startswith(".")),
                         ["3.log", "3.prompt.md", "runner.out"])
        c = sqlite3.connect(p.root / ".git" / "echo" / "data" / "tasks" / "tasks" / "tasks.db")
        log = c.execute("SELECT log FROM runs WHERE id = 3").fetchone()[0]
        c.close()
        self.assertEqual(Path(log).read_text(encoding="utf-8"), "the run\n")
