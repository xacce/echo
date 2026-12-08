bump: minor

# Agents find their way: areas for the runner and analysis, compressed knowledge

Checked with cheap agents in a fresh install: 10 usual requests ("start the tasks", "what are the agents doing", "plan a feature", "set up code analysis", ...); where they got lost, knowledge was added.

- tasks 6: area `tasks` says what tasks are for, that drafts wait for `release`, which type to use; `run tasks statuses` also lists the task types.
- runner 5: area `tasks.runner` (start, status, log, stop, why nothing happens, Studio); includes catalog.
- matt-flow 5: `tasks.plan` covers the whole way: `run mattflow plan` makes the chain, the runner does the rest, the user merges the last PR.
- compress 3: knowledge in `tasks.runner`: `run compress add|hint`, `keys` tasks after `set`, all wait for the runner.
- agentic-code-analysis 6: area `analysis` (profiles, `_echo/analysis.json`, runs); includes catalog.
- catalog 5: the echo skill says to `search knowledge set` after a `set`.
- pr 4, slots 8, tests 3, analysis-gate 5: their knowledge is compressed (telegraphic, as for agents).

`python _echo/echo.py bundle upgrade`. A project with its own area for these: map them, `bundle install X --area tasks.runner=<yours>`.
