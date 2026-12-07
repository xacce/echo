*

## pr
`pr open` runs agentic analyses from `_echo/analysis.json` on changed files. Each `path:line: GRADE KIND: why` line blocks: remove the cause (do not hide it), commit, `pr open` again. Report path is printed. Config: models, analyses [{profile, paths, exclude, notes, block}]. Profiles: `run analysis profiles`. Manual run: `run analysis run --changed-from BASE`.
