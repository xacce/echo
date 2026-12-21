bump: patch
The agents' SessionStart hook runs the platform's Python launcher through `api.python_launcher()`: `python` on
Windows, `python3` elsewhere, so a machine with only `python3` runs `agents session`. A bundle-only build on a
pinned core that predates the method uses the same platform choice itself. The next `sync` (or `echo-install
attach` / `use`) rewrites the hook in `.claude/settings.local.json` and `.codex/hooks.json`.
