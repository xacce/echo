bump: minor
Bundle `compress`: every `set` of a knowledge text now makes a runner task `compress` that has the cheap model compress that text and sets the result back into the same file; the search keys task follows that set. A `set` made by a compress task (`--then`, hint acceptance) is not compressed again. Before, a plain `set` only got search keys and stayed uncompressed.
1. `python _echo/echo.py bundle upgrade`.
2. If the compress bundle is installed: the runner must run (`python _echo/echo.py run runner status`) for knowledge to be compressed; tell the user.
