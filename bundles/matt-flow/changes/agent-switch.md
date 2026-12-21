bump: major
Use agent_tags and model_tag in plans, type defaults for checks and scripted steps, and the client for filtering findings.
Update plans' model entries to use `{"model_tag":"medium","agent_tags":["local"]}`; each instance must carry
every requested tag. Update merge rules to `model_tags` entries with `glob` and `model_tag`, set
`merge.default` to a model tag, and use `findings_model_tag` and `findings_agent_tags` for findings.
