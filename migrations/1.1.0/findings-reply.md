bump: patch

agents 12: a `"tools": false` job on opencode runs with `--format json`, and `agents.reply(job)` reads its answer: the text parts only, not the terminal's banner and tool lines. Other backends: the whole log, as before.

matt-flow 28: the findings filter takes its answer through `agents.reply`. Before, an opencode filter that said nothing left its banner (`> build · MODEL`) in the field `findings_selected` and in the work's prompt as notes from the others. With agents older than 12 it reads the log as before.
