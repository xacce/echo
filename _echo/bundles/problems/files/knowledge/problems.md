problems

problems: red flags of echo machinery (runner, matt-flow...); Studio shows open ones red on top
list: `python _echo/echo.py run problems list` (`--all` closed too, `--echo` only echo's); add: `run problems add "text" --source S --task ID`
close: only when user says / saw to it: `run problems close ID` | `--all`
python: `import problems; problems.add(text, source=..., task=...)`; kept in main checkout `_echo/problems/problems.db`
echo's own failures: `run problems add "text" --source S --echo` (no secrets, paths, project data in the text); `run problems send` previews one report per open unsent problem (project, echo version, bundle versions, python/OS, text, task; paths and token shapes redacted) and its ids; only after the owner read it: `send --yes IDS` sends exactly those ids via gh (comment on an open issue of the same title, else a new one); !send on your own
sent ones are marked, never sent twice; a problem closed before sending is not sent; repo: `_echo/config.json` `{"problems": {"echo_repo": "OWNER/NAME"}}` (default xacce/echo), `--repo` overrides
