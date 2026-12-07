*

## pr
`pr open` runs agentic analyses from `_echo/analysis.json` on changed files. Each `path:line: GRADE KIND: why` line blocks: remove the cause (do not hide it), commit, `pr open` again. Report path is printed. Config: models, analyses [{profile, paths, exclude, notes, block}], timeout (seconds per agent job, at most and by default 600), retries (default 2). A timed-out job is not run again and blocks the PR. Profiles: `run analysis profiles`. Manual run: `run analysis run --changed-from BASE`.
