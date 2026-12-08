bump: minor

# Sessions for codex and opencode; tasks and matt-flow on areas

- agents 6: codex and opencode continue their sessions too (`codex exec resume ID`, `opencode run --session ID`);
  codex's session id is read from its log, its chat is its transcript under `~/.codex/sessions`; opencode's
  running commands are read from its database. On Windows the CLIs are also found where the codex and opencode
  desktop apps keep them, without PATH.
- runner 3: learns codex's session id while the agent runs; a stuck check sees a codex or opencode command still
  running.
- tasks 5: the tag `tasks` became the area `tasks` (knowledge and the `tasks` skill on it). Map it on install if
  your project has its own area for this: `bundle install tasks --area tasks=<yours>`.
- matt-flow 2: the tag `plan` became the area `tasks.plan`, a child of `tasks`; it includes catalog.

Nothing to do by hand: `bundle upgrade` moves the knowledge and skills. Hints you wrote for tag `tasks` or `plan`
stay on those tags; move them with `hint` if you want them on the areas.
- core: `bundle upgrade` removes a bundle's old tags and areas after it updates the bundle's knowledge, so a tag
  the new version no longer uses is not kept as "still used".
