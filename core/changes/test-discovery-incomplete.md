bump: patch
`echo test --list` marks an item for a module that failed to import or raised `unittest.SkipTest` at import with `"incomplete"`, so adapters and consumers know discovery was partial while the item still runs as the failing test; an ordinary skipped method stays complete.
