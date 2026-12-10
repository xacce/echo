"""Model tiers: `"tiers"` in _echo/config.json names the agent and model of each tier. A task carries a tier (the
field `tier`) or a direct agent and model (the fields `agent` and `model`); the runner resolves a tier to its agent
and model when it starts the task."""
import json
from pathlib import Path

from .store import TaskError

TIERS = ("junior", "middle", "senior")


def load(root: Path) -> dict[str, dict]:
    """{tier: {"agent", "model"}} from `"tiers"` in the project's _echo/config.json; a clear error when a tier is
    missing or has no agent or model."""
    p = Path(root) / "_echo" / "config.json"
    tiers = json.loads(p.read_text(encoding="utf-8-sig")).get("tiers") if p.exists() else None
    example = '"tiers": {"junior": {"agent": "claude", "model": "haiku"}, "middle": {"agent": "claude", "model": ' \
              '"sonnet"}, "senior": {"agent": "claude", "model": "opus"}}'
    if not isinstance(tiers, dict):
        raise TaskError(f"{p} defines no model tiers. Add, for example, {example}")
    for name in TIERS:
        t = tiers.get(name)
        if not isinstance(t, dict) or not t.get("agent") or not t.get("model"):
            raise TaskError(f"{p}: tier {name!r} is missing or has no agent and model. Each of "
                            f"{', '.join(TIERS)} needs {{\"agent\": ..., \"model\": ...}}, for example {example}")
    return {name: {"agent": str(tiers[name]["agent"]), "model": str(tiers[name]["model"])} for name in TIERS}


def resolve(root: Path, tier: str) -> dict:
    """The agent and model of a tier: {"agent", "model"}."""
    if tier not in TIERS:
        raise TaskError(f"unknown tier {tier!r}: one of {', '.join(TIERS)}")
    return load(root)[tier]


def check_given(root: Path, fields: dict) -> None:
    """A task made for an agent names its model: a tier (which the config defines) or a direct agent and model."""
    tier = fields.get("tier")
    if tier is not None:
        resolve(root, str(tier))
    elif not (fields.get("agent") and fields.get("model")):
        raise TaskError("a task needs a model: give --tier junior|middle|senior, or a direct agent and model "
                        "(--field agent=... --field model=...)")
