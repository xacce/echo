bump: minor
The optional upkeep unit adds `upkeep run`. It submits a portion of the configured dev branch through upkeep-tasks and exits. Nothing runs on a timer. Existing projects keep their settings.

Set up the Upkeep slots and script instance described by upkeep-tasks. Add upkeep to the project's requirements and set `configure.upkeep.validators` to an array of installed validator names. It defaults to an empty list. `configure.upkeep.lines` defaults to 500 lines across all validators, including context. Unknown or ambiguous names stop the run before submission.

Use `upkeep run --dry-run` to preview the JSON report without making tasks or advancing coverage. Each pick gives the validator, paths with inclusive line ranges, and the reasons for the selection. A real submission adds the scan id. Read its progress with `upkeep-tasks result ID`. The next run collects answers and skips outstanding work, including the content a scan actually read if dev advanced. After an interruption upkeep recovers created tasks by key and replans unsubmitted work using current settings.

Upkeep reads tracked regular text files on dev, using origin when present. On first use the most recent 64 first-parent commits seed change priority. Earlier code starts in the unseen backlog. Subsequent runs process all new commits. Newest edits go first with up to two lines on either side. About a fifth of each share goes to older code, unseen first and then the least recently checked under a different validator version. A single-line share rotates to old code every fifth turn.

The clone store `upkeep:memory` keeps content fingerprints for individual line occurrences. It follows them across edits and renames and retains earlier revisions for reverts. Context may accompany a new edit again. Script and prompt validators are versioned by their passport, script or prompt, and individual project settings. A successful scan that explicitly excludes a path from coverage skips that file until its path, content or validator version changes. Unchecked errors remain eligible. Removing memory makes code eligible again.

The report's `review` list names locations changed by three consecutive upkeep repairs. They stay out of automatic selection until an outside edit there. The list is also kept in the clone store's state.json.
