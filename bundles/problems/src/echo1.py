"""core:import of problems: echo 1's records (`problems/problems.db`, same schema) into the clone's store, and the
repository the records go to (`problems.echo_repo` of config.json)."""
from pathlib import Path

from .problems import db


def take(api, payload: dict) -> dict:
    v1 = Path(payload["v1"])
    with db(api) as c:
        n = api.echo1_tables(v1 / "problems" / "problems.db", c)
    cfg = api.echo1_config(v1).get("problems") or {}
    if not isinstance(cfg, dict) or set(cfg) - {"echo_repo"}:
        raise api.EchoError(f"config.json: problems is {{\"echo_repo\": ...}}, not {cfg!r}")
    return {"configure": {"problems": cfg} if cfg else {}, "took": ["problems", "config.json:problems"],
            "notes": [f"{n['problems']} problems"] if n.get("problems") else []}
