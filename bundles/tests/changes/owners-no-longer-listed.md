bump: patch
`tests owners` reads the adapters' list and marks catalog ids no adapter lists any more `(no longer listed)` (`listed: false` in `--json`) instead of showing them as if they existed. `tests owners base` drops base.json's gone ids when it adds the new ones. A failing adapter is an error and drops nothing.
