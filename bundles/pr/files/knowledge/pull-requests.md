*

## pr
commit -> `python _echo/echo.py run pr open --title "<title>" --body "<what+why>"`
pr open: runs project PR checks, pushes, opens PR
check fails: fix per output; rerun `pr open`
!git push branch; !gh pr create by hand; pre-push blocks
gh account: `{"pr": {"gh_user": "NAME"}}` in main checkout `_echo/config.json` -> gh + push as NAME (GH_TOKEN); `gh auth switch` never
