"""core:import of tests: the journal (`<git-common-dir>/echo-tests/`: runs, groups, actuality, codes, test list) into
the clone's store `journal`, the owner catalog (`tests/owners/`) and the perma red tests (`tests/perma_red.json`)
into the stores in git, and `tests` of config.json with `tests-ignore.txt`. Test ids keep echo 1's form
(`<adapter>:<id>`); a test that moved has a new id. echo 1's project adapter folder (`tests.adapters`, default
`echo-adapters/`) is not carried: in echo 2 the project's unit contributes its adapters to tests:adapters."""
import shutil
from pathlib import Path

from .engine import PERMA

JOURNAL = ("runs.jsonl", "groups.json", "actuality.json", "codes.json", "tests.json")
SETTINGS = ("limits", "load_cap", "parallel")


def take(api, payload: dict) -> dict:
    v1, old = Path(payload["v1"]), Path(payload["common"]) / "echo-tests"
    notes = []
    journal = api.store("journal").path
    have = [n for n in JOURNAL if (old / n).is_file()]
    for n in have:
        shutil.copy2(old / n, journal / n)
    left = sorted(p.name for p in old.glob("*") if p.is_file() and p.name not in JOURNAL and p.suffix != ".lock")
    if left:
        raise api.EchoError(f"{old}: {', '.join(left)}: not echo 1's journal of tests")
    if have:
        runs = old / "runs.jsonl"
        notes.append(f"journal: {', '.join(have)}"
                     + (f" ({sum(1 for _ in runs.open(encoding='utf-8'))} runs)" if runs.is_file() else ""))
    owners = api.store("owners")
    n = 0
    for p in sorted((v1 / "tests" / "owners").glob("*.json")):
        owners.write(p.name, p.read_bytes())
        n += 1
    if n:
        notes.append(f"{n} owner files")
    perma = v1 / "tests" / "perma_red.json"
    if perma.is_file():
        api.store("perma").write(PERMA, perma.read_bytes())
    cfg = api.echo1_config(v1).get("tests") or {}
    if not isinstance(cfg, dict) or set(cfg) - {*SETTINGS, "adapters"}:
        raise api.EchoError(f"config.json: tests is {{{', '.join(SETTINGS)}, adapters}}, not {cfg!r}")
    settings = {k: cfg[k] for k in SETTINGS if k in cfg}
    ignore = v1 / "tests-ignore.txt"
    if ignore.is_file():
        settings["ignore"] = [l.strip() for l in ignore.read_text(encoding="utf-8-sig").splitlines()
                              if l.strip() and not l.startswith("#")]
    folder = cfg.get("adapters", "echo-adapters")
    if (api.project.root / folder).is_dir():
        notes.append(f"the project's adapters in {folder}/ are echo 1's scripts: contribute them to tests:adapters "
                     "from the project's unit")
    return {"configure": {"tests": settings} if settings else {},
            "took": ["tests/owners", "tests/perma_red.json", "tests-ignore.txt", "config.json:tests"], "notes": notes}
