"""Studio's commands: `echo.py studio <command>`.

  start [--force]   Studio runs, its contract not older than this set's (starts or replaces it; --force: replaces
                    it anyway); registers autostart unless the machine setting `autostart` is false
  open              start, then open the page in the browser
  status            does Studio answer: its contract, version and address
  stop              ask Studio to exit (autostart brings it back at the next logon)
  remove            stop Studio and remove its autostart entry; its data stays
  serve [--port N]  run the server in this process (what autostart and start run)
  feed <unit> <command> [args]
                    what Studio reads from a project: the unit's command with --json, or {"absent": unit} when
                    this project's set has no such unit

Address: http://echo.localhost:<port> (default 4747; also http://echo.localhost when port 80 is free); 127.0.0.1
only. Runners beat to it every 10 s; one gone for 30 s is shown as not running and stays until forgotten. Data: the
machine stores studio:runners (studio.db) and studio:log. Machine settings (ECHO_HOME/settings.json, "studio"):
port, autostart, enabled (false: runners leave Studio alone).
"""
import argparse
import json
import webbrowser

from . import autostart, beacon


def _args(argv, prog: str, *flags) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog=f"studio {prog}")
    for name, kw in flags:
        p.add_argument(name, **kw)
    return p.parse_args(argv)


def start(api, argv) -> int:
    a = _args(argv, "start", ("--force", {"action": "store_true"}))
    print(beacon.start(api, force=a.force))
    return 0 if beacon.health(api) else 1


def open(api, argv) -> int:  # noqa: A001 - the command's name
    _args(argv, "open")
    msg = beacon.start(api)
    if not beacon.health(api):
        print(msg)
        return 1
    webbrowser.open(beacon.url(api))
    print(beacon.url(api))
    return 0


def status(api, argv) -> int:
    _args(argv, "status")
    h = beacon.health(api)
    if not h:
        print(f"Studio does not answer on port {beacon.port(api)}")
        return 1
    print(f"Studio (contract {beacon.contract(h)}, {str(h.get('version'))[:12]}) runs at {beacon.url(api)}, "
          f"pid {h.get('pid')}")
    return 0


def stop(api, argv) -> int:
    _args(argv, "stop")
    print("asked Studio to exit" if beacon.call(api, "/api/exit", {}) else "Studio does not answer")
    return 0


def remove(api, argv) -> int:
    _args(argv, "remove")
    beacon.call(api, "/api/exit", {})
    autostart.remove()
    print(f"Studio stopped and its autostart removed; its data stays in {api.store('runners').path}")
    return 0


def serve(api, argv) -> int:
    from .server import serve as run
    a = _args(argv, "serve", ("--port", {"type": int}))
    return run(api, a.port)


def feed(api, argv) -> int:
    if len(argv) < 2:
        raise api.EchoError("usage: studio feed <unit> <command> [args]")
    unit, command, *rest = argv
    if unit not in {u.name for u in api.units()}:
        print(json.dumps({"absent": unit}))
        return 0
    return api.run(unit, command, [*rest, "--json"]).returncode
