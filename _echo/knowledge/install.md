install

echo_lib/install.py, echo_lib/versions.py, VERSION, migrations/.

## code
echo is installed into this repo: _echo/ holds a copy of echo.py, echo_lib/, bundles/, VERSION, released migrations. After changing them: `python echo.py install .`; the pre-commit check fails while the copy is stale. Projects update with `install` then apply `python _echo/echo.py migrations`.
