bump: patch
If a contribution exits during import, `Point.handlers()` still returns all handlers in order. Calling the affected handler raises `EchoError` with its contribution ID and exit code. Other handlers remain usable.
