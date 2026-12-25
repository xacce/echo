bump: patch
A resume with two known, different logins returns `no_candidate` with `reason` set to `session_account_changed` before any handoff. An unverified login or quota wait does not report an account change.
