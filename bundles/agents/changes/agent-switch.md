bump: major
Route single and batch calls through the registry client. Stream session progress to the runner and remove the
old backend API. Upgrade tasks, agents, the runner and their consumers together: finish active chains with the
old set and stop the runner before switching. Old native session IDs cannot resume as echo session IDs.

Before starting the new runner, merge the relevant instances into `ECHO_HOME/settings.json` (default
`~/.echo/settings.json`). Keep the existing settings for other units. Example for a machine with all three CLIs
and the matt-flow, tests-repair and arc bundles:

    {"agents": {"instances": {
      "work": {"type": "claude", "home": "~/.claude", "tags": ["local", "work"]},
      "reviewer": {"type": "codex", "home": "~/.codex", "tags": ["local", "review"]},
      "fast": {"type": "opencode", "home": "~/.local/share", "tags": ["local", "work"]},
      "flow": {"type": "script", "home": "~/.echo", "tags": ["matt-flow"], "command": "matt-flow session"},
      "repair": {"type": "script", "home": "~/.echo", "tags": ["tests-repair"], "command": "tests-repair session"},
      "arc": {"type": "script", "home": "~/.echo", "tags": ["arc"], "command": "arc session"}
    }}}

Omit `agents.models` for the supplied high, medium, low, review and text tags. A custom map replaces the
entire model registry. Put effort in each model's `runs_on` binding. Use a tool-free adapter for `text`.
Inspect the effective settings with `python _echo/client/echo.py agents registry` and check that every
required selection has a compatible instance, including each installed unit command.
Replace direct backend calls with `agents call --config FILE` or `agents.client.call(config, api=api)`.
