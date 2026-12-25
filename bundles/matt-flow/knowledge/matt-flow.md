tasks.plan

plan: grilling (open decisions) + domain-modeling (terms) + to-spec -> docs/design/<topic>.md
unit of work: derive it from the code first (1 result + 1 check + reach), show it, the user agrees; 1 task = 1 unit
Before any split, even a draft, apply plan-tasks steps 2-4. Merge first. Justify each after by a shared function or required contract.
Use the lowest capable model. Extract independently useful low/medium work before assigning high. Explain the remaining risk for each high task.
chain: plan-tasks skill: spec -> plan JSON (`unit`, `model_tag` and optional `agent_tags` per task) -> `python _echo/client/echo.py matt-flow plan FILE.json`; never `tasks add` around it
plan `request`: the user's own words, copied, not retold; setting `critic` on -> the chain's 1st task judges the plan by it + the code and rewrites the tasks before any work starts; plan `critic` true|false wins over the setting, only when the user asks
release a chain only when the user says: `python _echo/client/echo.py tasks release <land id>` (printed by `matt-flow plan`)
agents never run the suite: build + the tests unit's lint; a test they fix they may run alone (`tests run --id ID`)
merge conflicts: keep both sides; never take one side wholesale, never drop a test
