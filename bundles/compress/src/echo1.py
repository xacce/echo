"""core:import of compress: echo 1's compress and keys tasks not finished yet are
dropped (tasks' database, imported before: compress requires tasks): their commands and paths are echo 1's, and
what they would do comes again by itself (a knowledge change queues its compression, `catalog keys` the keys)."""

from echo_ext.tasks.store import GONE, Store

TYPES = ("compress", "keys")


def take(api, payload: dict) -> dict:
    with Store(api, scoped=False) as store:
        marks = ",".join("?" * len(GONE))
        dropped = [r[0] for r in store.db.execute(
            f"SELECT id FROM tasks WHERE type IN (?, ?) AND status NOT IN ({marks}) ORDER BY id", (*TYPES, *GONE))]
        for tid in dropped:
            store.move(tid, "dropped", reason="an echo 1 compress task, dropped by the import into echo 2")
    notes = [f"compress and keys tasks of echo 1 not finished, dropped: {', '.join(map(str, dropped))}"] if dropped else []
    return {"configure": {}, "notes": notes}
