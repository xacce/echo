bump: minor
The optional upkeep-tasks unit checks selected files and ranges on dev and sends every finding through a low-priority matt-flow chain. Existing projects keep their slot settings.

To opt in, give the desired slots the Upkeep tag in configure.slots.tags, for example {"Work":[1,2],"Upkeep":[2,3]}. A slot can carry both tags. Keep the existing matt-flow script instance and add a script instance with tags ["upkeep-tasks"] and command "upkeep-tasks session" to the machine's agents registry. Set its max_parallel to the number of scans it may run together.

Run `upkeep-tasks start FILE.json [--key PICK]` to submit and release a scan. Use - for stdin. A pick looks like
`{"entries":[{"path":"src/a b.py","ranges":[[10,20],[31,32]]},{"path":"src/lib.py","ranges":null}],"validators":["names"]}`.
Use one entry per file, with paths relative to the project root and inclusive line numbers starting at one. Use the same key to retry submission of the same pick. The answer gives the scan id.

Optionally supply a full Git commit id with `--expected-commit SHA`, the JSON field `expected_commit`, or the Python keyword `expected_commit` on `upkeep.start`. The selection retains this commit. Before validation the scan compares the selected files at that commit with the checkout on dev. Changes elsewhere are fine. If any selected file changed, the scan finishes as done without calling validators or starting repairs. Its result has `stale: true`, a null checked commit and `not checked` for every pair. Select again against current dev. Omitting the commit keeps the original behavior of checking the supplied coordinates on the latest dev.

`upkeep-tasks result ID` returns the scan status, checked commit, unchecked reasons, outcomes by entry and validator, and, for repairs, the work and land ids and statuses. A clean scan ends without a PR. An incomplete check retries missing validators once and keeps findings from both attempts. A changed scan input is restored before retrying. An unsafe retry or another incomplete answer blocks the task. Filtered files remain not checked. Work runs `upkeep-tasks check WORK_ID` after committing and writing the result. A line such as `false 2: this is a quoted example in the manual` explains finding 2. A wholly false report needs no commit or PR. Outcomes are clean, fixed, false or not checked. Pending findings remain not checked until work is verified. For a fixed entry check land_status for done before recording it as landed.

A picker requiring upkeep-tasks can import `upkeep` from `echo_ext.upkeep_tasks` and call `upkeep.start(api, entries, validators, key=...)` for the integer id and `upkeep.result(api, id)` for the same result object.

A picker running as a task can read its own submissions and their repair results. Findings from rechecks keep their numbers and appear in the fixed and false lists. A repair must change the tree where the finding was observed and recheck the surviving file with the same validator. A finding on the same tree still needs a fix or an explanation even when the next run omits it.

Resuming an incomplete scan at the same commit keeps earlier findings. A validator name shared by multiple handlers makes the scan incomplete. Group findings count against the selected inputs even when reported at another path. Rechecks cover the full files behind additional findings, including reverted files. A different violation on a previously explained line needs its own explanation or fix.

A repair chain never starts with matt-flow's critic, whatever the project's setting `critic`.

The upkeep unit can reconcile a clone's submissions across task scopes with `picker_result(api, id, key)`. This requires the matching picker key and scan id and returns status, coverage and the identity of the installed set used for validation. Ordinary `result` access remains scoped. On case-insensitive repositories the expected-commit guard also checks the previous spelling of deleted and renamed paths.
