"""get-echo.py: puts an echo release on this machine. ECHO_HOME (default ~/.echo) gets the key echo releases are
signed with, every artifact of the release in its store and bin/echo-install; then, in a git project:
`~/.echo/bin/echo-install init --release <version>`. Needs Python 3.11+, git 2.31+ and ssh-keygen; only the standard library.

`echo release` writes the release's values into RELEASE and attaches this file to the GitHub Release; the core
artifact it downloads is checked against the sha256 written here, the rest against the signed manifest.
"""
import hashlib
import io
import os
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

RELEASE = None


def fetch(url: str) -> bytes:
    if "://" not in url:
        return Path(url).read_bytes()
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def main(argv: list[str], confirm=None) -> int:
    if RELEASE is None:
        print("get-echo: this file is not from a release: take get-echo.py from a GitHub Release of echo",
              file=sys.stderr)
        return 1
    if argv:
        print("usage: python get-echo.py   (ECHO_HOME: where echo goes, default ~/.echo)", file=sys.stderr)
        return 2
    home = Path(os.environ.get("ECHO_HOME") or Path.home() / ".echo")
    releases = os.environ.get("ECHO_RELEASES") or RELEASE["releases"]
    version = RELEASE["version"]
    data = fetch(f"{releases}/v{version}/{RELEASE['asset']}")
    if hashlib.sha256(data).hexdigest() != RELEASE["sha256"]:
        print(f"get-echo: {RELEASE['asset']} is not the one released as {version}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            zf.extractall(tmp)
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(Path(tmp) / "py"))
        from echo import install
        return install.bootstrap(home, version, RELEASE["signers"], releases, confirm or install.owner_confirm)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
