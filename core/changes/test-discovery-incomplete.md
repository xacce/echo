bump: patch
`echo test --list` marks an item for a module that failed to import with `"incomplete": "module did not import"`, so adapters and consumers know discovery was partial while the item still runs as the failing test.
