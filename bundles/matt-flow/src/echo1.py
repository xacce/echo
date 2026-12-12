"""core:import of matt-flow: `mattflow` of echo 1's config.json into matt-flow's settings. A `merge.regenerate`
path under `_echo/` is echo 1's installed copy of itself: echo 2 keeps no generated files in the project, so such
paths are dropped, and the whole regenerate with them when none is left (its commands rebuilt that copy)."""
from pathlib import Path

KEYS = ("findings_agent", "findings_model", "budget", "budget_pick", "budget_end", "budget_release", "budget_refresh",
        "release_parallel", "draft_pause_hours", "merge_retry_seconds", "merge")


def take(api, payload: dict) -> dict:
    cfg = api.echo1_config(Path(payload["v1"])).get("mattflow")
    if cfg is None:
        return {}
    if not isinstance(cfg, dict) or set(cfg) - set(KEYS):
        raise api.EchoError(f"config.json: mattflow has {sorted(set(cfg) - set(KEYS)) if isinstance(cfg, dict) else cfg!r}"
                            f": not one of {', '.join(KEYS)}")
    cfg, notes = dict(cfg), []
    regen = (cfg.get("merge") or {}).get("regenerate")
    if regen:
        own = [p for p in regen.get("paths", []) if p.replace("\\", "/").startswith("_echo/")]
        kept = [p for p in regen.get("paths", []) if p not in own]
        merge = dict(cfg["merge"])
        if kept:
            merge["regenerate"] = {**regen, "paths": kept}
        else:
            merge.pop("regenerate")
        cfg["merge"] = merge
        if own:
            notes.append(f"mattflow.merge.regenerate: {len(own)} path(s) of echo 1's own copy under _echo/ dropped"
                         + ("" if kept else ", and its commands with them"))
    return {"configure": {"matt-flow": cfg}, "took": ["config.json:mattflow"], "notes": notes}
