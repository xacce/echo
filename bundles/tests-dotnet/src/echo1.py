"""core:import of tests-dotnet: the first line of echo 1's `tests-dotnet.txt` (the .sln or .csproj) as its target."""
from pathlib import Path


def take(api, payload: dict) -> dict:
    p = Path(payload["v1"]) / "tests-dotnet.txt"
    if not p.is_file():
        return {}
    lines = [l.strip() for l in p.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    return {"configure": {"tests-dotnet": {"target": lines[0]}} if lines else {}, "took": ["tests-dotnet.txt"]}
