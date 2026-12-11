*

## tests
ARC runs tests at a commit on the slots tagged ARC and says per test whether it passed: `python _echo/echo.py run arc request --commit C --id ID`, `run arc list`; a task waits for it as a task of the type `arc` (`run arc --help`: its fields and the script it calls with the results)
