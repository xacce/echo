bump: major

Model tiers. `_echo/config.json` must define the models of `junior`, `middle` and `senior` (an agent and a model each), and every task made for an agent names a tier (`--tier`) or both a direct agent and model, never a mix. The runner has no default model any more (it was claude opus) and does not start without the three tiers; a task with no model waits in `open` with a problem (`run problems list`). plan-tasks is revised (unit first, a tier per task); the owner check has its work's tier, at least middle (middle for a direct pair). Compress and the mattflow findings use the tier junior unless `compress` / `mattflow` (`findings_agent`, `findings_model`) name both an agent and a model. A fallback names its own model, `"agent:model"`.

Add the tiers to `_echo/config.json` (`runner.agent` and `runner.model` are no longer read: `python _echo/echo.py run runner start` prints the block built from them):

    "tiers": {"junior": {"agent": "claude", "model": "haiku"}, "middle": {"agent": "claude", "model": "sonnet"}, "senior": {"agent": "claude", "model": "opus"}}

Then give the tasks made before a tier, and upgrade:

    python _echo/echo.py bundle upgrade
    python _echo/echo.py run tasks tier-missing middle

It lists tasks whose `fallback` has no model; fix those and tasks with an agent or a model alone by hand. Scripts that run `run tasks add` and plan files for `mattflow plan` must give `--tier` (or an agent and a model); a plan needs `"unit"`.
