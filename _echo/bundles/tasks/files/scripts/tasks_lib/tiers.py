"""Model tiers: `"tiers"` in _echo/config.json names the agent and model of each tier. A task carries a tier (the
field `tier`) or a direct agent and model (the fields `agent` and `model`), never a mix of the two; the runner
resolves a tier to its agent and model when it starts the task. A task type that brings its own model (`"own_model"`
in tasks.d) needs neither.
A tier may name its `effort` too. `"type_agents"` in the config gives a task type its own agent, model and effort
(`{"owner-check": {"agent": "codex", "model": "gpt-6.2-astra", "effort": "medium"}}`) or a tier (`"senior"`): the
runner takes it over the task's tier, below the task's own agent and model."""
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
    """The tiers block to add: the old `runner.agent` and `runner.model` (read before tiers existed) for every tier
    when the project has them, else claude haiku, sonnet and opus."""
    run = cfg.get("runner") if isinstance(cfg.get("runner"), dict) else {}
    if run.get("agent") and run.get("model"):
        pairs = {t: (run["agent"], run["model"]) for t in TIERS}
    else:
        pairs = {"junior": ("claude", "haiku"), "middle": ("claude", "sonnet"), "senior": ("claude", "opus")}
    return json.dumps({"tiers": {t: {"agent": a, "model": m} for t, (a, m) in pairs.items()}})


def agent_of(spec: dict) -> dict:
    """{"agent", "model"} of a config entry, with its "effort" when it names one."""
    out = {"agent": str(spec["agent"]), "model": str(spec["model"])}
    return out | ({"effort": str(spec["effort"])} if spec.get("effort") else {})


def type_agents(root: Path, tiers: dict[str, dict]) -> dict[str, dict]:
    """{type: {"agent", "model"[, "effort"]}} from `"type_agents"` in the config; an entry that is a tier's name
    takes that tier's. A clear error when an entry names neither a tier nor an agent and a model."""
    raw = config(root).get("type_agents") or {}
    p = Path(root) / "_echo" / "config.json"
    if not isinstance(raw, dict):
        raise TaskError(f'{p}: "type_agents" is {{type: {{"agent", "model", "effort"}} or a tier}}')
    out = {}
    for name, spec in raw.items():
        if isinstance(spec, str) and spec in tiers:
            out[name] = tiers[spec]
        elif isinstance(spec, dict) and spec.get("agent") and spec.get("model"):
            out[name] = agent_of(spec)
        else:
            raise TaskError(f'{p}: "type_agents" {name!r} names neither a tier ({", ".join(TIERS)}) nor an agent and '
                            'a model: {"agent": ..., "model": ..., "effort": ...}')
    return out


def load(root: Path) -> dict[str, dict]:
    """{tier: {"agent", "model"[, "effort"]}} from `"tiers"` in the project's _echo/config.json; a clear error when a
    tier is missing or has no agent or model, or `"type_agents"` is wrong."""
    cfg = config(root)
    p = Path(root) / "_echo" / "config.json"
    tiers = cfg.get("tiers")
    left = " (`runner.agent` and `runner.model` are not read any more: this block is built from them)" \
        if isinstance(cfg.get("runner"), dict) and cfg["runner"].get("agent") else ""
    if not isinstance(tiers, dict):
        raise TaskError(f"{p} defines no model tiers. Add, for example, {example(cfg)}{left}")
    for name in TIERS:
        t = tiers.get(name)
        if not isinstance(t, dict) or not t.get("agent") or not t.get("model"):
            raise TaskError(f"{p}: tier {name!r} is missing or has no agent and model. Each of "
                            f"{', '.join(TIERS)} needs {{\"agent\": ..., \"model\": ...}}, for example {example(cfg)}")
    out = {name: agent_of(tiers[name]) for name in TIERS}
    type_agents(root, out)
    return out


def for_type(root: Path, ttype: str) -> dict | None:
    """The agent the config gives a task type (`"type_agents"`), or None."""
    return type_agents(root, load(root)).get(ttype)


def resolve(root: Path, tier: str) -> dict:
    """The agent and model of a tier: {"agent", "model"[, "effort"]}."""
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
    out = []
    for fb in fields.get("fallback") or []:
        if isinstance(fb, str):
            agent, _, model = fb.partition(":")
            fb = {"agent": agent, "model": model}
        if not isinstance(fb, dict) or not fb.get("agent") or not fb.get("model"):
            raise TaskError(f"fallback {fb!r}: name the agent and its model, \"agent:model\"")
        out.append({"agent": str(fb["agent"]), "model": str(fb["model"]), "effort": fb.get("effort")})
    return out


def check_given(root: Path, fields: dict, own: bool = False) -> None:
    """A task made for an agent names its model: a tier (which the config defines) or a direct agent and model, not
    both. `own`: its type brings its own model, so it names none."""
    if own:
        return
    tier = fields.get("tier")
    try:
        given = pair(fields)
    except TaskError as e:
        raise TaskError(f"a task {e}") from None
    fallbacks(fields)
    if tier is not None and given:
        raise TaskError("a tier and a direct agent and model together: the tier gives the pair, or the task does")
    if tier is not None:
        resolve(root, str(tier))
    elif not given:
        raise TaskError(NEEDS)
