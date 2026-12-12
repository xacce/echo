"""core:import of compress: echo 1's `compress` of config.json (an agent and model for its tasks, instead of the tier
junior) becomes tasks' type agents of `compress` and `keys`. echo 1's compress and keys tasks not finished yet are
dropped (tasks' database, imported before: compress requires tasks): their commands and paths are echo 1's, and
what they would do comes again by itself (a knowledge change queues its compression, `catalog keys` the keys)."""
from pathlib import Path

from echo_ext.tasks.store import GONE, Store

TYPES = ("compress", "keys")


def take(api, payload: dict) -> dict:
    v1 = Path(payload["v1"])
    cfg = api.echo1_config(v1).get("compress") or {}
    if not isinstance(cfg, dict) or set(cfg) - {"agent", "model", "effort"} or bool(cfg.get("agent")) != bool(
            cfg.get("model")):
        raise api.EchoError(f"config.json: compress is {{\"agent\", \"model\"[, \"effort\"]}}, not {cfg!r}")
    agent = {k: cfg[k] for k in ("agent", "model", "effort") if cfg.get(k)}
    with Store(api, scoped=False) as store:
        marks = ",".join("?" * len(GONE))
        dropped = [r[0] for r in store.db.execute(
            f"SELECT id FROM tasks WHERE type IN (?, ?) AND status NOT IN ({marks}) ORDER BY id", (*TYPES, *GONE))]
        for tid in dropped:
            store.move(tid, "dropped", reason="an echo 1 compress task, dropped by the import into echo 2")
    notes = [f"compress and keys tasks of echo 1 not finished, dropped: {', '.join(map(str, dropped))}"] if dropped else []
    return {"configure": {"tasks": {"type_agents": {t: agent for t in TYPES}}} if agent else {},
            "took": ["config.json:compress"], "notes": notes}
