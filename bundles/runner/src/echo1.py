"""core:import of runner: echo 1's run logs (`tasks/runs/`, `tasks/runner.out`) into the clone's store `logs`, the
runs' log paths (tasks' database, imported before: runner requires tasks) pointed there, and the settings of
`runner` in config.json. echo 1 read the tiers' agents from `runner.agent` / `runner.model` once: tasks' tiers hold
them now, they are not carried."""
import shutil
from pathlib import Path

from echo_ext.tasks.store import Store

OLD = ("agent", "model")


def take(api, payload: dict) -> dict:
    v1 = Path(payload["v1"])
    cfg = api.echo1_config(v1).get("runner") or {}
    if not isinstance(cfg, dict):
        raise api.EchoError(f"config.json: runner is an object, not {cfg!r}")
    known = set(api.of("runner").settings)
    unknown = sorted(set(cfg) - known - set(OLD))
    if unknown:
        raise api.EchoError(f"config.json: runner.{', runner.'.join(unknown)}: no such setting of echo 2's runner")
    logs = api.store("logs").path
    n = 0
    for p in sorted((v1 / "tasks" / "runs").glob("*")):
        if p.is_file():
            shutil.copy2(p, logs / p.name)
            n += 1
    if (v1 / "tasks" / "runner.out").is_file():
        shutil.copy2(v1 / "tasks" / "runner.out", logs / "runner.out")
    moved = 0
    with Store(api, scoped=False) as store, store.db:
        for rid, log in store.db.execute("SELECT id, log FROM runs WHERE log IS NOT NULL").fetchall():
            name = Path(log.replace("\\", "/")).name
            if (logs / name).is_file():
                store.db.execute("UPDATE runs SET log = ? WHERE id = ?", (str(logs / name), rid))
                moved += 1
    notes = [f"{n} run log files, {moved} runs' logs pointed at them"]
    notes += [f"runner.{k} not carried: tasks' tiers name the agents" for k in OLD if k in cfg]
    return {"configure": {"runner": {k: v for k, v in cfg.items() if k not in OLD}} if set(cfg) - set(OLD) else {},
            "took": ["tasks/runs", "tasks/runner.out", "config.json:runner"], "notes": notes}
