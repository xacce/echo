bump: minor
A task waiting for an agent now says why in its runner wait text and `tasks status`, and `runner status` shows the same short reason for limits and waits with no release time, e.g. `busy: matt-flow 1/1 (max_parallel)`, `limit until 14:05`, or `no instance has tags matt-flow`. The reason is recovered with the wait after a runner restart; the retry deadline is unchanged.
