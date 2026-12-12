bump: minor
`python _echo/echo.py bundle upgrade`. catalog: an agent commit may not change _echo/knowledge, _echo/areas or _echo/tags (rules go in as `hint add`, the owner accepts them in the base branch); a hint or request is applied only by the change made with `--ref <id>` (`set`, `area|tag add`), `hint resolve` only rejects.
