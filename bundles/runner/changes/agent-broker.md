bump: minor
Each runner starts a broker service. The first service to take the machine lock serves agent clients.
Other services take over when the holder exits. Agent processes stay with their callers.
