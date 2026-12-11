bump: patch

`mattflow plan BAD.json` with a plan file that is not valid JSON now stops with one line naming the file and the
position (`plan file is not valid JSON: <file>: line L, column C: <reason>`), like a missing plan file. It used to
print a Python traceback (JSONDecodeError). A file that is not UTF-8 (`plan file is not UTF-8: <file>: byte N:
<reason>`) or valid JSON that is no object such as `[]`, `null` or `"x"` (`plan file is not a JSON object: <file>`)
is refused the same one-line way. Nothing is made when the plan is refused.

Projects: run `python _echo/echo.py bundle upgrade` to get the fixed matt-flow; nothing else to do.
