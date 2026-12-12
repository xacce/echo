"""core:import of dotnet-limits: its limit from echo 1's trigger line (file-limits' echo1_limit)."""
from echo_ext.file_limits.lines import echo1_limit


def take(api, payload: dict) -> dict:
    return echo1_limit(api, payload, "checks/max_assembly_lines_csproj.py")
