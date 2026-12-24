bump: patch
When agents confirms a login change, the runner logs `session-account-changed` and starts a fresh session in the task checkout with the full task, pending message and instructions to inspect existing work. Other refusals keep the usual retry behaviour.
