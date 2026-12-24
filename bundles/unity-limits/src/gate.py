"""`unity-limits gate`: what the script validator max-assembly-lines runs, on the check's own grouping and limit."""
from pathlib import PurePosixPath

from echo_ext.file_limits.lines import gate_groups

from . import check


def _manifests(view):
    """The .asmdef of the assembly and every .asmref that adds a folder to it. One defined outside the project has
    only its .asmref; Assembly-CSharp and its like have neither."""
    homes = check.assembly_map(view)
    found = sorted((f for f in view.files if f.endswith((".asmdef", ".asmref"))),
                   key=lambda f: (not f.endswith(".asmdef"), f))
    return lambda assembly: [f for f in found if homes.get(str(PurePosixPath(f).parent)) == assembly]


def run(api, argv) -> int:
    gate_groups(api, check.everything, "assembly-lines", check.GUIDANCE, _manifests)
    return 0
