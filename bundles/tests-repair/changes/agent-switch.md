bump: major
Route repair steps to tagged script instances and model tasks through the agent client.
For tests-repair, set `agent_tags` to `["tests-repair"]` for the script itself. The tasks upgrade (format 1
to 2) and echo 1 import archive its `work_tier` and list the unfinished tasks that used it. For each, set
`work_model_tag` and any `work_agent_tags` that the generated work must require; for example, replace
`work_tier=senior` with `tasks field ID work_model_tag high` and use
`tasks field ID work_agent_tags '["work"]'` to restrict the account. Omitting `work_model_tag` selects
`medium`. Review the old assignments with `tasks log ID`.
