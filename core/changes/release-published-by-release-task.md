bump: patch
`versions make` in the echo repo publishes the version its release task made: the local unit contributes to
`versions:published` and runs the tree-internal `echo.publish` entry point (`client.py --from TREE --publish VERSION
COMMIT`) for exactly that version and commit (validated `X.Y.Z`, carried in argv and never in the environment or
through `echo release`), with `GH_TOKEN` of pr's `gh_user`. So `echo release` keeps its owner's gate and has no
publication shortcut; `echo-install` and `problems send` keep theirs. A tag on origin at another commit (peeled for
annotated tags) is refused before publication; only gh's `release not found` diagnostic counts as absent and other
lookup errors propagate. Published already is success; only missing assets (without `--clobber`) and failed upload
placeholders (selectively with `--clobber`) are uploaded, and a complete draft is published before success; failures
keep their cause without the token.
