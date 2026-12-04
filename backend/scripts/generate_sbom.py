#!/usr/bin/env python3
"""Generate a CycloneDX 1.5 SBOM for the backend image.

Uses only the standard library (``importlib.metadata``) so it runs in an
air-gapped build stage.  Components are the direct runtime dependencies from
``requirements.txt`` plus the application itself.

Examples::

    python scripts/generate_sbom.py --output sbom.json
    python scripts/generate_sbom.py --format cyclonedx --pretty
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import uuid
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = BACKEND_ROOT / "requirements.txt"
SPEC_VERSION = "1.5"
SERIAL_NUMBER = f"urn:uuid:{uuid.uuid4()}"


def _requirement_names() -> list[str]:
    names: list[str] = []
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)", line)
        if match:
            names.append(match.group(1))
    return names


def _component(name: str) -> dict[str, object]:
    try:
        version = metadata.version(name)
    except metadata.PackageNotFoundError:
        version = "unknown"
    return {
        "type": "library",
        "name": name,
        "version": version,
        "purl": f"pkg:pypi/{name.lower()}@{version}",
    }


def build_sbom() -> dict[str, object]:
    names = _requirement_names()
    components = [_component(name) for name in names]
    components.append(
        {
            "type": "application",
            "name": "sda-orbital-conjunction-analyzer",
            "version": "1.0.0",
            "purl": "pkg:generic/sda-orbital-conjunction-analyzer@1.0.0",
        }
    )
    return {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": SERIAL_NUMBER,
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tools": [{"vendor": "SDA", "name": "generate_sbom.py", "version": "1.0.0"}],
            "component": {
                "type": "application",
                "name": "sda-orbital-conjunction-analyzer",
                "version": "1.0.0",
            },
            "properties": [
                {"name": "sda:platform", "value": platform.platform()},
                {"name": "sda:python", "value": platform.python_version()},
            ],
        },
        "components": components,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=BACKEND_ROOT / "sbom.json")
    parser.add_argument("--pretty", action="store_true", default=True)
    args = parser.parse_args(argv)

    sbom = build_sbom()
    args.output.write_text(json.dumps(sbom, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {args.output} ({len(sbom['components'])} components)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())