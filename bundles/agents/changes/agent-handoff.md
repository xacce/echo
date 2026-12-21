bump: major
The machine client supervises calls across quota and network interruptions. It reserves a
successor before requesting a note, transfers visible history and returns the final log and
hops under one echo session. Machine settings network_retries (2), note_seconds (90) and
output_chars (16000 per tool result) control recovery. The broker and clients now require contract 3
and the calls store uses format 3.
For an existing format 1 or 2 store, finish or recover active calls and let reservations expire with the
previous set. Stop all runners and clients sharing ECHO_HOME. Update every project and its clients and
runner together, then run `python _echo/client/echo.py agents upgrade --stopped` once before restarting.
Sessions, quotas and journals are preserved; fresh installations need no upgrade.
Session inputs, notes, portable history and recovery diffs can contain project data and live
in the clone's agents logs store. The shared journal records paths and decisions only.
