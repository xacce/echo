tasks.runner

compress text: `run compress add TEXT [--then JSON]` -> runner task; haiku -> telegraphic text -> `--then` echo cmds w/ {text}
hint accept: `run compress hint ID --area A [--tag T] [--text T]` -> area text + hint compressed, `set`, hint resolved
set knowledge -> runner task `compress` (haiku compresses that text, sets it back) -> task `keys` (search keys); write plain `set`, no manual compress
all: wait till runner runs; check `run runner status`; !running -> tell user
settings: "compress" in `_echo/config.json`
