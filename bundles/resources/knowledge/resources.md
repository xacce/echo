*

## code
resources: one collector per machine (`resources serve`, a runner starts it, the lock of `resources:runtime` elects it); its settings are the machine's (ECHO_HOME/settings.json), never a project's local configure (ignored, said once; read raw so a broken local configure cannot stop it)
stops cleanly when its runner closes its stdin (`ECHO_STOP_ON_STDIN`), on POSIX SIGTERM, or when its runner process dies: history flushed and closed, endpoint removed, lock released
read it: `python _echo/client/echo.py resources snapshot [--json]`; in code from any unit that requires resources: `from echo_ext.resources.api import snapshot; snapshot(api)` (the reader reaches resources' own stores itself)
snapshot 1: `values` and `resources` name -> {value, unit, interval, source, quality, reason}; a gap (pending, missing) is null with its reason, never 0; ok/partial/stale carry a number; `collector` {pid, birth, epoch, unit_api}; `stats` {written, buffered, lost}; new keys arrive, old meanings never change; another protocol or snapshot version is refused with both numbers
one poll for every reader, native counters, no external utility; a source that breaks loses only its own values (its last ones, marked stale); a read never waits for the poll or the history write, and a reader coming back to an idle collector wakes it
history: `ECHO_HOME/state/resources/history/samples.jsonl`, a `start` record per collector epoch, its samples, an `end` record on a clean stop; scratch, so a format change empties it; `runtime` holds the lock and the endpoint and is never scratch
