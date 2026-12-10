bump: minor

Bundle `catalog` 8 delivers the knowledge `echo-failure.md`: an echo failure is a defect of echo for every consumer
(record it in problems, name the cause in echo, agree the fix's design with the owner, a local patch only unblocks).
Area `*` now takes a common text (until now only tag texts), and every `prompt` serves it whatever the task's tags
and areas are: the rule reaches every task once. Only projects with the catalog get it; `core` is unchanged. A
bundle's area with a common text can now be mapped onto `*` (`--area FROM=*`).

In echo's own source repo `set` refuses unless given `--local` (every line of the text starts with `[local]`, which
`prompt` and `search` leave out), and the pre-commit check `checks/echo_source.py` judges each line added to
`_echo/knowledge`: it starts with `[local]`, or the staged file is what a bundle delivers. `hint add` is unchanged.
Elsewhere `set` behaves as before.

1. `python _echo/echo.py bundle upgrade`
2. `_echo/knowledge/echo-failure.md` is the delivered file (under `catalog` in `_echo/bundles.json`); do not edit it.
   Your own copy of the rule, in any other file (`python _echo/echo.py search echo failure` finds it), may go
   (`unset AREA --tag T`, or `set` the text again without it).
3. An own file called `echo-failure.md` is a conflict: rerun `upgrade` with `--keep` or `--take`.
