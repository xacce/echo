bump: minor

agents 13, runner 22: each run records what its agent spent (tokens in, out, reasoning, cache read and write; cost when the backend tells it) into the run's column `spend`: opencode from its database, claude from its transcript, within the run's time. `run runner spend [ID] [--json]` sums them per run with its round, per task, per model and in all; ID heading a chain counts its members. Codex and script runs record nothing; runs before runner 22 have nothing. Nothing to do on upgrade: the column is added on the runner's next start.
