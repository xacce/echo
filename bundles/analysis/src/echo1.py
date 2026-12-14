"""core:import of analysis: echo 1's `analysis.json` (analyses, max_lines, parallel, retries, timeout) into
its settings, and the project's own profiles (`analysis/profiles/<name>.md|json`) into the local unit's
`analysis-profiles/`."""
import json
from pathlib import Path


def take(api, payload: dict) -> dict:
    v1, files = Path(payload["v1"]), payload["installed"]["files"]
    p, took, settings = v1 / "analysis.json", [], {}
    notes = []
    if p.is_file():
        try:
            settings = json.loads(p.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise api.EchoError(f"{p}: {e}")
        if not isinstance(settings, dict):
            raise api.EchoError(f"{p}: not an object")

        def drop_models(entry, path):
            if "models" in entry:
                del entry["models"]
                notes.append(f"analysis.json {path} dropped. Replace it in configure.analysis with "
                             'a models list such as [{"model_tag":"medium","agent_tags":["local"]}].')

        drop_models(settings, "models")
        for i, analysis in enumerate(settings.get("analyses", [])):
            drop_models(analysis, f"analyses[{i}].models (profile {analysis.get('profile')!r})")
        took.append("analysis.json")
    dst = api.project.root / "_echo" / "local" / "analysis-profiles"
    n = 0
    for f in sorted((v1 / "analysis" / "profiles").glob("*")):
        rel = f.relative_to(v1).as_posix()
        if not f.is_file() or rel in files:
            continue
        if f.suffix not in (".md", ".json"):
            raise api.EchoError(f"{rel}: a profile is <name>.md and <name>.json")
        dst.mkdir(parents=True, exist_ok=True)
        (dst / f.name).write_bytes(f.read_bytes())
        took.append(rel)
        n += 1
    if n:
        notes.append(f"{n} profile files into _echo/local/analysis-profiles/")
    return {"configure": {"analysis": settings} if settings else {}, "took": took, "notes": notes}
