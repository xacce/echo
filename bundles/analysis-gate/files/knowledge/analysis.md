*

## pr
pr open: runs agentic analyses `_echo/analysis.json` on changed files
block line: `path:line: GRADE KIND: why`; symptom: follow printed guidance, fix cause, commit, `pr open` again
cfg: models; analyses [{profile, paths, exclude, notes, block}]; timeout (s/agent job, optional, default none; timeout blocks); retries (default 2)
run: `run analysis profiles`; `run analysis run --changed-from BASE`
