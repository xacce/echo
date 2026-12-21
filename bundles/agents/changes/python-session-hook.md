bump: patch
The agents' SessionStart hook runs the platform's Python launcher through `api.python_launcher()`: `python` on
Windows, `python3` elsewhere, so a machine with only `python3` runs `agents session`. The next `sync` (or
`echo-install attach` / `use`) rewrites the hook in `.claude/settings.local.json` and `.codex/hooks.json`.
