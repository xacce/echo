bump: minor

The index reaches the agent without its will. The catalog installs agent hooks: Claude Code
(`.claude/settings.json`, private mode `.claude/settings.local.json`) and Codex (`.codex/hooks.json`) run
`python _echo/echo.py hook session` on session start, resume, clear and compaction (the index goes into the
context) and `hook prompt` on every prompt (one line: a new task, pick tags and areas, run `prompt`). The project's
own hooks and settings in those files stay; `bundle remove catalog` takes only echo's out. Runs echo starts itself
set `ECHO_AGENT_JOB`: `tool` for helper calls (the hooks print nothing), `task` for runner task sessions (the
index); codex task runs trust the project's hooks, opencode task runs get the index on top of the prompt. A task
type's `prepare` may return `"job": "tool"` for a helper run (compress does).

    python _echo/echo.py bundle upgrade

Commit `.claude/settings.json` and `.codex/hooks.json` (shared mode). A file that is not valid JSON stops the
upgrade: fix it, then upgrade again. Codex users: trust the project's hooks once with `/hooks` in Codex.
Upgrade catalog, agents, runner and compress together. Restart a running runner (`run runner stop`, then
`run runner start --detach`).
