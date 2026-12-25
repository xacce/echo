bump: patch
agents: a choice waits up to 20 seconds (was 5) for a slower agent before it goes to one that is ready, so a slow CLI
(opencode answers in about 12 seconds) keeps its priority. With an agent that hangs, a call starts up to 15 seconds later.
