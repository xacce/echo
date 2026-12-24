bump: minor
`file-limits` is also a validator of `script-gates`: `gates run` reports what `echo check` does, as `max-file-lines`, with the guidance. One violation a file, about the whole of it.
It reads the unit's own settings, so there is one limit. `gates run` judges the worktree, a new file git does not ignore too. `configure.script-gates.validators.max-file-lines` (`enabled`, `paths`, `exclude`) and `disable` of `file-limits:script-validators/max-file-lines.json` or `.py` turn it off or narrow what it is given; `disable` and `override` of the checks are about the checks only.
New: the command `file-limits gate` (the validator runs it). `file-limits` now requires `script-gates`, which with `gates` arrives by itself on upgrade and adds nothing to the commit hook or `echo check`.
