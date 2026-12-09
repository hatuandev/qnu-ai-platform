"""File intake rules for knowledge sources: naming, format proof, checksum and blob keys.

Nothing here parses document content. A file that passes these checks is *stored*,
not *parsed*, and the API must keep saying so.
"""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import io
import re
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol
from urllib.parse import quote

from qnu.platform.errors import PayloadTooLarge, UnsupportedMedia

SUPPORTED_FORMATS: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}

TEXT_FORMATS = frozenset({".txt", ".md"})
ZIP_FORMATS = {".docx": "word/", ".xlsx": "xl/", ".pptx": "ppt/"}

MAX_FILE_NAME_LENGTH = 200
READ_CHUNK_BYTES = 1024 * 1024
TEXT_PROBE_BYTES = 64 * 1024

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ILLEGAL_NAME_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class AsyncByteReader(Protocol):
    """Minimal reader surface shared by ``UploadFile`` and test doubles."""

    async def read(self, size: int = -1) -> bytes: ...


@dataclass(frozen=True, slots=True)
class StoredFile:
    """Result of intake validation, computed from the real bytes."""

    file_name: str
    extension: str
    content_type: str
    size_bytes: int
    sha256: str


def sanitize_file_name(raw: str) -> str:
    """Keep a display name only: UTF-8 NFC, no directories, control characters or dot names."""
    candidate = unicodedata.normalize("NFC", (raw or "").replace("\\", "/"))
    candidate = PurePosixPath(candidate).name
    candidate = _ILLEGAL_NAME_CHARS.sub("", candidate)
    candidate = " ".join(candidate.split()).strip().strip(".")
    if not candidate or candidate in {".", ".."}:
        raise UnsupportedMedia("Tên tệp không hợp lệ.", code="file_name_invalid")
    if len(candidate) > MAX_FILE_NAME_LENGTH:
        suffix = PurePosixPath(candidate).suffix
        keep = MAX_FILE_NAME_LENGTH - len(suffix)
        candidate = candidate[:keep] + suffix
    return candidate


def file_extension(file_name: str) -> str:
    return PurePosixPath(file_name).suffix.lower()


def _prove_pdf(payload: bytes) -> bool:
    return payload.startswith(b"%PDF-")


MAX_ZIP_EXPANDED_BYTES = 256 * 1024 * 1024
MAX_ZIP_ENTRIES = 10_000


def _prove_zip_stream(source: io.BytesIO | Path, extension: str) -> bool:
    try:
        with zipfile.ZipFile(source) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                return False
            if sum(info.file_size for info in infos) > MAX_ZIP_EXPANDED_BYTES:
                return False
            names = [info.filename for info in infos]
    except (zipfile.BadZipFile, OSError):
        return False
    if extension == ".pptx":
        return "[Content_Types].xml" in names and "ppt/presentation.xml" in names
    prefix = ZIP_FORMATS[extension]
    return any(name.startswith(prefix) for name in names)


def _prove_zip(payload: bytes, extension: str) -> bool:
    if not payload.startswith(b"PK\x03\x04"):
        return False
    return _prove_zip_stream(io.BytesIO(payload), extension)


def _prove_text(head: bytes) -> bool:
    head = head[:TEXT_PROBE_BYTES]
    if b"\x00" in head[:8192]:
        return False
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        decoder.decode(head, final=False)
    except UnicodeDecodeError:
        return False
    return True


def _validate_header(file_name: str, size_bytes: int, max_bytes: int) -> tuple[str, str]:
    if size_bytes <= 0:
        raise UnsupportedMedia("Tệp rỗng.", code="file_empty")
    if size_bytes > max_bytes:
        raise PayloadTooLarge(
            f"Tệp vượt giới hạn {max_bytes} byte.", code="payload_too_large"
        )
    safe_name = sanitize_file_name(file_name)
    extension = file_extension(safe_name)
    if extension not in SUPPORTED_FORMATS:
        allowed = ", ".join(sorted(SUPPORTED_FORMATS))
        raise UnsupportedMedia(
            f"Định dạng '{extension or 'không rõ'}' không được hỗ trợ ({allowed}).",
            code="unsupported_file_type",
        )
    return safe_name, extension


