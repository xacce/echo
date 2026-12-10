bump: major

Model tiers. `_echo/config.json` must define the models of `junior`, `middle` and `senior` (an agent and a model each), and every task made for an agent names a tier (`--tier`) or a direct agent and model. The runner has no default model any more (it was claude opus): it resolves the task's tier from the config. plan-tasks has a revised text (unit of work shown first, merge before split, a tier per task, `mattflow plan` only after the user's yes).

Add the tiers to the project's `_echo/config.json`. A `runner.agent` / `runner.model` there is no longer read: move it into the tiers.

    "tiers": {
      "junior": {"agent": "claude", "model": "haiku"},
      "middle": {"agent": "claude", "model": "sonnet"},
      "senior": {"agent": "claude", "model": "opus"}
    }

Then:

    python _echo/echo.py bundle upgrade

The runner blocks a task that names neither a tier nor an agent and model, with the reason. Give each draft or open task of the project one:

    python _echo/echo.py run tasks field ID tier middle

Project scripts that run `run tasks add`, or write plan files for `mattflow plan`, must give `--tier` (or `--field agent=A --field model=M`); a plan file also needs `"unit"` and a `"tier"` per task. Backlog items need nothing.
