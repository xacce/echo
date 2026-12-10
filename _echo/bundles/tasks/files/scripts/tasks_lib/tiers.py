"""Model tiers: `"tiers"` in _echo/config.json names the agent and model of each tier. A task carries a tier (the
field `tier`) or a direct agent and model (the fields `agent` and `model`), never a mix of the two; the runner
resolves a tier to its agent and model when it starts the task. A task type that brings its own model (`"own_model"`
in tasks.d) needs neither."""
import json
from pathlib import Path

from .store import TaskError

TIERS = ("junior", "middle", "senior")
NEEDS = ("a task needs a model: give --tier junior|middle|senior, or a direct agent and model "
         "(--field agent=... --field model=...)")


def config(root: Path) -> dict:
    p = Path(root) / "_echo" / "config.json"
    return json.loads(p.read_text(encoding="utf-8-sig")) if p.exists() else {}


def example(cfg: dict) -> str:
    """The tiers block to add: junior stays the cheap claude haiku (it filters the findings and compresses
    knowledge), middle and senior take the old `runner.agent`/`runner.model` (read before tiers existed) when the
    project has them, else claude sonnet and opus."""
    run = cfg.get("runner") if isinstance(cfg.get("runner"), dict) else {}
    old = (run["agent"], run["model"]) if run.get("agent") and run.get("model") else None
    pairs = {"junior": ("claude", "haiku"), "middle": old or ("claude", "sonnet"),
             "senior": old or ("claude", "opus")}
    return json.dumps({"tiers": {t: {"agent": a, "model": m} for t, (a, m) in pairs.items()}})


def load(root: Path) -> dict[str, dict]:
    """{tier: {"agent", "model"}} from `"tiers"` in the project's _echo/config.json; a clear error when a tier is
    missing or has no agent or model."""
    cfg = config(root)
    p = Path(root) / "_echo" / "config.json"
    tiers = cfg.get("tiers")
    run = cfg.get("runner") if isinstance(cfg.get("runner"), dict) else {}
    left = " (`runner.agent` and `runner.model` are not read any more: this block is built from them)" \
        if run.get("agent") or run.get("model") else ""
    why = " `junior` filters the findings and compresses knowledge unless those name their own model: keep it cheap."
    if not isinstance(tiers, dict):
        raise TaskError(f"{p} defines no model tiers. Add, for example, {example(cfg)}{left}.{why}")
    for name in TIERS:
        t = tiers.get(name)
        if not isinstance(t, dict) or not t.get("agent") or not t.get("model"):
            raise TaskError(f"{p}: tier {name!r} is missing or has no agent and model. Each of "
                            f"{', '.join(TIERS)} needs {{\"agent\": ..., \"model\": ...}}, for example {example(cfg)}.{why}")
    return {name: {"agent": str(tiers[name]["agent"]), "model": str(tiers[name]["model"])} for name in TIERS}


def resolve(root: Path, tier: str) -> dict:
    """The agent and model of a tier: {"agent", "model"}."""
    if tier not in TIERS:
        raise TaskError(f"unknown tier {tier!r}: one of {', '.join(TIERS)}")
    return load(root)[tier]


def pair(source: dict) -> tuple[str, str] | None:
    """The agent and model a field set (a task's fields, a `prepare` answer) names: both, or none; one alone is an
    error, because a model belongs to its agent."""
    agent, model = source.get("agent"), source.get("model")
    if agent and model:
        return str(agent), str(model)
    if agent or model:
        raise TaskError(f"names only {'an agent' if agent else 'a model'}: give the agent and the model together, "
                        "or a tier")
    return None


def fallbacks(fields: dict) -> list[dict]:
    """The task's fallback agents as [{"agent", "model", "effort"}]; each names its own agent and model
    ("agent:model" or {"agent", "model"}): a model of another agent would not run."""
    entries = fields.get("fallback") or []
    if not isinstance(entries, list):
        raise TaskError(f"fallback {entries!r}: a list of \"agent:model\" entries, or none")
    out = []
    for raw in entries:
        fb = raw
        if isinstance(raw, str):
            agent, _, model = raw.partition(":")
            fb = {"agent": agent, "model": model}
        if not isinstance(fb, dict) or not fb.get("agent") or not fb.get("model"):
            raise TaskError(f"fallback {raw!r}: name the agent and its model, \"agent:model\"")
        out.append({"agent": str(fb["agent"]), "model": str(fb["model"]), "effort": fb.get("effort")})
    return out


def assigned_model(root: Path, fields: dict) -> str | None:
    """The model the task runs with: its direct pair's, else its tier's; None when it names neither (or the config
    cannot give one)."""
    try:
        given = pair(fields)
        if given:
            return given[1]
        tier = fields.get("tier")
        return resolve(root, str(tier))["model"] if tier else None
    except TaskError:
        return None


def check_given(root: Path, fields: dict, own: bool = False) -> None:
    """A task made for an agent names its model: a tier (which the config defines) or a direct agent and model, not
    both. `own`: its type brings its own model, so it names none; its fallbacks are still checked."""
    fallbacks(fields)
    if own:
        return
    tier = fields.get("tier")
    try:
        given = pair(fields)
    except TaskError as e:
        raise TaskError(f"a task {e}") from None
    if tier is not None and given:
        raise TaskError("a tier and a direct agent and model together: the tier gives the pair, or the task does")
    if tier is not None:
        resolve(root, str(tier))
    elif not given:
        raise TaskError(NEEDS)
