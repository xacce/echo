"""core:import of versions: the scheme of the project's versions (`versioning.scheme` of config.json). echo 1's
`versioning.bump` (a script run on a new version) is not carried: in echo 2 the project's unit contributes it to
versions:new-version."""
from pathlib import Path


def take(api, payload: dict) -> dict:
    cfg = api.echo1_config(Path(payload["v1"])).get("versioning") or {}
    if not isinstance(cfg, dict) or set(cfg) - {"scheme", "bump"}:
        raise api.EchoError(f"config.json: versioning is {{\"scheme\", \"bump\"}}, not {cfg!r}")
    notes = [f"versioning.bump ({cfg['bump']}) not carried: contribute it to versions:new-version"] \
        if cfg.get("bump") else []
    return {"configure": {"versions": {"scheme": cfg["scheme"]}} if "scheme" in cfg else {},
            "took": ["config.json:versioning"], "notes": notes}
