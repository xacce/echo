"""upkeep-auto serve: the runner service that calls `upkeep run` (auto.py's doc; runner:services keeps it
running)."""
import argparse

from . import auto


def serve(api, argv) -> int:
    argparse.ArgumentParser(prog="upkeep-auto serve", description=__doc__).parse_args(argv)
    return auto.serve(api)
