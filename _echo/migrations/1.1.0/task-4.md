bump: patch

The per-prompt line goes away for good. The catalog installed a `UserPromptSubmit` hook that added one line on a
person's prompt ("echo: a new task? ..."); the owner decided it is gone. `bundle upgrade` removes that hook from
`.claude/settings.json` and `.codex/hooks.json` and keeps `SessionStart` (the index on start/resume/clear/compact)
and any hooks the project added itself.

    python _echo/echo.py bundle upgrade

Commit the hook files (shared mode).
