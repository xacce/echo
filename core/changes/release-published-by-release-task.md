bump: patch
`versions make` in the echo repo publishes the version its release task made: the local unit contributes to
`versions:published` and runs the tree-internal `echo.publish` entry point (`client.py --from TREE --publish VERSION
COMMIT`) for exactly that version and commit (validated `X.Y.Z`, carried in argv and never in the environment or
through `echo release`), with `GH_TOKEN` of pr's `gh_user`. A login failure keeps the account error without raw
credential output. Every `gh release` call uses `--repo` derived from origin, so `GH_REPO` cannot redirect it. So
`echo release` keeps its owner's gate and has no publication shortcut; `echo-install` and `problems send` keep theirs.
A tag on origin at another commit (peeled for annotated tags) is refused before publication; only the standalone gh
`release not found` diagnostic counts as absent and other lookup errors propagate. Artifact zips have fixed Unix
metadata and POSIX path order across platforms; retained assets are verified against the signed manifest before
publishing and a mismatch stops it. Repairs of one tag are serialized; missing assets upload without `--clobber`,
failed placeholders are replaced separately and selectively with `--clobber`, and a complete draft is published
before success; failures keep their cause without the token.
