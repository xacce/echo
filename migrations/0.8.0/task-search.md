bump: minor
New: `search WORD [WORD]` (catalog) prints the knowledge matching one or two words from every area and tag, best first, weak matches cut; `keys` writes search keys for changed knowledge with a cheap model (`--backend`/`--model`, default claude haiku; needs the `agents` bundle) into `_echo/search/keys.json`; `stats` shows searches, searches that found nothing, sections no search found. `index.md` and the skill `echo` tell agents to search when unsure of the area.
1. `python _echo/echo.py bundle upgrade`.
2. If the `agents` bundle is installed: `python _echo/echo.py keys`, commit `_echo/search/keys.json`. Without it search still works by area and tag names and text.
