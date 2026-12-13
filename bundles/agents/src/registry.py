"""Machine registries and the hard filters for a call."""
import json
from pathlib import Path

from . import adapters


def tags(values, at):
    if not isinstance(values, list) or len(values) > 32 or any(
            not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError(f"{at}: expected up to 32 non-empty tags")
    return values


def settings(api):
    # The core merges local.configure with machine settings. Never execute an adapter supplied
    # by a checkout, or let different projects assign the same machine name to different homes.
    path = api.machine / "settings.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("agents", {}), dict):
        raise ValueError(f"{path}: expected an object with an agents object")
    machine = doc.get("agents", {})
    schema = json.loads(api.unit.resource("unit.json").read_text(encoding="utf-8"))["settings"]["schema"]
    result = api.settings
    for key, prop in schema["properties"].items():
        if result[key] != machine.get(key, prop["default"]):
            raise ValueError(f"agents.{key}: configure only in {path}")
    if not result["instances"]:
        example = {"agents": {"instances": {"work": {"type": next(iter(adapters.BUILTINS)),
                                                     "home": "~/agent-home", "tags": ["local"]}}}}
        raise ValueError(f"{path}: missing agents.instances, for example {json.dumps(example)}")
    return result


class Registry:
    def __init__(self, api):
        config = settings(api)
        self.poll_seconds = config["poll_seconds"]
        self.instances = {}
        self.adapters = {}
        self.models = config["models"]
        kinds = set(adapters.BUILTINS)
        for name, entry in config["instances"].items():
            at = f"agents.instances.{name}"
            inst = {"priority": 100, "host": "local", "handoff_at": 0.1, "max_parallel": 1,
                    "tags": [], **entry, "name": name}
            tags(inst["tags"], at + ".tags")
            if not 0 <= inst["handoff_at"] <= 1:
                raise ValueError(f"{at}.handoff_at: expected 0 to 1")
            home = Path(inst["home"]).expanduser()
            if not home.is_absolute():
                raise ValueError(f"{at}.home: expected an absolute path or ~/...")
            inst["home"] = str(home)
            try:
                self.adapters[name] = adapters.load(inst)
            except (Exception, SystemExit) as e:
                raise ValueError(f"{at}.adapter: {e}") from e
            self.instances[name] = inst
            kinds.add(inst["type"])
        for name, model in self.models.items():
            at = f"agents.models.{name}"
            tags(model.get("tags", []), at + ".tags")
            if not model["runs_on"]:
                raise ValueError(f"{at}.runs_on: expected at least one type")
            for kind in model["runs_on"]:
                if kind not in kinds:
                    raise ValueError(f"{at}.runs_on.{kind}: unknown agent type")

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
                for key, model in self.models.items():
                    if tag in model.get("tags", []) and inst["type"] in model["runs_on"]:
                        yield name, key
