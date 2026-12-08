"""Studio: one local web page per machine with every runner that ever started on it. Run through
`python _echo/echo.py run studio ...`.

  start                 make sure Studio runs and is not older than this project's (installs or updates it)
  open                  open the page in the browser (installs and starts Studio when it does not answer)
  status                does Studio answer, its version and address
  install [--force]     copy Studio from this project into the user's folder, register autostart, start it;
                        --force: also when the running Studio is as new
  stop                  ask Studio to exit (autostart brings it back at the next logon)
  uninstall             stop Studio, remove its autostart and its code; its database stays
  serve [--port N]      run the server here (what autostart runs)

Nobody needs to install Studio: every runner start makes sure it runs and is not older than the project's.
Address: http://echo.localhost:4747 (also http://echo.localhost when port 80 is free); 127.0.0.1 only.
Runners beat to it every 10 s; one gone for 30 s is shown as not running and stays in the list until forgotten.
The user's folder: %LOCALAPPDATA%\\echo\\studio, ~/.local/share/echo/studio, ~/Library/Application Support/
echo/studio: app/ (the code) and studio.db.
Environment: ECHO_STUDIO_PORT (another port, and no port 80), ECHO_STUDIO_HOME (another folder), ECHO_STUDIO=0
(runners leave Studio alone), ECHO_STUDIO_AUTOSTART=0 (no autostart entry).
"""
import argparse
import shutil
import sys
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from studio_lib import autostart, client, paths  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="studio", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start")
    sub.add_parser("open")
    sub.add_parser("status")
    sub.add_parser("install").add_argument("--force", action="store_true")
    sub.add_parser("stop")
    sub.add_parser("uninstall")
    sub.add_parser("serve").add_argument("--port", type=int)
    args = p.parse_args(argv)
    if args.cmd == "serve":
        from studio_lib.server import serve
        return serve(args.port)
    if args.cmd == "status":
        h = client.health()
        print(f"Studio {h['version']} runs at {paths.url()}, pid {h['pid']}" if h
              else f"Studio does not answer on port {paths.port()}")
        return 0 if h else 1
    if args.cmd == "stop":
        print("asked Studio to exit" if client.call("/api/exit", {}) else "Studio does not answer")
        return 0
    if args.cmd == "uninstall":
        client.call("/api/exit", {})
        autostart.remove()
        time.sleep(1)
        shutil.rmtree(paths.home() / "app", ignore_errors=True)
        print(f"Studio removed; its database stays in {paths.home()}")
        return 0
    msg = client.install(force=args.force) if args.cmd == "install" else client.ensure(force=True)
    if msg:
        print(msg)
    if args.cmd == "start" and not msg:
        h = client.health()
        print(f"Studio {h['version']} runs at {paths.url()}" if h else f"Studio does not answer on port {paths.port()}")
    if args.cmd == "open":
        if not client.health():
            return 1
        webbrowser.open(paths.url())
        print(paths.url())
    return 0


if __name__ == "__main__":
    sys.exit(main())
