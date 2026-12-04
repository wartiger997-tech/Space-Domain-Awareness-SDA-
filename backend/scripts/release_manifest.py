#!/usr/bin/env python3
"""Create and verify a release manifest for air-gap bundles.

The manifest lists files with SHA-256 checksums and is signed with
HMAC-SHA256 so a disconnected operator can verify the bundle before install.

Examples::

    python scripts/release_manifest.py create --secret "$SDA_SIGNING_SECRET" \\
        --output release-manifest.json backend/sbom.json deploy/helm/sda

    python scripts/release_manifest.py verify --secret "$SDA_SIGNING_SECRET" \\
        release-manifest.json
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create(secret: str, files: list[str], output: Path) -> dict:
    entries = []
    for name in files:
        path = Path(name)
        if path.is_dir():
            for child in sorted(p for p in path.rglob("*") if p.is_file()):
                entries.append({"file": str(child), "sha256": _digest(child)})
        elif path.is_file():
            entries.append({"file": str(path), "sha256": _digest(path)})
        else:
            raise SystemExit(f"missing path: {name}")
    payload = {
        "schema": "sda.release/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "files": entries,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    manifest = {**payload, "signature": f"sha256={signature}"}
    output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def verify(secret: str, manifest_path: Path) -> bool:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    signature = manifest.pop("signature", "")
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        print("signature mismatch")
        return False
    for entry in manifest["files"]:
        actual = _digest(Path(entry["file"]))
        if not hmac.compare_digest(actual, entry["sha256"]):
            print(f"checksum mismatch: {entry['file']}")
            return False
    print(f"ok: {len(manifest['files'])} files verified")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    create_parser = sub.add_parser("create")
    create_parser.add_argument("--secret", required=True)
    create_parser.add_argument("--output", type=Path, required=True)
    create_parser.add_argument("files", nargs="+")

    verify_parser = sub.add_parser("verify")
    verify_parser.add_argument("--secret", required=True)
    verify_parser.add_argument("manifest", type=Path)

    args = parser.parse_args(argv)
    if args.command == "create":
        manifest = create(args.secret, args.files, args.output)
        print(f"wrote {args.output} ({len(manifest['files'])} files)")
        return 0
    return 0 if verify(args.secret, args.manifest) else 1


if __name__ == "__main__":
    raise SystemExit(main())