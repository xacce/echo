bump: minor
agents call --config FILE selects a machine instance and model, runs the agent and returns a JSON result.
Configure agents.instances and optionally agents.models in ECHO_HOME/settings.json. The default models cover
high, medium and low. Use agents journal [--task ID] [--last N] for decisions and agents status for capacity.
Existing calls keep their current behavior.
