bump: major
Run every task through the agent client. Release the worker while awaiting admission or quota reset and restore the retry deadline after a restart. Changing the selection starts a fresh session with the full task. Resumes preserve the original input for finish steps.
