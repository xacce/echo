# Long tasks for coding agents: how to split a feature and carry it across sessions

Research from 2026-12-07. Follows [task-management.md](task-management.md) (BMAD and Beads).
Question: a feature is too big for one agent session. How to split it into tasks, what files carry it from
session to session, who decides it is done, and what of this belongs in echo.

## What the sources agree on

1. **State lives in files, not in the context.** "The agent itself is amnesiac, but the filesystem isn't"
   (Osmani). Every source keeps a spec, a plan and a progress log in the repo, plus git history. A new
   session must be able to restart "from _only_ the ExecPlan and no other work" (OpenAI).
2. **One unit of work per session.** Anthropic: working "on only one feature at a time" was "critical to
   addressing the agent's tendency to do too much at once"; without it the agent tried to one-shot the app,
   ran out of context mid-feature and left half-built, undocumented code. Teams report the same: one task
   per session, bigger work split into stages linked by a handoff spec.
3. **The unit is a vertical slice, not a file or a repo.** "The best unit of work is often a
   consumer-visible scenario, not a repo or file tree" (Codex discussion). A slice crosses every layer it
   needs and ends in behaviour a human can check. Too small is also wrong: tasks that touch one file each
   lose the end-to-end check. BMAD keeps stories large ("most epics hold one to three stories"); build
   steps stay inside the story's plan and never become tickets.
4. **"Done when" is written before the code.** As commands and observable behaviour: "returns HTTP 200
   with body OK", not "added a HealthCheck struct" (OpenAI). Anthropic's generator and evaluator agree a
   "sprint contract" before each sprint (27 criteria for one sprint).
5. **The builder does not mark its own work done.** Agents "confidently praise" their output; a separate,
   skeptical evaluator is "far more tractable than making a generator critical of its own work"
   (Anthropic). BMAD: "A build never marks its own story done." Spec Kit: checklist items are
   reviewer-owned, implementation "must not silently self-approve them".
6. **The acceptance criteria are locked.** Anthropic keeps the feature list in JSON because "the model is
   less likely to inappropriately change or overwrite JSON files compared to Markdown files"; agents may
   only flip `passes`, and "It is unacceptable to remove or edit tests".
7. **Verify after every unit, fix before moving on.** OpenAI's Plan.md: "Stop-and-fix rule: if validation
   fails, repair before moving on." Anthropic: each session first runs a smoke test, because a new feature
   on a broken state "would likely make the problem worse". Each session ends in a clean, mergeable state.
8. **Discovered work goes to the list, not into the diff.** "Keep diffs scoped (don't expand scope)"
   (OpenAI); Beads links new work with `discovered-from`.

## Two levels, not one

All the working setups have exactly two levels that are tracked, and a third that is not:

| Level | What | Lives in | Size |
|---|---|---|---|
| Feature / epic | goal, non-goals, constraints, "done when", design | spec + living plan | days |
| Slice / story / milestone | one scenario end to end, own "done when" + verify commands | an entry in the task list | one session, one PR |
| Step | edit file X, run Y | the agent's own todo inside the session | minutes, never a ticket |

## The files

Same idea under different names:

| Role | Anthropic | OpenAI long-horizon | OpenAI ExecPlan | Spec Kit | BMAD |
|---|---|---|---|---|---|
| Target, non-goals, done-when | prompt | `Prompt.md` | Purpose / Big Picture | `spec.md` | epic/story spec |
| Design | planner's spec | `Plan.md` (architecture) | Plan of Work, Interfaces | `plan.md` | arch docs |
| Units of work + status | `feature_list.json` | `Plan.md` milestones | Progress checklist | `tasks.md` | `tickets.toml` |
| How to operate | prompt, `init.sh` | `Implement.md` | the plan's preamble | constitution | skills |
| Log, decisions, status | `claude-progress.txt` + git | `Documentation.md` | Decision Log, Surprises, Outcomes | — | `.memlog.md`, plan |

### The ExecPlan sections (OpenAI), the most complete living-plan format

