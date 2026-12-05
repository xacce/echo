*

## tests
Tag every test with framework categories (C#: [Category("fast")]). Speed, exactly one: fast, slow, very-slow. Load, optional: cpu-, gpu-, disk- low|mid|high (none = low). perf: proves performance. exclusive: runs alone. Run: `python _echo/echo.py run tests run [--tag T] [--not T] [--task]`; tests passed on the same code are not run again. `run tests list` shows tags, state, runs. Details: `run tests --help`.

## code
New or changed tests need their tags. Before `pr open`: `python _echo/echo.py run tests run --task` on committed code; `pr open` refuses while the task's tests have not passed.
