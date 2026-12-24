bump: patch
`versions make` in the echo repo publishes the version its release task made: the local unit contributes to
`versions:published` and runs the tree's own `release VERSION` for exactly that version and commit, with `GH_TOKEN` of
pr's `gh_user`. The consent (`ECHO_RELEASE_CONSENT`) is for that one publication and is dropped by `release` before any
child, so `echo release`, `echo-install` and `problems send` keep their owner's gate. Published already is success;
missing assets are uploaded; failures keep their cause without the token.
