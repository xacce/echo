bump: minor
Load accounting is off by default: the tests setting `load_cap` defaults to 1, so speed limits and run budgets are not scaled by the machine's load, and no "limits unscaled" line or psutil problem is reported. A project that wants the old behaviour sets `load_cap` to 5 (the most a limit grows under load). The settings schema changed, so the unit's api rises to 2.
