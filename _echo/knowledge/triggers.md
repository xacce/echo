triggers

echo_lib/triggers.py; checks live in bundles/*/files/checks/.

## code
A check is a Python script run from the repo root: exit 0 = OK, its output = the error. git:<hook> triggers run from hook stubs (respect core.hooksPath; exit 0 when the checkout has no _echo/echo.py). echo:pre-pr / echo:post-pr run from bundles/pr/files/scripts/pr.py.
