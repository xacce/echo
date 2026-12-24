"""Studio's commands: `echo.py studio <command>`.

  start [--force]   Studio runs, its contract not older than this set's (starts or replaces it; --force: replaces
                    it anyway); registers autostart unless the machine setting `autostart` is false
  open              start, then open the page in the browser
  status            does Studio answer: its contract, version and address
  stop              ask Studio to exit (autostart brings it back at the next logon)
  remove            stop Studio and remove its autostart entry; its data stays
  share [--off]     let other machines' Studios look into this one: makes the machine's token once, restarts
                    Studio on every address, prints the token and the addresses to add on the other machine (on
                    Windows also opens the port in the firewall, or prints the command for an administrator);
                    --off: clears the token, Studio is this machine's only again
  serve [--port N]  run the server in this process (what autostart and start run)
  feed <unit> <command> [args]
                    what Studio reads from a project: the unit's command with --json, or {"absent": unit} when
                    this project's set has no such unit

Address: http://echo.localhost:<port> (default 4747; also http://echo.localhost when port 80 is free); 127.0.0.1
only unless shared. Runners beat to it every 10 s; one gone for 30 s is shown as not running and stays until
forgotten. Data: the machine stores studio:runners (studio.db: runners, remotes) and studio:log. Machine settings
(ECHO_HOME/settings.json, "studio"): port, autostart, enabled (false: runners leave Studio alone), token.

Shared (the machine's token set; only ECHO_HOME/settings.json counts, never a project's configure): Studio listens
on every address; port 80 (also as studio.port) stays on 127.0.0.1 only and is never shared. `share` reports the new
mode only once the restarted Studio answers in it. The token cleared, every shared Studio of the machine (another port,
a `serve --port`) refuses it at once and goes on on 127.0.0.1 within a second. This machine's browser and runners (a
loopback client with a local Host) need no token; any other request carries `Authorization: Bearer <token>`, else
403; beats, exit and the remotes are never answered by token. Another machine adds this one on its Studio page
(`+ Add`: `<name or IP>:<port>` or `http://<name or IP>:<port>`, the port always, and the token); it is saved only
when it is not that machine itself (no loopback address) and its health says it let that Studio in by the token. Its
page then calls this Studio through its own (`/api/remote/<id>/...`). Both machines need a Studio of this contract.
"""
import argparse
import json
import os
import secrets
import socket
import subprocess
import webbrowser

from . import autostart, beacon, sharing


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
    from . import server
    server.log_without_console(api)  # also before parsing: pythonw has no stderr for its usage either
    a = _args(argv, "serve", ("--port", {"type": int}))
    return server.serve(api, a.port)


def feed(api, argv) -> int:
    if len(argv) < 2:
        raise api.EchoError("usage: studio feed <unit> <command> [args]")
    unit, command, *rest = argv
    if unit not in {u.name for u in api.units()}:
        print(json.dumps({"absent": unit}))
        return 0
    return api.run(unit, command, [*rest, "--json"]).returncode


def share(api, argv) -> int:
    a = _args(argv, "share", ("--off", {"action": "store_true"}))
    p = beacon.port(api)
    if not a.off and p == sharing.LOCAL_PORT:  # before anything is written: port 80 is never shared
        raise api.EchoError(f"Studio on port {p} is this machine's only: set the machine setting studio.port to "
                            f"another port to share it")
    with sharing.lock(api):  # two shares at once: one token, one restart, the same answer
        token = "" if a.off else sharing.machine_token(api) or secrets.token_urlsafe(24)
        sharing.set_token(api, token)
        before = beacon.health(api)
        print(beacon.start(api, force=True))  # the server reads the token when it starts
        after = beacon.health(api)
    mode = "shared" if token else "this machine's only"
    if not after or before and after.get("pid") == before.get("pid") or after.get("shared") != bool(token):
        state = "does not answer" if not after else f"pid {after.get('pid')}, shared: {bool(after.get('shared'))}"
        print(f"Studio was not restarted {mode} ({state}): stop it (`studio stop`) and run "
              f"`studio share{' --off' if a.off else ''}` again")
        return 1
    if a.off:
        print(f"Studio is this machine's only again: 127.0.0.1:{p}")
        return 0
    print(firewall(p))
    print(f"Studio is shared on port {p}. On the other machine: its Studio page, `+ Add`, then")
    for address in addresses():
        print(f"  address: http://{address}:{p}")
    print(f"  token:   {token}")
    return 0


def addresses() -> list[str]:
    """What another machine may type: this machine's name, then its IPv4 addresses but loopback."""
    name = socket.gethostname()
    try:
        found = socket.getaddrinfo(name, None, socket.AF_INET)
    except OSError:
        found = []
    ips = sorted({f[4][0] for f in found if not f[4][0].startswith("127.")})
    return [name, *ips]


def firewall(port: int) -> str:
    """Windows: an inbound rule for the port, once; without admin rights the command for the owner to run."""
    if os.name != "nt":
        return f"Other machines need TCP port {port} open to this one."
    name = f"echo studio {port}"
    rule = ["netsh", "advfirewall", "firewall"]
    flags = {"capture_output": True, "text": True, "errors": "replace", "timeout": 30, "stdin": subprocess.DEVNULL}
    try:
        if subprocess.run([*rule, "show", "rule", f"name={name}"], **flags).returncode == 0:
            return f"The firewall rule {name!r} lets other machines in."
        add = [*rule, "add", "rule", f"name={name}", "dir=in", "action=allow", "protocol=TCP", f"localport={port}"]
        if subprocess.run(add, **flags).returncode == 0:
            return f"Added the firewall rule {name!r}: other machines may reach port {port}."
    except (OSError, subprocess.TimeoutExpired):
        pass
    return (f"Could not open port {port} in the firewall (it needs an administrator). Run in an administrator "
            f'shell:\n  netsh advfirewall firewall add rule name="{name}" dir=in action=allow protocol=TCP '
            f"localport={port}")
