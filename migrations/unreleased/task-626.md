bump: major
Finish active chains with the old set and stop the runner before switching. Old native session IDs
cannot resume as echo session IDs. Upgrade tasks, agents, the runner and their consumers together.

Before starting the new runner, merge the relevant instances into `ECHO_HOME/settings.json`
(default `~/.echo/settings.json`). Keep the existing settings for other units. Example for a machine
with all three CLIs and the matt-flow, tests-repair and arc bundles:

    {"agents": {"instances": {
      "work": {"type": "claude", "home": "~/.claude", "tags": ["local", "work"]},
      "reviewer": {"type": "codex", "home": "~/.codex", "tags": ["local", "review"]},
      "fast": {"type": "opencode", "home": "~/.local/share", "tags": ["local", "work"]},
      "flow": {"type": "script", "home": "~/.echo", "tags": ["matt-flow"], "command": "matt-flow session"},
      "repair": {"type": "script", "home": "~/.echo", "tags": ["tests-repair"], "command": "tests-repair session"},
      "arc": {"type": "script", "home": "~/.echo", "tags": ["arc"], "command": "arc session"}
    }}}

Omit `agents.models` for the supplied high, medium, low, review and text tags. A custom map replaces
the entire model registry. Put effort in each model's `runs_on` binding. Use a tool-free adapter for
`text`. Inspect the effective settings with `python _echo/client/echo.py agents registry` and check
that every required selection has a compatible instance, including each installed unit command.

Remove `tasks.tiers` and `tasks.type_agents` from the project configuration. A type can supply defaults
in `tasks:types` or in `tasks.type_tags`, for example `{"owner-check":{"model_tag":"review"}}`.
Replace `own_model` on command types with the matching `agent_tags` and omit the model tag.
Run `echo-install use` to upgrade the clone's tasks store from format 1 to 2. This archives the old
tier, agent, model, effort and fallback values in each task's log, including completed tasks.
Importing an echo 1 database does the same. Set pending tasks' tags explicitly before restarting,
e.g. `tasks field ID model_tag high`. Type defaults apply to new tasks.

For pending `compress` and `keys` tasks, set `model_tag` to `text`. Both disable tools.
For `tests-repair`, set `agent_tags` to `["tests-repair"]` for the script itself. The upgrade
and echo 1 import archive its `work_tier` and list the unfinished tasks that used it. For each,
set `work_model_tag` and any `work_agent_tags` that the generated work must require. For example,
replace `work_tier=senior` with `tasks field ID work_model_tag high` and use
`tasks field ID work_agent_tags '["work"]'` to restrict the account. Omitting `work_model_tag`
selects `medium`. Review the old assignments with `tasks log ID`.

Remove `runner.limit_minutes` from the project settings. For limits with an unknown reset time,
set `agents.retry_seconds` on the machine to the desired number of minutes multiplied by 60
(e.g. 15 minutes becomes 900 seconds).

Update plans and analysis model entries to use `{"model_tag":"medium","agent_tags":["local"]}`.
Each instance must carry every requested tag. Update merge rules to `model_tags` entries with
`glob` and `model_tag`, set `merge.default` to a model tag, and use `findings_model_tag` and `findings_agent_tags` for findings.
Replace direct backend calls with `agents call --config FILE` or `agents.client.call(config, api=api)`.