def detect_stored_file(file_name: str, payload: bytes, max_bytes: int) -> StoredFile:
    """Validate size, extension and real signature; never trust the client content type."""
    safe_name, extension = _validate_header(file_name, len(payload), max_bytes)
    if extension == ".pdf":
        matched = _prove_pdf(payload)
    elif extension in ZIP_FORMATS:
        matched = _prove_zip(payload, extension)
    else:
        matched = _prove_text(payload)
    if not matched:
        raise UnsupportedMedia(
            "Nội dung tệp không khớp phần mở rộng đã khai báo.", code="file_signature_mismatch"
        )

    return StoredFile(
        file_name=safe_name,
        extension=extension,
        content_type=SUPPORTED_FORMATS[extension],
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def detect_stored_file_path(
    file_name: str, path: Path, size_bytes: int, sha256: str, max_bytes: int
) -> StoredFile:
    """Validate file metadata and signature directly from disk without buffering whole bytes."""
    safe_name, extension = _validate_header(file_name, size_bytes, max_bytes)
    with path.open("rb") as handle:
        head = handle.read(TEXT_PROBE_BYTES)
    if extension == ".pdf":
        matched = _prove_pdf(head)
    elif extension in ZIP_FORMATS:
        matched = head.startswith(b"PK\x03\x04") and _prove_zip_stream(path, extension)
    else:
        matched = _prove_text(head)
    if not matched:
        raise UnsupportedMedia(
            "Nội dung tệp không khớp phần mở rộng đã khai báo.", code="file_signature_mismatch"
        )
    return StoredFile(
        file_name=safe_name,
        extension=extension,
        content_type=SUPPORTED_FORMATS[extension],
        size_bytes=size_bytes,
        sha256=sha256,
    )


def _open_temp_writer() -> tuple[Path, object]:
    with tempfile.NamedTemporaryFile(prefix="qnu-upload-", suffix=".tmp", delete=False) as tmp:
        temp_path = Path(tmp.name)
    return temp_path, temp_path.open("wb")


async def stream_to_temp_file(reader: AsyncByteReader, max_bytes: int) -> tuple[Path, int, str]:
    """Stream an uploaded file in chunks to disk while computing size and SHA-256."""
    temp_path, handle = await asyncio.to_thread(_open_temp_writer)
    digest = hashlib.sha256()
    total = 0
    try:
        while True:
            chunk = await reader.read(READ_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise PayloadTooLarge(
                    f"Tệp vượt giới hạn {max_bytes} byte.", code="payload_too_large"
                )
            digest.update(chunk)
            await asyncio.to_thread(handle.write, chunk)
    except BaseException:
        await asyncio.to_thread(handle.close)
        await asyncio.to_thread(temp_path.unlink, missing_ok=True)
        raise
    await asyncio.to_thread(handle.close)
    return temp_path, total, digest.hexdigest()


async def read_limited(reader: AsyncByteReader, max_bytes: int) -> bytes:
    """Read a stream with a hard ceiling so an oversized upload is never buffered whole."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await reader.read(READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLarge(
                f"Tệp vượt giới hạn {max_bytes} byte.", code="payload_too_large"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def build_storage_key(workspace_id: str, collection_id: str, sha256: str) -> str:
    """Content-addressed key: the client file name never decides which object is written."""
    for value in (workspace_id, collection_id):
        if not _SAFE_ID.fullmatch(value):
            raise ValueError("Unsafe identifier in storage key.")
    if not _SHA256.fullmatch(sha256):
        raise ValueError("sha256 must be 64 lowercase hex characters.")
    return f"v1/workspaces/{workspace_id}/collections/{collection_id}/blobs/{sha256[:2]}/{sha256}"


def content_disposition(file_name: str) -> str:
    """RFC 5987 attachment header; the raw name never reaches the header unencoded."""
    return f"attachment; filename*=UTF-8''{quote(file_name, safe='')}"
