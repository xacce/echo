"""core:import of slots: the count (`slots`) and tags (`slot_tags`) of config.json. A slot echo 1 holds
(`<git-common-dir>/echo-slots/<n>.json`) refuses the import: its work would go on outside echo 2. The slot
worktrees stay where they are; echo 2 prepares each again on its first use (echo 1's `.ready` marks are not its).
What echo 1 left untracked in a slot's `_echo/` (its installed bundles, base.json, caches) goes: on the echo 2 branch
a task gets, it would be an uncommitted change, and the slot would refuse every task."""
from pathlib import Path

from . import state


def take(api, payload: dict) -> dict:
    v1, v1_state = Path(payload["v1"]), Path(payload["common"]) / "echo-slots"
    held = sorted(p.stem for p in v1_state.glob("*.json"))
    if held:
        raise api.EchoError(f"echo 1 holds slots {', '.join(held)} ({v1_state}): release them, then import")
    cfg = api.echo1_config(v1)
    settings = {}
    if "slots" in cfg:
        settings["count"] = cfg["slots"]
    if "slot_tags" in cfg:
        settings["tags"] = cfg["slot_tags"]
    notes = []
    _, slots = state.layout(api)
    for line in api.git("worktree", "list", "--porcelain").splitlines():
        wt = Path(line.split(" ", 1)[1]) if line.startswith("worktree ") else None
        if wt is not None and wt.parent.resolve() == slots.resolve() and (wt / "_echo").is_dir():
            if api.git("clean", "-n", "-d", "-x", "--", "_echo", cwd=wt):
                api.git("clean", "-q", "-f", "-d", "-x", "--", "_echo", cwd=wt)
                notes.append(f"slot {wt.name}: echo 1's untracked _echo/ files out")
    return {"configure": {"slots": settings} if settings else {}, "took": ["config.json:slots", "config.json:slot_tags"],
            "notes": notes}
