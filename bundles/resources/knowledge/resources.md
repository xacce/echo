*

## code
resources: one collector per machine (`resources serve`, a runner starts it, the lock of `resources:runtime` elects it); its settings are the machine's (ECHO_HOME/settings.json), never a project's local configure
read it: `python _echo/client/echo.py resources snapshot [--json]`; in code from any unit that requires resources: `from echo_ext.resources.api import snapshot; snapshot(api)` (the reader reaches resources' own stores itself)
snapshot 1: `values` and `resources` name -> {value, unit, interval, source, quality, reason}; a gap is null with its quality, never 0; `collector` {pid, birth, epoch, unit_api}; `stats` {written, buffered, lost}; new keys arrive, old meanings never change; another protocol or snapshot version is refused with both numbers
one poll for every reader, native counters, no external utility; a source that breaks loses only its own values (its last ones, marked stale); a read never waits for the poll or the history write
history: `ECHO_HOME/state/resources/history/samples.jsonl`, a `start` record per collector epoch, its samples, an `end` record on a clean stop; scratch, so a format change empties it; `runtime` holds the lock and the endpoint and is never scratch
