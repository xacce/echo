bump: minor

The index reaches the agent without its will. The catalog installs agent hooks: Claude Code
(`.claude/settings.json`, private mode `.claude/settings.local.json`) and, where the project has `.codex/`, Codex
(`.codex/hooks.json`) run `echo.py hook session` on session start, resume, clear and compaction (the index goes into
the context) and `hook prompt` on a person's prompt (one line: a new task, pick tags and areas, run `prompt`). The
hook runs from any folder of the project and never fails. The project's own hooks and settings stay;
`bundle remove catalog` takes only echo's out. The `CLAUDE.md` / `AGENTS.md` link is reworded. Runs echo starts
itself set `ECHO_AGENT_JOB`: `tool` for helper calls (the hooks print nothing), `task` for runner tasks (the index);
codex and opencode tasks get the index on top of the prompt. A task type's `prepare` may return `"job": "tool"`
(compress does); a project script that calls an agent as a helper sets `ECHO_AGENT_JOB=tool`.

    python _echo/echo.py bundle upgrade

Commit the hook files and the reworded link (shared mode). A hook file that is not valid JSON stops the upgrade
before it changes anything: fix it, upgrade again. Codex users: trust the project's hooks with `/hooks` (Codex hooks not yet verified live). tests 7 skips
journal records a newer echo wrote. Upgrade catalog, agents, runner and compress together; restart a running runner (`run runner stop`, `run runner start
--detach`).
