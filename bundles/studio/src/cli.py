"""Studio's commands: `echo.py studio <command>`.

  start [--force]   Studio runs, its contract not older than this set's (starts or replaces it; --force: replaces
                    it anyway); registers autostart unless the machine setting `autostart` is false
  open              start, then open the page in the browser
  status            does Studio answer: its contract, version and address
  stop              ask Studio to exit (autostart brings it back at the next logon)
  remove            stop Studio and remove its autostart entry; its data stays
  serve [--port N]  run the server in this process (what autostart and start run)
  share [--off]     let other machines show this machine's runners: Studio listens on every interface and answers
                    them with a token (made once); prints the addresses and the `peer add` line for them
  peer add NAME URL TOKEN
                    show the runners of another machine's Studio here (URL: http://<its IP or name>:<port>)
  peer remove NAME  stop showing them
  peers             the peers and whether they answer
  feed <unit> <command> [args]
                    what Studio reads from a project: the unit's command with --json, or {"absent": unit} when
                    this project's set has no such unit

Address: http://echo.localhost:<port> (default 4747; also http://echo.localhost when port 80 is free); 127.0.0.1
only unless `share` is on (then every interface, other machines with the token only). Runners beat to it every 10 s; one gone for 30 s is shown as not running and stays until forgotten. Data: the
machine stores studio:runners (studio.db) and studio:log. Machine settings (ECHO_HOME/settings.json, "studio"):
port, autostart, enabled (false: runners leave Studio alone), share, token, peers ([{name, url, token}]).
"""
import argparse
import json
import secrets
import socket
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


# --- other machines ---

def _machine_doc(api) -> tuple[dict, dict]:
    """This machine's settings.json and its "studio" object (made when missing), to change and write back."""
    path = api.machine / "settings.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        doc = {}
    except ValueError as e:
        raise api.EchoError(f"{path}: {e}") from None
    return doc, doc.setdefault("studio", {})


def _write(api, doc: dict) -> None:
    path = api.machine / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _addresses() -> list[str]:
    name = socket.gethostname()
    try:
        ips = sorted({i for i in socket.gethostbyname_ex(name)[2] if not i.startswith("127.")})
    except OSError:
        ips = []
    return [name, *ips]


def share(api, argv) -> int:
    a = _args(argv, "share", ("--off", {"action": "store_true"}))
    doc, mine = _machine_doc(api)
    mine["share"] = not a.off
    if not a.off and not mine.get("token"):
        mine["token"] = secrets.token_urlsafe(24)
    _write(api, doc)
    print(beacon.start(api, force=True))
    if a.off:
        print("Studio answers this machine only")
        return 0
    p = beacon.port(api)
    print(f"Studio answers other machines with the token on port {p} (allow it in this machine's firewall).")
    print("On the other machine (any of these addresses, an IP or a name):")
    for host in _addresses():
        print(f"  python _echo/client/echo.py studio peer add {socket.gethostname()} http://{host}:{p} {mine['token']}")
    return 0


def peer(api, argv) -> int:
    p = argparse.ArgumentParser(prog="studio peer")
    sub = p.add_subparsers(dest="action", required=True)
    add = sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("url")
    add.add_argument("token")
    rm = sub.add_parser("remove")
    rm.add_argument("name")
    a = p.parse_args(argv)
    if "::" in a.name:
        raise api.EchoError("a peer's name holds no '::'")
    doc, mine = _machine_doc(api)
    peers = [x for x in mine.get("peers") or [] if x.get("name") != a.name]
    if a.action == "add":
        peers.append({"name": a.name, "url": a.url.rstrip("/"), "token": a.token})
    mine["peers"] = peers
    _write(api, doc)
    print(beacon.start(api, force=True))
    print(f"peer {a.name} {'added' if a.action == 'add' else 'removed'}")
    return 0


def peers(api, argv) -> int:
    _args(argv, "peers")
    from .server import peer_call
    found = api.settings.get("peers") or []
    if not found:
        print("no peers (`studio peer add NAME URL TOKEN`)")
    for x in found:
        got = peer_call(x, "/api/runners", timeout=5)
        print(f"{x['name']} {x['url']}: " + (f"{len(got)} runner(s)" if isinstance(got, list) else got.get("error", "?")))
    return 0
