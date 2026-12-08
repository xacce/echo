"""Where Studio lives on this machine and how to reach it."""
import json
import os
import sys
from pathlib import Path

PORT = 4747
HOSTS = ("localhost", "127.0.0.1", "echo.localhost", "[::1]")  # what the browser may call Studio
APP_FILES = ("studio.py", "studio_lib")
LIB = Path(__file__).resolve().parent


def port() -> int:
    return int(os.environ.get("ECHO_STUDIO_PORT") or PORT)


def url() -> str:
    return f"http://echo.localhost:{port()}"


def disabled() -> bool:
    """ECHO_STUDIO=0: runners neither talk to Studio nor install it (tests, machines without Studio)."""
    return os.environ.get("ECHO_STUDIO", "") == "0"


def home() -> Path:
    """The user's Studio folder: app/ (the code, replaced by an update) and studio.db."""
    if os.environ.get("ECHO_STUDIO_HOME"):
        return Path(os.environ["ECHO_STUDIO_HOME"])
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "echo" / "studio"


def version(scripts: Path | None = None) -> int:
    """The studio bundle's version: from app/VERSION in the user's folder, else from the project's bundles.json."""
    scripts = scripts or LIB.parent
    v = scripts / "VERSION"
    if v.exists():
        return int(v.read_text(encoding="utf-8").strip() or 0)
    b = scripts.parent / "bundles.json"
    if b.exists():
        return int(json.loads(b.read_text(encoding="utf-8-sig")).get("studio", {}).get("version", 0))
    return 0
