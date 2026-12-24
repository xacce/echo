bump: patch
The runner retries admission once after a login change so a returning account can resume its session. If agents confirms the switch again, the runner logs `session-account-changed` and starts a fresh session in the task checkout with the full task, pending message and instructions to inspect existing work. Other refusals keep the usual retry behaviour.
