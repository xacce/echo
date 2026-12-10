problems

problems: red flags of echo machinery (runner, matt-flow...); Studio shows open ones red on top
list: `python _echo/echo.py run problems list` (`--all` closed too, `--echo` only echo's); add: `run problems add "text" --source S --task ID`
close: only when user says / saw to it: `run problems close ID` | `--all`
python: `import problems; problems.add(text, source=..., task=...)`; kept in main checkout `_echo/problems/problems.db`
echo's own failures: `run problems add "text" --source S --echo [--kind K]`; no secrets, paths, project data in the text; kind = what failed, same for every occurrence, titles the report (default: first line of the text)
`run problems send` previews one report per open unsent echo problem (project name, echo + bundle versions, python/OS, text, task) and the ids; redacted: own folders, home, token shapes; other paths and the project name go as they are, the owner reads the preview
`send --yes IDS` sends exactly those ids via gh (comment on an open issue of the same title, else a new one): owner's terminal, or ECHO_OWNER=1 when the owner told the agent to send; !send on your own
sent ones are marked, never sent twice; a problem closed before sending is not sent; repo: `_echo/config.json` `{"problems": {"echo_repo": "OWNER/NAME"}}` (default xacce/echo), `--repo` overrides
