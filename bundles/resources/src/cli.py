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
    """The machine's current snapshot: one line per record, or the whole document with --json."""
    ap = _parser("snapshot", snapshot.__doc__)
    ap.add_argument("--json", action="store_true", help="the whole document")
    args = ap.parse_args(argv)
    document = contract.snapshot(api)
    print(json.dumps(document, ensure_ascii=False) if args.json else show(document))
    return 0


def show(document) -> str:
    """A snapshot as a person reads it: the sample, then every record of `values` and `resources`."""
    if not isinstance(document, dict):
        return repr(document)
    interval = document.get("interval")
    collector = document.get("collector") if isinstance(document.get("collector"), dict) else {}
    timed = isinstance(interval, (int, float)) and not isinstance(interval, bool)
    lines = [f"sample {document.get('seq')} of the collector {collector.get('pid')} since {document.get('at')}, "
             + (f"interval {interval:.3f}s" if timed else "the first sample, no interval yet")]
    for section in ("values", "resources"):
        records = document.get(section)
        if isinstance(records, dict):
            lines += ["  " + record_line(name, record) for name, record in records.items()]
    problems = document.get("problems")
    for problem in (problems if isinstance(problems, list) else []):
        lines.append(f"  problem: {problem}")
    return "\n".join(lines)


def record_line(name, record) -> str:
    """One record as a line; whatever is not one is shown as it came, never as a crash."""
    if not isinstance(record, dict):
        return f"{name}: {record!r}"
    amount = record.get("value")
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        shown = f"{amount:.3f} {record.get('quality')}"
    else:
        shown = f"{record.get('quality')}: {record.get('reason') or 'no value'}"
    return f"{name}: {shown} [{record.get('unit')}] {record.get('source') or 'no source'}"
