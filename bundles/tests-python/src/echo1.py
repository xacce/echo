"""core:import of tests-python: `tests-python.json` of echo 1 (dirs, isolate, jobs) into its settings."""
import json
from pathlib import Path

KEYS = ("dirs", "isolate", "jobs")


def take(api, payload: dict) -> dict:
    p = Path(payload["v1"]) / "tests-python.json"
    if not p.is_file():
        return {}
    try:
        cfg = json.loads(p.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise api.EchoError(f"{p}: {e}")
    if not isinstance(cfg, dict) or set(cfg) - set(KEYS):
        raise api.EchoError(f"{p}: {{{', '.join(KEYS)}}}, not {cfg!r}")
    return {"configure": {"tests-python": cfg} if cfg else {}, "took": ["tests-python.json"]}
