bump: minor
The optional upkeep-auto unit has the runner call `upkeep run` by itself. It is off by default, and existing projects see no change.

To opt in, set up upkeep first (its Upkeep slots, script instance and `configure.upkeep.validators`), add upkeep-auto to the project's requirements and set `configure.upkeep-auto.enabled` to true. `configure.upkeep-auto.interval` is the seconds from one call's start to the next (default 3600). `configure.upkeep-auto.per_day` is the calls started in any 24 hours at most (default 4, 0 for no limit). Restart the runner afterwards: services read their settings once.

The service `upkeep-auto:serve` decides nothing about what to check. Each call's answer goes to the runner's log `service-upkeep-auto-serve.log`. An unfinished upkeep chain does not stop the calls: upkeep skips what is already being checked. A failed call is logged, counts toward `per_day`, and the next one comes at the next interval. A call running for an hour is stopped. The start of each call is kept in the clone store `upkeep-auto:runs`, so a restarted runner waits out the interval instead of calling again.
