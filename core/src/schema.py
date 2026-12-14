"""The JSON Schema subset echo's contracts use (draft 2020-12 keywords below), stdlib only.

type, enum, const, properties, required, additionalProperties, propertyNames, items, pattern, minLength,
maxLength, minimum, maximum, maxItems, minProperties, oneOf, allOf, not, $ref (local `#/$defs/...` and spec ids).
Unknown keywords (description, default, title, $schema, $id) are ignored.
"""
import json
import re
from pathlib import Path

SPEC = Path(__file__).resolve().parent / "spec"
_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def load_spec(name: str) -> dict:
    return json.loads((SPEC / f"{name}.schema.json").read_text(encoding="utf-8"))


_by_id: dict[str, dict] = {}


def _spec_by_id(ref: str) -> dict:
    if not _by_id:
        for p in SPEC.glob("*.schema.json"):
            s = json.loads(p.read_text(encoding="utf-8"))
            _by_id[s["$id"]] = s
    return _by_id[ref]


def _is_type(value, t: str) -> bool:
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[t])


def errors(value, schema: dict, root: dict | None = None, at: str = "") -> list[str]:
    """Every way `value` breaks `schema`, as `<json path>: <reason>`; empty when it is valid."""
    root = root if root is not None else schema
    here = at or "$"
    out: list[str] = []
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref.startswith("#/$defs/"):
            out += errors(value, root["$defs"][ref[len("#/$defs/"):]], root, at)
        else:
            target = _spec_by_id(ref)
            out += errors(value, target, target, at)
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, t) for t in types):
            return out + [f"{here}: expected {' or '.join(types)}"]
    if "const" in schema and value != schema["const"]:
        out.append(f"{here}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{here}: must be one of {', '.join(map(str, schema['enum']))}")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{here}: {value!r} does not match {schema['pattern']}")
        if len(value) < schema.get("minLength", 0):
            out.append(f"{here}: shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            out.append(f"{here}: longer than {schema['maxLength']}")
    if _is_type(value, "number") and "minimum" in schema and value < schema["minimum"]:
        out.append(f"{here}: less than {schema['minimum']}")
    if _is_type(value, "number") and "maximum" in schema and not value <= schema["maximum"]:
        out.append(f"{here}: exceeds maximum {schema['maximum']}")
    if isinstance(value, dict):
        if len(value) < schema.get("minProperties", 0):
            out.append(f"{here}: expected at least {schema['minProperties']} properties")
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                out.append(f"{here}: missing {key!r}")
        for key, item in value.items():
            path = f"{at}.{key}" if at else key
            if "propertyNames" in schema:
                out += [e.replace(f"{path}:", f"{path} (name):", 1)
                        for e in errors(key, schema["propertyNames"], root, path)]
            if key in props:
                out += errors(item, props[key], root, path)
            elif schema.get("additionalProperties") is False:
                out.append(f"{path}: unknown key")
            elif isinstance(schema.get("additionalProperties"), dict):
                out += errors(item, schema["additionalProperties"], root, path)
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append(f"{here}: expected at most {schema['maxItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                out += errors(item, schema["items"], root, f"{at}[{i}]")
    for sub in schema.get("allOf", []):
        out += errors(value, sub, root, at)
    if "oneOf" in schema:
        n = sum(not errors(value, sub, root, at) for sub in schema["oneOf"])
        if n != 1:
            out.append(f"{here}: must match exactly one of {len(schema['oneOf'])} shapes, matches {n}")
    if "not" in schema and not errors(value, schema["not"], root, at):
        out.append(f"{here}: must not match {json.dumps(schema['not'])}")
    return out
