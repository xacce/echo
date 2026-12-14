bump: minor
The runner now follows a task across agent handoffs within one run. It monitors the
current agent's log and records the final log and combined usage. The agent client
applies the runner's network_retries setting on each instance before trying another
eligible agent. This requires agents API 5.
