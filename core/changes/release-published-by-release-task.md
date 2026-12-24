bump: patch
`versions make` in the echo repo publishes the version its release task made: the local unit contributes to
`versions:published` and runs the tree's own `release publish VERSION COMMIT` entry point for exactly that version and
commit (validated `X.Y.Z`, carried in argv and never in the environment), with `GH_TOKEN` of pr's `gh_user`. So
`echo release`, `echo-install` and `problems send` keep their owner's gate. A tag on origin at another commit (peeled
for annotated tags) is refused before publication; only a confirmed missing GitHub Release is absent, other lookup
errors are failures. Published already is success; only missing assets are uploaded without `--clobber`; failures
keep their cause without the token.
