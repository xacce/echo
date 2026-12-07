*

## pr
`pr open` runs agentic analyses from `_echo/analysis.json` on changed files. Each `path:line: GRADE KIND: why` line blocks; it is a symptom: follow the guidance printed under it, fix the cause, commit, `pr open` again. Config: models, analyses [{profile, paths, exclude, notes, block}], timeout (s per agent job, max and default 600; a timeout blocks), retries (default 2). `run analysis profiles`; `run analysis run --changed-from BASE`.
