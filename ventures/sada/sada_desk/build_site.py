"""Public Vercel build: exactly the files served under ``dist``."""

import hashlib
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent


def build(out):
    revision = os.getenv("VERCEL_GIT_COMMIT_SHA", "")
    assets = {
        "index.html": (ROOT / "hosted/index.html").read_bytes(),
        "app.js": (ROOT / "hosted/app.js").read_bytes(),
        "screen.css": (ROOT / "hosted/screen.css").read_bytes(),
        "check.html": (ROOT / "check.html").read_bytes(),
        "profiles.json": (
            json.dumps(
                {
                    "schema": 1,
                    "profiles": [p for p in _profiles()],
                    "disclosure": _disclosure(),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        ).encode(),
        "release.json": (
            json.dumps(
                {
                    "schema": 1,
                    "source_revision": revision
                    if re.fullmatch(r"[0-9a-f]{40}", revision)
                    else None,
                },
                sort_keys=True,
            )
            + "\n"
        ).encode(),
    }
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in sorted(assets.items())}
    assets["release.json"] = (
        json.dumps(
            {
                "schema": 1,
                "source_revision": revision
                if re.fullmatch(r"[0-9a-f]{40}", revision)
                else None,
                "sha256": hashes,
            },
            sort_keys=True,
        )
        + "\n"
    ).encode()
    if out.is_symlink() or (
        out.exists()
        and any(
            p.is_symlink()
            or (p.is_file() and p.relative_to(out).as_posix() not in assets)
            for p in out.rglob("*")
        )
    ):
        raise ValueError("Output contains other files; use a clean build directory")
    for name, data in assets.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return tuple(sorted(assets))


def _profiles():
    import sys

    sys.path.insert(0, str(ROOT / "api"))
    import policy

    return [
        {"key": p.key, "title": p.title, "brief": p.brief, "notes": list(p.notes)}
        for p in policy.PROFILES.values()
    ]


def _disclosure():
    import sys

    sys.path.insert(0, str(ROOT / "api"))
    import server

    return server.DISCLOSURE


if __name__ == "__main__":
    print("Static public outputs:", ", ".join(build(ROOT / "dist")))
