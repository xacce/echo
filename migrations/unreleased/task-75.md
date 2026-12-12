bump: patch

The hand-in runs a project's tests without the agent session's injected `GIT_CONFIG_*` variables. An agent session
sets them for its own `gh` (a credential helper pair); on Windows an empty value cannot be put back once a test
clears `os.environ`, and git then refuses the dangling count (`missing config value GIT_CONFIG_VALUE_0`), so tests
fail for a reason that is not the project's. A project's tests now run in the project's git environment, not the
agent session's.

Projects: run `python _echo/echo.py bundle upgrade` to get the fixed matt-flow; nothing else to do.
