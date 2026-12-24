bump: patch
agents: a CLI whose availability check is slow (OpenCode on Windows: about 12 s a command) is no longer refused as
"health failed (TimeoutExpired)". A check command has 30 s; instances are checked at once, and a choice waits at most
5 s for a slow one while another instance is ready. A hung CLI is stopped with its whole process tree.
