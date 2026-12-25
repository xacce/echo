bump: patch
When a project disables `agents:agent-files` (including `echo-install init --light`), Claude tasks receive echo's
session context in the first prompt. Projects with agent files enabled still use the SessionStart hook.
