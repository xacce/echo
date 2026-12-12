"""compress commands: python _echo/client/echo.py compress <command> [args].

    add TEXT [--then JSON ...]       a `compress` task; prints its id. `--then`: a command as a JSON list
                                     (`["catalog", "set", "--", "billing", "{text}"]`), run in order when the text is
                                     compressed; `{text}` is the compressed text
    hint ID --area A [--tag T] [--text TEXT]
                                     accept a hint: the section's own text plus the hint (or TEXT, the whole new
                                     text, any language) is compressed and set with `--ref ID` (that applies the hint)
    step prepare|finish              the steps of the task types compress and keys (the runner calls them)
"""
import argparse
import json
import sys

from . import compress


def add(api, argv) -> int:
    ap = argparse.ArgumentParser(prog="compress add")
    ap.add_argument("text")
    ap.add_argument("--then", action="append", default=[], help="a command as a JSON list of strings")
    a = ap.parse_args(argv)
    try:
        then = [json.loads(t) for t in a.then]
    except ValueError as e:
        raise compress.Failed(f"--then takes a JSON list of strings ({e})") from None
    print(compress.add(api, a.text, then))
    return 0


def hint(api, argv) -> int:
    ap = argparse.ArgumentParser(prog="compress hint")
    ap.add_argument("id")
    ap.add_argument("--area", required=True, help="an area, or * for any area")
    ap.add_argument("--tag", help="the tag's text; without it the area's common text")
    ap.add_argument("--text", help="the whole new text in place of the section's text plus the hint")
    a = ap.parse_args(argv)
    print(compress.accept_hint(api, a.id, a.area, a.tag, a.text))
    return 0


def step(api, argv) -> int:
    ap = argparse.ArgumentParser(prog="compress step")
    ap.add_argument("step", choices=["prepare", "finish"])
    a = ap.parse_args(argv)
    return compress.step(api, a.step, json.loads(sys.stdin.read()))
