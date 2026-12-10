problems

problems: red flags of echo machinery (runner, matt-flow...); Studio shows open ones red on top
list: `python _echo/echo.py run problems list` (`--all` closed too, `--echo` only echo's); add: `run problems add "text" --source S --task ID`
close: only when user says / saw to it: `run problems close ID` | `--all`
python: `import problems; problems.add(text, source=..., task=...)`; kept in main checkout `_echo/problems/problems.db`
echo's own failures: `run problems add "text" --source S --echo`; `run problems send` shows one report per problem (project, echo version, text, task) for echo's repo, `--yes` sends via gh (owner's word only; `--repo OWNER/NAME`); sent ones are marked, never sent twice
