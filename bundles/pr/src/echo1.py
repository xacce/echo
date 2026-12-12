"""core:import of pr: the dev and staging branches (`branches` of config.json) and the gh account (`pr.gh_user`)."""
from pathlib import Path


def take(api, payload: dict) -> dict:
    cfg = api.echo1_config(Path(payload["v1"]))
    branches, pr = cfg.get("branches") or {}, cfg.get("pr") or {}
    if not isinstance(branches, dict) or set(branches) - {"dev", "staging"}:
        raise api.EchoError(f"config.json: branches is {{\"dev\", \"staging\"}}, not {branches!r}")
    if not isinstance(pr, dict) or set(pr) - {"gh_user"}:
        raise api.EchoError(f"config.json: pr is {{\"gh_user\"}}, not {pr!r}")
    settings = {**branches, **pr}
    return {"configure": {"pr": settings} if settings else {}, "took": ["config.json:branches", "config.json:pr"]}
