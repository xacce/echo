"""gates run (gates.py says what a run is)."""
import argparse
from pathlib import Path

from . import gates, report

ABOUT = """Run every installed gate on files and lines and write one report.

  gates run Assets/Foo.cs:120-164        these lines of the file
  gates run Foo.cs:1-20,40-60 src        two ranges of a file, every file of a folder
  gates run --changed-from origin/main   the files changed since HEAD left origin/main
  gates run src --only file-size         one gate

A path is relative to the folder you are in; without lines the whole file is meant. Files are the project's: tracked,
or new and not ignored by git.

exit codes: 0 clean; 10 violations; 11 incomplete: a gate failed, a named path is not there or matches nothing, or git
failed (violations found are in the report all the same). 1, 2 and 3 are echo's own errors: nothing was checked."""


def run(api, argv) -> int:
    ap = argparse.ArgumentParser(prog="gates run", description=ABOUT,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", metavar="PATH[:FROM-TO]", help="a file, optionally with lines, or a folder")
    ap.add_argument("--list", dest="lists", action="append", default=[], metavar="FILE",
                    help="more of the same, one a line (-: stdin)")
    ap.add_argument("--all", action="store_true", help="every file of the project")
    ap.add_argument("--changed-from", metavar="BASE",
                    help="every file, whole, that differs from the commit HEAD last shared with BASE, uncommitted "
                         "and new ones too")
    ap.add_argument("--only", nargs="+", action="extend", metavar="NAME",
                    help="only the gates with these names (paths go before it, or after --)")
    ap.add_argument("--out", metavar="DIR", help="where the report goes (default: a new folder of the clone's data)")
    a = ap.parse_intermixed_args(argv)
    if not (a.paths or a.lists or a.all or a.changed_from is not None):
        ap.error("name what to check: files or folders, --list, --all or --changed-from")
    doc = gates.run(api, a.paths, lists=a.lists, everything=a.all, changed_from=a.changed_from, only=a.only,
                    out=a.out, cwd=Path.cwd())
    print(f"gates: {report.headline(doc)}")
    print(f"report: {doc['report']}")
    print(f"json: {doc['json']}")
    return doc["exit"]
