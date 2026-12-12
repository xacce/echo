bump: patch

Bundle `agents` 15, bundle `runner` 25: a task goes on in its agent's session only where the backend still holds it.
opencode's session is looked up in its database (`agents.resumable`); claude's and codex's by their transcript, as
before. A session gone (another machine, a wiped database) or on a limited backend gives a fresh session, and the
task type's `prepare` hears `resume: false`, so it gives the whole input (matt-flow's work prompt), with the note the
task came back for in front. Before, `opencode run --session` started the missing session empty and the agent got
only the note.

    python _echo/echo.py bundle upgrade
