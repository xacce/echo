bump: major
Replace tiers and direct agent fields with agent_tags and model_tag. Copy type defaults when creating tasks and validate selections on release. Store format 2 archives retired fields in the task log and records each run's selection for recovery.
Also remove `tasks.tiers` and `tasks.type_agents` from the project configuration. A type can supply defaults
in `tasks:types` or in `tasks.type_tags`, for example `{"owner-check":{"model_tag":"review"}}`. Replace
`own_model` on command types with the matching `agent_tags` and omit the model tag. Run `echo-install use` to
upgrade the clone's tasks store from format 1 to 2; this archives the old tier, agent, model, effort and
fallback values in each task's log, including completed tasks. Importing an echo 1 database does the same.
Set pending tasks' tags explicitly before restarting, e.g. `tasks field ID model_tag high`; type defaults apply
to new tasks. For pending `compress` and `keys` tasks, set `model_tag` to `text` (both disable tools).
