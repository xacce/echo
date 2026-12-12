bump: patch

Bundle `tests` 15: a run without psutil says so and records one problem. A machine that got echo by `git pull`
never ran `run tests deps`, so psutil was missing: `run tests run` left every speed limit unscaled and said
nothing. Now such a run prints one line (limits are not scaled by load, run `python _echo/echo.py run tests
deps`) and records the problem "tests: psutil is missing" once while it is open; the problem closes by itself
once psutil is importable again.

    python _echo/echo.py bundle upgrade
