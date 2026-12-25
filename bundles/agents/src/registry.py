"""Machine registries and the hard filters for a call."""
import hashlib
import json
from pathlib import Path

from . import adapters

# Independent of transport framing and of documentation in each set's schema.
CONTRACT = 3


def tags(values, at):
    if not isinstance(values, list) or len(values) > 32 or any(
            not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError(f"{at}: expected up to 32 non-empty tags")
    return values


RANK = 100  # the priority of a tag a model lists without one: every such tag ranks the same


def model_tags(model) -> dict:
    """A model's tags as {tag: priority}: a list gives every tag RANK."""
    found = model.get("tags", [])
    return dict.fromkeys(found, RANK) if isinstance(found, list) else dict(found)


def machine_settings(api):
    path = api.machine / "settings.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("agents", {}), dict):
        raise ValueError(f"{path}: expected an object with an agents object")
    return doc.get("agents", {})


def schema_of(api):
    return json.loads(api.unit.resource("unit.json").read_text(encoding="utf-8"))["settings"]["schema"]


def digest(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def revision(api, config=None):
    if config is None:
        schema = schema_of(api)
        config = {key: prop["default"] for key, prop in schema["properties"].items()}
        config.update(machine_settings(api))
    return digest(config)


def settings(api, *, allow_empty=False, reload=False):
    # Reject checkout overrides even in a long-lived command. Only a fresh core
    # runtime can validate changed settings against the schema (api.settings caches).
    path = api.machine / "settings.json"
    result = api.settings
    if revision(api, result) != revision(api):
        if not reload:
            raise ValueError(f"agents: configure only in {path}")
        fresh = api.run("agents", "registry", capture_output=True, timeout=10)
        if fresh.returncode:
            raise ValueError(f"invalid agents registry in {path}")
        result = json.loads(fresh.stdout)
    if not allow_empty and not result["instances"]:
        raise ValueError(f"{path}: missing agents.instances, for example {json.dumps(adapters.EXAMPLE)}")
    return result


class Registry:
    def __init__(self, api, *, allow_empty=False):
        self.settings_id = digest(machine_settings(api))
        config = settings(api, allow_empty=allow_empty, reload=True)
        self.version = revision(api, config)
        self.poll_seconds = config["poll_seconds"]
        self.active_poll_seconds = min(self.poll_seconds, config["active_poll_seconds"])
        self.reserve_seconds = config["reserve_seconds"]
        self.retry_seconds = config["retry_seconds"]
        self.network_retries = config["network_retries"]
        self.note_seconds = config["note_seconds"]
        self.output_chars = config["output_chars"]
        self.instances = {}
        self.adapters = {}
        self.models = config["models"]
        kinds = set(adapters.BUILTINS)
        for name, entry in config["instances"].items():
            at = f"agents.instances.{name}"
            parallel = None if entry.get("type") == "script" else 1
            inst = {"priority": 100, "host": "local", "handoff_at": 0.1, "max_parallel": parallel,
                    "tags": [], **entry, "name": name}
            home = Path(inst["home"]).expanduser()
            if not home.is_absolute():
                raise ValueError(f"{at}.home: expected an absolute path or ~/...")
            inst["home"] = str(home.resolve())
            try:
                self.adapters[name] = adapters.load(inst)
            except (Exception, SystemExit) as e:
                raise ValueError(f"{at}.adapter: {e}") from e
            self.instances[name] = inst
            kinds.add(inst["type"])
        if not self.models and any(not getattr(a, "modelless", False) for a in self.adapters.values()):
            raise ValueError(f"{api.machine / 'settings.json'}: empty agents.models, omit it for the defaults "
                             f"or supply a registry, for example {json.dumps(adapters.EXAMPLE)}")
        for name, model in self.models.items():
            at = f"agents.models.{name}"
            if len(model_tags(model)) > 32:
                raise ValueError(f"{at}.tags: expected up to 32 tags")
            for kind in model["runs_on"]:
                if kind not in kinds:
                    raise ValueError(f"{at}.runs_on.{kind}: unknown agent type")

    def priority(self, key, tag):
        """The rank of a model for a call's model_tag: the smaller is taken first."""
        return model_tags(self.models[key]).get(tag, RANK)

    def quota_models(self, name):
        kind = self.instances[name]["type"]
        return [key for key, model in self.models.items() if kind in model["runs_on"]]

    def quota_problem(self, name):
        if hasattr(self.adapters[name], "model_account") and not self.quota_models(name):
            return "provider quota unavailable without a compatible model"
        return None

    def model_keys(self, name, tag):
        """Models a non-modelless instance `name` can actually run for `tag`."""
        if getattr(self.adapters[name], "modelless", False):
            return []
        inst = self.instances[name]
        return [key for key, model in self.models.items()
                if tag in model_tags(model) and inst["type"] in model["runs_on"]]

    def candidates(self, config, session=None):
        required = set(config.get("agent_tags", []))
        tag = config.get("model_tag")
        for name, inst in self.instances.items():
            if session and name != session["instance"]:
                continue
            if not required.issubset(inst["tags"]):
                continue
            if getattr(self.adapters[name], "modelless", False):
                if tag is None:
                    yield name, None
            elif tag is not None:
                for key in self.model_keys(name, tag):
                    yield name, key

    def unmatched(self, config, only=None):
        """Why the hard filters leave no candidate pair, when they do. `only`: explain that pinned session instance."""
        required = set(config.get("agent_tags", []))
        tag = config.get("model_tag")
        if only is not None:
            inst = self.instances.get(only)
            if inst is None:
                return f"session instance {only} is no longer configured"
            if not required.issubset(inst["tags"]):
                if required:
                    return f"session instance {only} does not match tags " + ", ".join(sorted(required))
                return f"session instance {only} does not match the call"
            if tag is not None:
                if not self.model_keys(only, tag):
                    if not any(tag in model_tags(model) for model in self.models.values()):
                        return f"no model has tag {tag}"
                    return f"session instance {only} has no model with tag {tag}"
            elif not getattr(self.adapters[only], "modelless", False):
                return f"session instance {only} cannot run without a model tag"
            return None
        names = [name for name, inst in self.instances.items() if required.issubset(inst["tags"])]
        if not names:
            if required:
                return "no instance has tags " + ", ".join(sorted(required))
            return "no instance is configured"
        if tag is not None:
            if not any(tag in model_tags(model) for model in self.models.values()):
                return f"no model has tag {tag}"
            if not any(self.model_keys(name, tag) for name in names):
                return f"no instance runs model tag {tag}"
        elif not any(getattr(self.adapters[name], "modelless", False) for name in names):
            return ("no instance has tags " + ", ".join(sorted(required)) + " without a model tag"
                    if required else "no instance can run without a model tag")
        return None
