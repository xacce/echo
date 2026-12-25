bump: patch
agents: an agent that answered in time during a handoff and then had to be stopped keeps its answer when the stop is
slow (seconds on a loaded Windows machine). The stop used up the time for the handoff note, the answer could not be
read any more, and the finished work was given to the next agent and done again.
