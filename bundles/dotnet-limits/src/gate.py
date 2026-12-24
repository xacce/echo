"""`dotnet-limits gate`: what the script validator max-project-lines runs, on the check's own grouping and limit."""

from echo_ext.file_limits.lines import gate_groups

from . import check


def _manifests(view):
    return lambda project: [project]  # a project is known by its .csproj


def run(api, argv) -> int:
    gate_groups(api, check.everything, "project-lines", check.GUIDANCE, _manifests)
    return 0
