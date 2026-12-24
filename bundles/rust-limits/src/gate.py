"""`rust-limits gate`: what the script validator max-crate-lines runs, on the check's own grouping and limit."""
from pathlib import PurePosixPath

from echo_ext.file_limits.lines import gate_groups

from . import check


def _manifest(files, crate):
    return str(PurePosixPath(crate) / "Cargo.toml")


def run(api, argv) -> int:
    gate_groups(api, check.everything, "crate-lines", check.GUIDANCE, _manifest)
    return 0
