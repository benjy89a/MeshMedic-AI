"""Opaque file storage & SHA-256 integrity tracking (meshmedic-safety S1).

Original files are written ONCE into storage/originals/{orig_<12hex>}.obj and are
never modified, moved, or deleted afterward. Repaired files are written exclusively
to storage/repaired/{rep_<12hex>}.obj with freshly minted IDs.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.config import MAX_FILE_BYTES, ORIGINALS_DIR, REPAIRED_DIR, STORAGE_DIR, ensure_runtime_dirs

FILE_ID_RE = re.compile(r"^(orig|rep)_[a-f0-9]{12}$")
REGISTRY_PATH = STORAGE_DIR / "registry.json"


class StorageError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass
class FileRecord:
    file_id: str
    filename: str
    kind: str  # "original" | "repaired"
    sha256: str
    size_bytes: int
    created_at: str
    source_file_id: Optional[str] = None


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file using read-only binary mode."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class FileStore:
    """Thread-safe registry for uploaded originals and repaired copies."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, FileRecord] = {}
        ensure_runtime_dirs()
        self._load_registry()

    def _load_registry(self) -> None:
        if not REGISTRY_PATH.exists():
            return
        try:
            raw = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
            for fid, item in raw.items():
                self._records[fid] = FileRecord(**item)
        except Exception:
            self._records = {}

    def _persist_registry(self) -> None:
        ensure_runtime_dirs()
        payload = {fid: asdict(rec) for fid, rec in self._records.items()}
        REGISTRY_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def save_original(self, data: bytes, filename: str) -> FileRecord:
        """Write an uploaded or sample .obj file ONCE into storage/originals/."""
        if len(data) > MAX_FILE_BYTES:
            raise StorageError(
                code="FILE_TOO_LARGE",
                message=f"파일 크기({len(data):,} bytes)가 허용 상한({MAX_FILE_BYTES:,} bytes)을 초과했습니다.",
                retryable=False,
            )

        ensure_runtime_dirs()
        with self._lock:
            file_id = f"orig_{uuid.uuid4().hex[:12]}"
            dest = ORIGINALS_DIR / f"{file_id}.obj"
            if dest.exists():
                raise StorageError("INTERNAL_ERROR", "중복된 file_id가 생성되었습니다.", retryable=True)

            # Single write-once operation for original files (S1-a exception: upload save 1x).
            dest.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            safe_name = Path(filename or f"{file_id}.obj").name
            rec = FileRecord(
                file_id=file_id,
                filename=safe_name,
                kind="original",
                sha256=digest,
                size_bytes=len(data),
                created_at=datetime.now(timezone.utc).isoformat(),
            )
            self._records[file_id] = rec
            self._persist_registry()
            return rec

    def allocate_repaired_target(self) -> tuple[str, Path]:
        """Mint a brand-new rep_ file_id and path inside storage/repaired/ (S1-b, S1-c)."""
        ensure_runtime_dirs()
        repaired_id = f"rep_{uuid.uuid4().hex[:12]}"
        repaired_path = REPAIRED_DIR / f"{repaired_id}.obj"
        return repaired_id, repaired_path

    def register_repaired(
        self,
        repaired_file_id: str,
        repaired_path: Path,
        source_file_id: str,
    ) -> FileRecord:
        """Register a newly exported repaired .obj copy."""
        if not repaired_file_id.startswith("rep_") or repaired_file_id == source_file_id:
            raise StorageError("INTERNAL_ERROR", "복구본 file_id 규칙(rep_ 접두사 및 원본과 분리)을 위반했습니다.")
        if repaired_path.parent.resolve() != REPAIRED_DIR.resolve():
            raise StorageError("ORIGINAL_WRITE_FORBIDDEN", "복구본은 storage/repaired/에만 저장할 수 있습니다.")

        digest = compute_file_sha256(repaired_path)
        size_bytes = repaired_path.stat().st_size
        src_rec = self.get_record(source_file_id)
        base_stem = Path(src_rec.filename).stem if src_rec else source_file_id
        rep_filename = f"{base_stem}_repaired.obj"

        with self._lock:
            rec = FileRecord(
                file_id=repaired_file_id,
                filename=rep_filename,
                kind="repaired",
                sha256=digest,
                size_bytes=size_bytes,
                created_at=datetime.now(timezone.utc).isoformat(),
                source_file_id=source_file_id,
            )
            self._records[repaired_file_id] = rec
            self._persist_registry()
            return rec

    def discard_repaired(self, repaired_file_id: str) -> None:
        """Discard a repaired artifact if S1 integrity check fails. Never touches originals/."""
        if not repaired_file_id.startswith("rep_"):
            return
        candidate = (REPAIRED_DIR / f"{repaired_file_id}.obj").resolve()
        if candidate.parent != REPAIRED_DIR.resolve():
            return
        if candidate.exists():
            candidate.unlink()
        with self._lock:
            self._records.pop(repaired_file_id, None)
            self._persist_registry()

    def resolve_path(self, file_id: str) -> Optional[Path]:
        """Resolve an opaque file_id to its on-disk path safely."""
        if not isinstance(file_id, str) or not FILE_ID_RE.match(file_id):
            return None
        base = ORIGINALS_DIR if file_id.startswith("orig_") else REPAIRED_DIR
        path = (base / f"{file_id}.obj").resolve()
        if path.parent != base.resolve():
            return None
        return path if path.exists() else None

    def get_record(self, file_id: str) -> Optional[FileRecord]:
        with self._lock:
            return self._records.get(file_id)

    def verify_original_intact(self, original_id: str) -> bool:
        """Verify that an original file on disk still matches its upload-time SHA-256."""
        path = self.resolve_path(original_id)
        if path is None:
            return False
        rec = self.get_record(original_id)
        if rec is None:
            return True
        return compute_file_sha256(path) == rec.sha256


file_store = FileStore()
