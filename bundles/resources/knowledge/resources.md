*

## code
resources: one collector per machine (`resources serve`, a runner starts it, the lock of `resources:runtime` elects it); it runs with the settings of the project whose runner started it
read it: `python _echo/client/echo.py resources snapshot [--json]`; in code: the exported `api` module, `snapshot(api.of("resources"))`
snapshot: `values` name -> {value, unit, interval, source, quality, reason}; a gap is null with its quality, never 0; `resources` is what the machine offers (cpu.logical today); new keys arrive, old ones never change meaning
one poll for every reader, native counters, no external utility; a read never waits for the poll or for the history write
