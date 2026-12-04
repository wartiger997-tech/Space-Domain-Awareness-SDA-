#!/usr/bin/env python3
"""Issue an offline SDA entitlement token.

The token is verified locally by the backend; no licence server is required.

Examples::

    python scripts/issue_license.py --secret "$SDA_SIGNING_SECRET" \
        --customer "Acme Space" --edition enterprise --max-objects 5000 \
        --days 365

Set the printed token as ``SDA_LICENSE`` in the deployment.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.entitlements import issue_license  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--secret", required=True, help="shared signing secret (SDA_SIGNING_SECRET)")
    parser.add_argument("--customer", required=True)
    parser.add_argument("--edition", default="enterprise")
    parser.add_argument("--max-objects", type=int, default=5000)
    parser.add_argument("--days", type=int, default=365, help="validity period in days")
    args = parser.parse_args(argv)

    now = datetime.now(timezone.utc)
    token = issue_license(
        args.secret,
        customer=args.customer,
        edition=args.edition,
        max_objects=args.max_objects,
        issued_at=now,
        expires_at=now + timedelta(days=args.days),
    )
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())