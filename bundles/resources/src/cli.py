"""resources commands: `serve` (a runner starts it, `runner:services`) and `snapshot` (read what it serves)."""
import argparse
import json

from . import api as contract
from . import service


def _parser(cmd: str, description: str | None) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog=f"resources {cmd}", description=description)


def serve(api, argv) -> int:
    """Sample this machine and serve its snapshot until the runner that started this process ends."""
    _parser("serve", serve.__doc__).parse_args(argv)
    service.serve(api)
    return 0


def snapshot(api, argv) -> int:
    """The machine's current snapshot: one line per measurement, or the whole document with --json."""
    ap = _parser("snapshot", snapshot.__doc__)
    ap.add_argument("--json", action="store_true", help="the whole document")
    args = ap.parse_args(argv)
    document = contract.snapshot(api)
    print(json.dumps(document, ensure_ascii=False) if args.json else show(document))
    return 0


def show(document: dict) -> str:
    """A snapshot as a person reads it: the sample, then every measurement with its unit, quality and source."""
    interval = document.get("interval")
    collector = document.get("collector") or {}
    lines = [f"sample {document.get('seq')} of the collector {collector.get('pid')}, "
             + (f"interval {interval:.3f}s" if interval else "the first sample, no interval yet")]
    for name, value in (document.get("values") or {}).items():
        if value.get("value") is None:
            amount = f"{value.get('quality')}: {value.get('reason') or 'no value'}"
        else:
            amount = f"{value['value']:.3f} {value.get('quality')}"
        lines.append(f"  {name}: {amount} [{value.get('unit')}] {value.get('source') or 'no source'}")
    logical = (document.get("resources") or {}).get("cpu", {}).get("logical")
    if logical:
        lines.append(f"  processors: {logical}")
    for problem in document.get("problems") or []:
        lines.append(f"  problem: {problem}")
    return "\n".join(lines)
