bump: patch

Bundle `agents` 16: off PATH on Windows, codex is the newest of its copies: the one in LOCALAPPDATA\OpenAI\Codex\bin and
the one in the codex app's Store package (found through the user's package registry; WindowsApps cannot be listed).
The app updates only its package copy: before, echo ran the old LOCALAPPDATA one, which knew no newer models.

    python _echo/echo.py bundle upgrade