Purpose / Big Picture; **Progress** (the only checklist; timestamped:
`- [x] (2025-10-01 13:00Z) step`, `- [ ] step (completed: X; remaining: Y)`); **Surprises & Discoveries**
(observation + evidence); **Decision Log** (decision, rationale, date/author); **Outcomes &
Retrospective**; Context and Orientation; Plan of Work; Concrete Steps; Validation and Acceptance;
Idempotence and Recovery; Artifacts and Notes; Interfaces and Dependencies. The four in bold are "not
optional". Milestones are "goal, work, result, proof", each "independently verifiable". Written for "a
complete beginner to this repository": full repo-relative paths, no "as defined previously", no links to
outside docs. Enabled Codex runs of 7+ hours; the long-horizon blog reports ~25 hours, ~13M tokens, ~30k
lines from one prompt.

### Session start and end (Anthropic)

Start: `pwd` → progress file → `git log --oneline -20` → task list, pick the top unfinished item →
`init.sh` → smoke test of what already works → only then new code.
End: commit with a descriptive message, update the progress file, leave a mergeable state.

### Handoff between sessions (Codex discussion)

Objective, exact git state (branch, SHA, PR), verified evidence vs unverified claims, blockers, remaining
steps, exact verification commands, a one-line continuation prompt. Every fact carries "a cheap
re-verification handle (a PR number, a file path, a query)": "The ledger tells me where to look; the
external system tells me what is true now." Write it before the likely compaction point, not at the end.
Progress notes should be distilled learnings, not transcripts (Anthropic's Pokémon example: 31 files of
transcript-like notes vs 10 files and a `learnings.md`).

## Verification and roles

- Anthropic V1: one agent, self-verifies end to end through browser automation (unit tests and `curl` were
  not enough).
- Anthropic V2: planner → generator → evaluator. The evaluator clicks through the app, has hard thresholds
  per criterion, and needed several rounds of prompt tuning ("Out of the box, Claude is a poor QA agent";
  it found issues and "talk[ed] itself into deciding they weren't a big deal"). Numbers: solo 20 min / $9
  with a broken core game vs harness 6 h / $200 working; DAW on Opus 4.6: 3 h 50 min, $124.70, of which QA
  was ~$10 and still found stubbed features.
- With Opus 4.6 the sprints were dropped and the evaluator ran once at the end; the planner stayed
  (without it the generator "under-scoped"). "Every component in a harness encodes an assumption about
  what the model can't do on its own": remove one at a time, measure.
- Codex users: "builder then simplifier then auditor" beats "builder then stop"; "Passing tests are
  necessary but nowhere near sufficient". Failure "early false closure": stopping on a passing local test.

## Context: reset or compaction

Anthropic's first harness needed fresh sessions rebuilt from files because compaction "doesn't always pass
perfectly clear instructions to the next agent", and Sonnet 4.5 had "context anxiety" (wrapping up early).
From Opus 4.5 on, one continuous session with auto-compaction was enough. The files are needed either way:
they are what a reset, a crash, a second agent or a human reviewer reads.

## Parallel agents

- Cursor (via Osmani): flat agents sharing files under locks became "risk-averse"; what worked was
  planners → workers that "don't coordinate with each other" → judges, each worker in its own git
  worktree, merging back by PR.
- Hierarchy beats flat, but "orchestrators tended to overstep" and do the workers' job.
- A human follows about 3–5 active sessions.
- Agentic PRs on GitHub: nearly 40% combined several tasks, and "too large" is a top rejection reason;
  one fleet's average PR fell from ~1,400 to ~850 changed lines after one task per agent.

## How long a task can be

METR's 50% time horizon (task length, in human time, an agent finishes half the time) doubled about every
7 months through 2025; the Q4 2026 update puts it at ~3.6 months on the combined suite. The 80% horizon is
much shorter than the 50% one. So a slice should sit well inside the 80% horizon of the model in use, and
the right slice size grows with each model; the harness should be re-checked on every new model.

## Failure modes to design against

