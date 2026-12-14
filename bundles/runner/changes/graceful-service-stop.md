bump: minor
Services can opt into a clean stop on their stdin: a `runner:services` contribution with `stop: stdin` is started with a
pipe on its stdin and `ECHO_STOP_ON_STDIN=1` (the point's schema grows, runner api 4); the runner closes that pipe when
it stops it and the service ends by itself within `GRACE_SECONDS`. A service that does not opt in keeps an empty stdin
and is terminated as before; every stop now shares one `STOP_SECONDS` budget, after which whatever still runs is
killed. A runner that dies closes the pipe too.
