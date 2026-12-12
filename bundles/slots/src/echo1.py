"""core:import of slots: the count (`slots`) and tags (`slot_tags`) of config.json. A slot echo 1 holds
(`<git-common-dir>/echo-slots/<n>.json`) refuses the import: its work would go on outside echo 2. The slot
worktrees stay where they are; echo 2 prepares each again on its first use (echo 1's `.ready` marks are not its)."""
from pathlib import Path


def take(api, payload: dict) -> dict:
    v1, state = Path(payload["v1"]), Path(payload["common"]) / "echo-slots"
    held = sorted(p.stem for p in state.glob("*.json"))
    if held:
        raise api.EchoError(f"echo 1 holds slots {', '.join(held)} ({state}): release them, then import")
    cfg = api.echo1_config(v1)
    settings = {}
    if "slots" in cfg:
        settings["count"] = cfg["slots"]
    if "slot_tags" in cfg:
        settings["tags"] = cfg["slot_tags"]
    return {"configure": {"slots": settings} if settings else {}, "took": ["config.json:slots", "config.json:slot_tags"]}
