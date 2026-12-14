bump: minor
Services get a stop request on their stdin: the runner starts each one with a pipe (`ECHO_STOP_ON_STDIN=1`) and closes
it when it stops them, so a service that reads it ends cleanly, writing what it keeps, within `GRACE_SECONDS`; one that
does not is terminated as before. A runner that dies closes the pipe too.
