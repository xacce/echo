analysis

agents: read code per profile, report problems
scripts: split code into units; validate; merge reports
profiles: `run analysis profiles`
profile: `<name>.md` (agent prompt) + `<name>.json` (grades; kinds; sources; guidance)
profile dirs: project `_echo/analysis/profiles/`; bundled = examples to copy
config: `_echo/analysis.json`: {"models": [{"backend","model"}], "analyses": [{"profile","paths","exclude","notes","block"}], "timeout","retries"}
block: grades that stop PR when analysis-gate installed (default ["A"])
run: `run analysis run [--only NAME] [--changed-from BASE]`; prints report.md path; spends tokens: ask user first
new profile/config: project rule; !without user consent
