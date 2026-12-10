bump: minor

Model tiers, breaking; minor (echo is 0.x; 1.0 is the releaser's). `_echo/config.json` needs all three, `junior`, `middle` and `senior` (an agent and a model each), or `add`, `release`, `mattflow plan` and the runner refuse. Every task names a tier (`--tier`) or both a direct agent and model, never a mix; the pair is an override, the config is always required. Scripts that add tasks need `--tier`. plan-tasks is revised (unit and tier first, merge before split, the user's yes first); a plan needs `unit` and a tier per task, and may name the chain-end's `tier` (default senior). The owner check is its work's tier, at least middle. `junior` filters findings and compresses knowledge unless those name their own model: keep it cheap. A fallback names `agent:model` (it used to inherit the task's model).

Add to `_echo/config.json` (junior haiku; middle/senior from the old `runner.agent`/`runner.model`, no longer read):

    "tiers": {"junior": {"agent": "claude", "model": "haiku"}, "middle": {"agent": "claude", "model": "sonnet"}, "senior": {"agent": "claude", "model": "opus"}}

Then upgrade and migrate old tasks:

    python _echo/echo.py bundle upgrade
    python _echo/echo.py run tasks tier-missing middle

It gives a tier to tasks without a model, rewrites a fallback that named an agent alone, and lists what needs a person (a lone agent or model); old plan files lack `unit` and a tier per task. An old draft chain cannot be released until this ran and those are fixed.
