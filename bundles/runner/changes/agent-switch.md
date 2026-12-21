bump: major
Run every task through the agent client. Release the worker while awaiting admission or quota reset and restore the retry deadline after a restart. Changing the selection starts a fresh session with the full task. Resumes preserve the original input for finish steps.
Remove `runner.limit_minutes` from the project settings. For limits with an unknown reset time, set
`agents.retry_seconds` on the machine to the desired number of minutes multiplied by 60 (e.g. 15 minutes
becomes 900 seconds).
