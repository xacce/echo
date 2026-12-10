bump: minor

`python _echo/echo.py run tasks chain ID sync` pulls dev into a running chain on request (ID: its root or any task in it). The chain is suspended for a new task of the type `sync` (matt-flow): it waits until no step of the chain runs, merges dev (`"mattflow": {"dev": "BRANCH"}` in `_echo/config.json`; else origin's HEAD, else main) into the chain's branch and the branches of its tasks still in progress held by a clean folder (the others are told in a section and listed in the sync's result), resolves the conflicts, runs the tests of each merged branch, pushes the branches; then the chain resumes by itself (one suspended by hand before stays suspended). `list`, `show`, `chains`, `run runner status` and Studio show the chain suspended for sync #N. The database gets the table `syncs` by itself.

    python _echo/echo.py bundle upgrade

A project with a dev branch other than main sets it: `"mattflow": {"dev": "develop"}` in `_echo/config.json`.
