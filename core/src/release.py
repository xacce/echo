"""Release assets (spec/build.md, Release): every artifact packed once, the manifest naming them, its signature."""
import io
import json
import subprocess
import zipfile
from pathlib import Path

from . import build, schema
from .errors import EchoError


def pack(artifact: Path) -> bytes:
    """An artifact directory as a zip with fixed timestamps: the same artifact gives the same bytes."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(q for q in artifact.rglob("*") if q.is_file()):
            info = zipfile.ZipInfo(p.relative_to(artifact).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            zf.writestr(info, p.read_bytes(), zipfile.ZIP_DEFLATED)
    return out.getvalue()


def assets(version: str, commit: str, members: list, root: Path, out: Path) -> Path:
    """Write every member's artifact (built under the store layout `root`) as `<unit>-<hash12>.zip` and the
    manifest into `out`; returns the manifest's path."""
    out.mkdir(parents=True, exist_ok=True)
    doc = {"release": version, "commit": commit, "core": None, "units": {}}
    for u in members:
        data = pack(build.artifact_dir(root, u, u.hash))
        name = f"{u.name}-{u.hash[:12]}.zip"
        (out / name).write_bytes(data)
        entry = {"api": u.contract, "hash": u.hash, "asset": name, "sha256": build.sha(data)}
        if u.name == "core":
            doc["core"] = entry
        elif u.name != "local":
            doc["units"][u.name] = entry
    errs = schema.errors(doc, schema.load_spec("manifest"))
    if errs:
        raise EchoError("release manifest is not valid:\n  " + "\n  ".join(errs))
    path = out / "manifest.json"
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return path


def sign(manifest: Path, key: Path) -> Path:
    """`manifest.json.sig` beside it, by the release key (ssh-keygen -Y sign, namespace echo-release)."""
    r = subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-f", str(key), "-n", "echo-release", str(manifest)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError(f"signing {manifest}: {r.stderr.strip()}")
    return manifest.with_name(manifest.name + ".sig")
