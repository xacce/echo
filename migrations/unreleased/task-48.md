bump: minor

New core setting `branches` in `_echo/config.json`: `{"branches": {"dev": "NAME", "staging": "NAME"}}`. The dev
branch is what `pr start`, `pr open`, slots, `tests --task` and matt-flow chains start from and go into; the staging
branch is the publishing one (a later release step reads it). Both default to the repo's main branch: a project that
sets nothing works as before. The branch must exist on origin. The pre-push check lets the dev and staging
branches through like main.

    python _echo/echo.py bundle upgrade

Nothing else to do; to use a separate dev branch, create it on origin and set `branches.dev`.
