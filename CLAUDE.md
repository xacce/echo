The echo index (tags, areas) is printed into your context when a session starts; if you do not see it, run `python _echo/echo.py index` before any task and follow what it prints.

echo itself failed (its runner, a pipeline step, a skill, a default; not the project's own code): record it as echo's, never work around it silently: `python _echo/echo.py run problems add "what failed, the command, the output" --source S --echo` (no secrets, paths or project data in the text); never send records on your own, only the owner sends them.
