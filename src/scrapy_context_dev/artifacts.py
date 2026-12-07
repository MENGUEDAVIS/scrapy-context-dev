"""Secure binary artifact decoding, MIME/magic-byte validation, atomic writes, and checksums."""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .models import ContextDevArtifactError

DEFAULT_MAX_ARTIFACT_BYTES = 25 * 1024 * 1024  # 25 MiB safe default (API ceiling is 50 MiB)

_SCREENSHOT_DATA_URL_RE = re.compile(
    r"^data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/]+={0,2})$"
)

_SCREENSHOT_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}

_SAFE_MIME_TO_EXT: dict[str, str] = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".bin",  # Avoid storing active SVG scripts as executable .svg files
    "text/html": ".html",
    "text/plain": ".txt",
    "text/csv": ".csv",
    "text/markdown": ".md",
    "application/json": ".json",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "application/zip": ".zip",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/octet-stream": ".bin",
}


@dataclass(frozen=True)
class DecodedArtifact:
    """Validated binary artifact ready for atomic persistence."""

    data: bytes
    mime_type: str
    extension: str
    sha256: str


@dataclass(frozen=True)
class ArtifactRecord:
    """Manifest entry recorded in ``metadata.json`` for every written file."""

    filename: str
    sha256: str
    size_bytes: int
    mime_type: str
    source_format: str


def _validate_magic_bytes(data: bytes, mime_type: str) -> None:
    if mime_type == "image/png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ContextDevArtifactError("Decoded image/png payload failed PNG magic-byte check.")
    if mime_type == "image/jpeg" and not data.startswith(b"\xff\xd8\xff"):
        raise ContextDevArtifactError("Decoded image/jpeg payload failed JPEG magic-byte check.")
    if mime_type == "image/webp" and not (
        len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    ):
        raise ContextDevArtifactError("Decoded image/webp payload failed WebP magic-byte check.")
    if mime_type == "application/pdf" and not data.startswith(b"%PDF-"):
        raise ContextDevArtifactError(
            "Decoded application/pdf payload failed PDF magic-byte check."
        )


def _safe_b64decode(b64_payload: str, *, max_bytes: int) -> bytes:
    cleaned = b64_payload.strip()
    if not cleaned:
        raise ContextDevArtifactError("Empty base64 artifact payload.")
    # Pre-check approximate decoded size before allocating memory
    approx_bytes = (len(cleaned) * 3) // 4
    if approx_bytes > max_bytes + 4:
        raise ContextDevArtifactError(
            f"Base64 artifact (~{approx_bytes} bytes) exceeds max_artifact_bytes ({max_bytes})."
        )
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ContextDevArtifactError(f"Invalid base64 artifact encoding: {exc}") from exc
    if len(raw) > max_bytes:
        raise ContextDevArtifactError(
            f"Decoded artifact ({len(raw)} bytes) exceeds max_artifact_bytes ({max_bytes})."
        )
    return raw


def decode_screenshot_data_url(
    data_url: str, *, max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES
) -> DecodedArtifact:
    """Validate and decode a Context.dev ``screenshot.data`` base64 image data URL."""
    match = _SCREENSHOT_DATA_URL_RE.match(data_url.strip())
    if not match:
        raise ContextDevArtifactError(
            "Invalid screenshot data URL; expected data:image/(png|jpeg|webp);base64,..."
        )
    mime_type, b64_str = match.group(1), match.group(2)
    raw = _safe_b64decode(b64_str, max_bytes=max_bytes)
    _validate_magic_bytes(raw, mime_type)
    return DecodedArtifact(
        data=raw,
        mime_type=mime_type,
        extension=_SCREENSHOT_EXT[mime_type],
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def normalize_mime_type(content_type: str) -> str:
    base = content_type.split(";", 1)[0].strip().lower()
    return base or "application/octet-stream"


def decode_bytes_payload(
    *,
    content_type: str,
    base64_data: str,
    max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> DecodedArtifact:
    """Validate and decode a Context.dev ``bytes.data`` payload."""
    mime_type = normalize_mime_type(content_type)
    ext = _SAFE_MIME_TO_EXT.get(mime_type, ".bin")
    raw = _safe_b64decode(base64_data, max_bytes=max_bytes)
    _validate_magic_bytes(raw, mime_type)
    return DecodedArtifact(
        data=raw,
        mime_type=mime_type,
        extension=ext,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def ensure_no_symlink_in_path(path: Path, *, stop_at: Path) -> None:
    """Reject symlinks along ``path`` up to ``stop_at`` to prevent symlink redirection attacks."""
    cur = path
    stop_resolved = stop_at.resolve()
    while True:
        if cur.is_symlink():
            raise ContextDevArtifactError(f"Refusing to write through symbolic link: {cur}")
        if cur == stop_at or cur.resolve() == stop_resolved or cur.parent == cur:
            break
        cur = cur.parent


def atomic_write_bytes(dest: Path, data: bytes) -> str:
    """Atomically write ``data`` to ``dest`` and return its SHA-256 hex digest."""
    if dest.is_symlink():
        raise ContextDevArtifactError(f"Refusing to overwrite symbolic link: {dest}")
    if dest.exists():
        raise ContextDevArtifactError(f"Refusing to silently overwrite existing file: {dest}")

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(dest.parent),
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(dest))
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return hashlib.sha256(data).hexdigest()


def atomic_write_text(dest: Path, text: str) -> str:
    """Atomically write UTF-8 ``text`` to ``dest`` and return its SHA-256 hex digest."""
    return atomic_write_bytes(dest, text.encode("utf-8"))
