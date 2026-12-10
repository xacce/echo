bump: patch

`mattflow plan BAD.json` with a plan file that is not valid JSON now stops with one line naming the file and the
position (`plan file is not valid JSON: <file>: line L, column C: <reason>`), like a missing plan file. It used to
print a Python traceback (JSONDecodeError). Nothing is made when the plan is refused.

Projects: run `python _echo/echo.py bundle upgrade` to get the fixed matt-flow; nothing else to do.
