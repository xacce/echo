"""`unity-limits gate`: what the script validator max-assembly-lines runs, on the check's own grouping and limit."""
from pathlib import PurePosixPath

from echo_ext.file_limits.lines import gate_groups

from . import check


def _manifest(files, assembly):
    """The .asmdef of its folder, else the .asmref there (an assembly defined outside the project); Assembly-CSharp
    and its like have neither."""
    folder = assembly[1]
    here = sorted((f for f in files if f.endswith((".asmdef", ".asmref")) and str(PurePosixPath(f).parent) == folder),
                  key=lambda f: (not f.endswith(".asmdef"), f))
    return here[0] if here else None


def run(api, argv) -> int:
    gate_groups(api, check.everything, "assembly-lines", check.GUIDANCE, _manifest)
    return 0
