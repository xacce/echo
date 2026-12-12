"""Model tiers: the tasks setting `tiers` names the agent and model (and effort) of each tier. A task carries a tier
(the field `tier`) or a direct agent and model (the fields `agent` and `model`), never a mix of the two; the runner
resolves a tier to its agent and model when it starts the task. A task type that brings its own model (`own_model`
of its `tasks:types` entry) needs neither.
The setting `type_agents` gives a task type its own agent, model and effort
(`{"owner-check": {"agent": "codex", "model": "gpt-6.2-astra", "effort": "medium"}}`) or a tier (`"senior"`): the
runner takes it over the task's tier, below the task's own agent and model. Both settings are checked by their
schema when they are read (a tier missing, an agent without a model)."""
from .store import TaskError

TIERS = ("junior", "middle", "senior")
NEEDS = ("a task needs a model: give --tier junior|middle|senior, or a direct agent and model "
         "(--field agent=... --field model=...)")


def agent_of(spec: dict) -> dict:
    """{"agent", "model"} of a setting's entry, with its "effort" when it names one."""
    out = {"agent": str(spec["agent"]), "model": str(spec["model"])}
    return out | ({"effort": str(spec["effort"])} if spec.get("effort") else {})


def load(api) -> dict[str, dict]:
    """{tier: {"agent", "model"[, "effort"]}} from the setting `tiers`."""
    tiers = api.of("tasks").settings["tiers"]
    return {name: agent_of(tiers[name]) for name in TIERS}


def type_agents(api) -> dict[str, dict]:
    """{type: {"agent", "model"[, "effort"]}} from the setting `type_agents`; an entry that is a tier's name takes
    that tier's."""
    tiers = load(api)
    return {name: tiers[spec] if isinstance(spec, str) else agent_of(spec)
            for name, spec in api.of("tasks").settings["type_agents"].items()}


def for_type(api, ttype: str) -> dict | None:
    """The agent the settings give a task type (`type_agents`), or None."""
    return type_agents(api).get(ttype)


def resolve(api, tier: str) -> dict:
    """The agent and model of a tier: {"agent", "model"[, "effort"]}."""
    if tier not in TIERS:
        raise TaskError(f"unknown tier {tier!r}: one of {', '.join(TIERS)}")
    return load(api)[tier]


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


def check_given(api, fields: dict, own: bool = False) -> None:
    """A task made for an agent names its model: a tier or a direct agent and model, not both. `own`: its type
    brings its own model, so it names none."""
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
        resolve(api, str(tier))
    elif not given:
        raise TaskError(NEEDS)
