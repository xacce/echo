bump: minor
New: `compress` takes any text: `run compress add TEXT [--then CMD]` compresses it in a runner task and runs the given echo commands with it; `run compress hint ID --area A [--tag T] [--text TEXT]` accepts a hint that way (text in any language, compressed into English, `set`, hint resolved); the skill `echo-hints` uses it. A `set` no longer makes a compress task, only a `keys` task.
1. `python _echo/echo.py bundle upgrade`.