Declaring the whole thing done early; marking a unit done without an end-to-end check; deleting or editing
tests to pass; scope creep in a diff; half-built work left without notes; goal drift through repeated
summaries; stale notes treated as truth; an evaluator talking itself out of its findings; retry loops on
the same root cause (add a circuit breaker); runaway cost.

## What fits echo

echo already has the pieces for the slice level: `pr start TASK` (branch per task), slots (a worktree per
running task, N parallel), the `tests` bundle (a PR needs its task's tests passed), `analysis-gate` (a
blocking problem on a changed line stops the PR), `agents` (`run agents call|batch` for a separate
reviewer), tags/areas (`prompt` gives the task its knowledge). What is missing is the feature level and the
task list. Proposal for a `tasks` bundle:

1. **Files in the repo, per feature:** `tasks/<feature>/spec.md` (goal, non-goals, constraints, done when),
   `tasks/<feature>/plan.md` (living plan: Progress with timestamps, Decision Log, Surprises, Outcomes),
   `tasks/<feature>/tasks.json` (the slice list). JSON for the list, markdown for the prose, as Anthropic
   does.
2. **A slice entry:** `id`, `title`, `done_when` (observable behaviour), `verify` (commands), `after`
   (ids), `tags`, `areas`, `status`, `from` (discovered-from). `tags`/`areas` feed `prompt`, so a slice
   comes with its knowledge.
3. **One slice = one session = one `pr start` branch = one slot = one PR.** Steps inside a slice are never
   entries. Size limit by the existing line checks (`file-limits`) and a PR diff limit.
4. **`run tasks ready`:** slices whose `after` are merged and that no slot holds. Claiming = `pr start`
   (slot reserve), so two agents never take the same slice.
5. **Status is set by scripts, not by the builder:** `open` → `in-pr` on `echo:post-pr` → `done` when the
   PR is merged (the `merge` flow). A pre-commit check: on a task branch, the builder's commit may not
   change its slice's `done_when`/`verify` or any `status` (the "only flip `passes`" rule, kept by a
   script, in echo's style).
6. **Reviewer separate from builder:** before merge, `run agents call` a reviewer with the slice's
   `done_when` and `verify`; its blocking findings go through `analysis-gate`-like blocking.
7. **Discovered work:** `run tasks add --from <id>` instead of widening the diff. Rules learned on the way
   keep going to hints, as now.
8. **Knowledge for tag `feature`:** the session ritual (read spec, plan Progress, `git log`; run the
   slice's `verify` and the feature's smoke test before new code; at the end update Progress and Decision
   Log, commit, `pr open`). Tag `code` keeps the branch rules.
9. **Feature level stays human-owned:** spec and the slice list are written by a planner session and
   approved by the user before the first `pr start`; the feature is closed by the user after the last
   slice, with Outcomes & Retrospective in the plan.

## Sources

- https://anthropic.com/engineering/effective-harnesses-for-long-running-agents
- https://anthropic.com/engineering/harness-design-long-running-apps
- https://claude.com/resources/articles/harnessing-claudes-intelligence
- https://developers.openai.com/cookbook/articles/codex_exec_plans
- https://developers.openai.com/blog/run-long-horizon-tasks-with-codex
- https://github.com/openai/codex/discussions/13287
- https://addyosmani.com/blog/long-running-agents/
- https://github.github.com/spec-kit/ (and `reference/agentic-sdd.html`, `cheat-sheet.html`)
- https://metr.org/blog/2025-03-19-measuring-ai-ability-to-complete-long-tasks/
- https://metr.org/blog/2026-11-20-q4-2026-capability-update/
- https://arxiv.org/pdf/2509.14745 (agentic PRs on GitHub)
- https://foojay.io/today/context-is-a-budget-ai-coding-agents-team-process/
- https://curiosive.com/blog/breaking-large-features-into-slices-ai-coding-agents-can-finish
- https://dev.to/ordewell/how-big-should-a-task-be-in-an-agent-plan-5f2p
- https://alexmarquardt.com/ai-tools/agent-fleet-token-efficiency/
- https://claude.com/blog/how-and-when-to-use-subagents-in-claude-code
