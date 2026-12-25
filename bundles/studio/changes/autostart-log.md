bump: patch
Studio started by autostart under pythonw has no stdout or stderr: what `studio serve` prints or fails with, such as a taken port, is appended to Studio's log (`studio.log` in the machine studio log store) instead of being lost; failures before the server starts (a missing git, worktree, pin or core) reach the same log.
