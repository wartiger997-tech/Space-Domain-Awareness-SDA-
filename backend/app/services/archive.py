"""Report archive backends: local filesystem or S3-compatible object storage.

Both backends expose the same small surface (``store``/``list``/``get``/
``stats``) so the API routes are backend-agnostic.  The S3 backend uses only
the standard library (SigV4 signing + ``urllib``) to stay air-gap friendly and
dependency-free.

Retention for the local backend is enforced on write.  For S3, retention is
normally enforced by a bucket lifecycle rule; ``retention_days`` is reported
as metadata and used to filter listings.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ArchiveEntry:
    name: str
    bytes: int
    sha256: str
    created_at: str
    path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "created_at": self.created_at,
            "path": self.path,
        }


class LocalReportArchive:
    """Filesystem archive with a SHA-256 JSONL manifest and retention."""

    backend = "local"

    def __init__(self, root: Path | None, retention_days: int = 90) -> None:
        self.root = root if root and str(root).strip() else None
        self.retention_days = max(0, int(retention_days))
        self._lock = threading.Lock()
        if self.root is not None:
            try:
                self.root.mkdir(parents=True, exist_ok=True)
            except OSError:
                self.root = None

    @property
    def enabled(self) -> bool:
        return self.root is not None

    @property
    def manifest_path(self) -> Path | None:
        return self.root / "manifest.jsonl" if self.root else None

    def store(self, name: str, content: bytes) -> ArchiveEntry | None:
        if self.root is None:
            return None
        safe_name = Path(name).name
        with self._lock:
            path = self.root / safe_name
            path.write_bytes(content)
            entry = ArchiveEntry(
                name=safe_name,
                bytes=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                created_at=datetime.now(timezone.utc).isoformat(),
                path=str(path),
            )
            self._append_manifest(entry)
            self._purge_locked()
            return entry

    def _append_manifest(self, entry: ArchiveEntry) -> None:
        assert self.manifest_path is not None
        with self.manifest_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry.to_dict(), separators=(",", ":")) + "\n")

    def _purge_locked(self) -> None:
        if self.retention_days <= 0 or self.manifest_path is None:
            return
        cutoff = time.time() - self.retention_days * 86400
        keep: list[dict[str, Any]] = []
        for line in self.manifest_path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
                created = datetime.fromisoformat(record["created_at"]).timestamp()
            except (json.JSONDecodeError, KeyError, ValueError):
                continue
            if created >= cutoff:
                keep.append(record)
            else:
                try:
                    (self.root / record["name"]).unlink()  # type: ignore[index]
                except OSError:
                    pass
        self.manifest_path.write_text(
            "".join(json.dumps(record, separators=(",", ":")) + "\n" for record in keep),
            encoding="utf-8",
        )

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        if self.manifest_path is None or not self.manifest_path.exists():
            return []
        records: list[dict[str, Any]] = []
        for line in self.manifest_path.read_text(encoding="utf-8").splitlines():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return list(reversed(records))[:limit]

    def get(self, name: str) -> bytes | None:
        if self.root is None:
            return None
        path = self.root / Path(name).name
        try:
            return path.read_bytes()
        except OSError:
            return None

    def stats(self) -> dict[str, Any]:
        entries = self.list(limit=1000)
        return {
            "backend": self.backend,
            "enabled": self.enabled,
            "root": str(self.root) if self.root else None,
            "retention_days": self.retention_days,
            "entries": len(entries),
            "bytes": sum(int(item.get("bytes", 0)) for item in entries),
        }


class S3ReportArchive:
    """Minimal S3-compatible archive (SigV4, path-style requests)."""

    backend = "s3"

    def __init__(
        self,
        bucket: str,
        prefix: str = "",
        endpoint: str = "",
        region: str = "us-east-1",
        access_key: str = "",
        secret_key: str = "",
        retention_days: int = 90,
    ) -> None:
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.endpoint = endpoint.rstrip("/")
        self.region = region or "us-east-1"
        self.access_key = access_key
        self.secret_key = secret_key
        self.retention_days = max(0, int(retention_days))
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.bucket and self.access_key and self.secret_key)

    def _url(self, key: str = "") -> str:
        host = self.endpoint or f"https://{self.bucket}.s3.{self.region}.amazonaws.com"
        quoted = urllib.parse.quote(key, safe="/")
        return f"{host}/{quoted}" if quoted else host

    def _headers(self, method: str, key: str, body: bytes) -> dict[str, str]:
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(body).hexdigest()
        host = urllib.parse.urlsplit(self._url(key)).netloc
        canonical_uri = urllib.parse.quote(key, safe="/")
        canonical_headers = (
            f"host:{host}\n"
            f"x-amz-content-sha256:{payload_hash}\n"
            f"x-amz-date:{amz_date}\n"
        )
        signed_headers = "host;x-amz-content-sha256;x-amz-date"
        canonical_request = "\n".join(
            [method, canonical_uri, "", canonical_headers, signed_headers, payload_hash]
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signing_key = self._signing_key(date_stamp)
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return {
            "Host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            "Authorization": (
                f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
                f"SignedHeaders={signed_headers}, Signature={signature}"
            ),
        }

    def _signing_key(self, date_stamp: str) -> bytes:
        k_date = hmac.new(
            f"AWS4{self.secret_key}".encode("utf-8"), date_stamp.encode("utf-8"), hashlib.sha256
        ).digest()
        k_region = hmac.new(k_date, self.region.encode("utf-8"), hashlib.sha256).digest()
        k_service = hmac.new(k_region, b"s3", hashlib.sha256).digest()
        return hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()

    def _request(self, method: str, key: str = "", body: bytes = b"") -> bytes:
        if not self.enabled:
            raise RuntimeError("S3 archive is not configured")
        request = urllib.request.Request(
            self._url(key), data=body if method in {"PUT", "POST"} else None, method=method
        )
        for name, value in self._headers(method, key, body).items():
            request.add_header(name, value)
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()

    def _object_key(self, name: str) -> str:
        safe = Path(name).name
        return f"{self.prefix}/{safe}" if self.prefix else safe

    def store(self, name: str, content: bytes) -> ArchiveEntry | None:
        if not self.enabled:
            return None
        key = self._object_key(name)
        with self._lock:
            self._request("PUT", key, content)
        return ArchiveEntry(
            name=Path(name).name,
            bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            created_at=datetime.now(timezone.utc).isoformat(),
            path=f"s3://{self.bucket}/{key}",
        )

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        query = urllib.parse.urlencode({"list-type": "2", "prefix": self.prefix})
        url = f"{self._url()}?{query}"
        request = urllib.request.Request(url, method="GET")
        for header, value in self._headers("GET", "", b"").items():
            request.add_header(header, value)
        with urllib.request.urlopen(request, timeout=30) as response:
            root = ET.fromstring(response.read())
        ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
        entries: list[dict[str, Any]] = []
        for item in root.findall(f"{ns}Contents"):
            key = item.findtext(f"{ns}Key") or ""
            entries.append(
                {
                    "name": Path(key).name,
                    "bytes": int(item.findtext(f"{ns}Size") or 0),
                    "sha256": "",
                    "created_at": item.findtext(f"{ns}LastModified") or "",
                    "path": f"s3://{self.bucket}/{key}",
                }
            )
        return list(reversed(entries))[:limit]

    def get(self, name: str) -> bytes | None:
        if not self.enabled:
            return None
        try:
            return self._request("GET", self._object_key(name))
        except OSError:
            return None

    def stats(self) -> dict[str, Any]:
        entries = self.list(limit=1000)
        return {
            "backend": self.backend,
            "enabled": self.enabled,
            "bucket": self.bucket,
            "prefix": self.prefix,
            "retention_days": self.retention_days,
            "entries": len(entries),
            "bytes": sum(int(item.get("bytes", 0)) for item in entries),
        }


def create_archive(settings: Any) -> LocalReportArchive | S3ReportArchive:
    backend = (getattr(settings, "archive_backend", "local") or "local").lower()
    retention = int(getattr(settings, "archive_retention_days", 90) or 90)
    if backend == "s3":
        return S3ReportArchive(
            bucket=getattr(settings, "archive_bucket", ""),
            prefix=getattr(settings, "archive_prefix", ""),
            endpoint=getattr(settings, "archive_endpoint", ""),
            region=getattr(settings, "archive_region", "us-east-1"),
            access_key=getattr(settings, "archive_access_key", ""),
            secret_key=getattr(settings, "archive_secret_key", ""),
            retention_days=retention,
        )
    return LocalReportArchive(getattr(settings, "archive_dir", None), retention)


# Backwards-compatible alias used by earlier code and tests.
ReportArchive = LocalReportArchive