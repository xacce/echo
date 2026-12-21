bump: patch
The `python` adapter fails `list` when `git ls-files` fails (an invalid GIT_DIR or a Git index read error) instead of returning `[]`; a successful empty listing is still valid.
