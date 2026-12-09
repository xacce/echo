bump: minor

An echo failure is a defect of echo for every consumer: the `core` bundle now delivers that rule as knowledge (tags `code`, `design`, `feature`; the tag `design` joins `core`, an existing project's own `design` tag with the same description is kept) and includes `catalog`. In echo's own source repo `set` and `hint add` refuse unless given `--local` (a fact about this repository only; the text is stored with a `[local]` mark), and the pre-commit check `checks/echo_source.py` refuses knowledge text added to `_echo/knowledge` without the mark. Elsewhere both commands behave as before; `--local` changes nothing there.

    python _echo/echo.py bundle upgrade

A project that keeps its own copy of this rule in its knowledge may remove it.
