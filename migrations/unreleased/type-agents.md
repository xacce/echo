bump: minor

tasks 21, runner 23, agents 14, matt-flow 32: a task type's own agent. `"type_agents"` in _echo/config.json gives a type an agent, model and effort (`{"owner-check": {"agent": "codex", "model": "gpt-6.2-astra", "effort": "medium"}}`) or a tier's name; the runner takes it over the task's tier. A tier may name its `effort`. codex: a model `ollama/NAME` or `lmstudio/NAME` runs locally (`--oss`); a codex run's spend is read from its transcript. Nothing to do on upgrade.
