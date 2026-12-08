bundles

bundles/<name>/bundle.json and files/{checks,scripts,knowledge,skills,claude-skills}/.

## code
Any change to a bundle needs its version bumped (the PR check fails otherwise) and a migration saying `python _echo/echo.py bundle upgrade`. Bundle knowledge: area * or an area the bundle declares (consumers remap it with --area), one file per topic; two bundles never deliver the same file. A bundle with knowledge or skills includes catalog. Then `python echo.py install .` and `python _echo/echo.py bundle upgrade` here.
