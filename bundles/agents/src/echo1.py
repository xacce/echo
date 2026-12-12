"""core:import of agents: the project's own agent skills of echo 1 (`claude-skills/<name>/`, those no bundle installed
and no unit of this set gives) go into the local unit's `skills/`."""
from pathlib import Path


def take(api, payload: dict) -> dict:
    v1, files = Path(payload["v1"]), payload["installed"]["files"]
    local = api.project.root / "_echo" / "local" / "skills"
    given = {fid.split("/", 2)[1] for fid, _ in api.point("agents:skills").files()}
    carried = set()
    for p in sorted((v1 / "claude-skills").rglob("*")):
        rel = p.relative_to(v1).as_posix()
        if not p.is_file() or rel in files or "__pycache__" in p.parts:
            continue
        name = rel.split("/")[1]
        if name in given:  # a unit gives a skill of that name: core lists the project's files of it as not carried
            continue
        dst = local / Path(rel).relative_to("claude-skills")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(p.read_bytes())
        carried.add(name)
    return {"took": [f"claude-skills/{n}" for n in sorted(carried)],
            "notes": [f"{len(carried)} project skills into _echo/local/skills/"] if carried else []}
