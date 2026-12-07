"""Checksum helpers used by the API, the worker and the tests.

- Hashing streams the data in 64 KiB chunks, so memory use stays flat even
  for large objects (a MinIO response body is read piece by piece).
- Digests are compared with hmac.compare_digest, which takes the same time
  whether the strings differ in the first or the last character.
"""
import hashlib
import hmac
from typing import BinaryIO, Iterable

CHUNK_SIZE = 64 * 1024  # 64 KiB


def sha256_chunks(chunks: Iterable[bytes]) -> str:
    """Hex SHA-256 of an iterable of byte chunks (e.g. an S3 body)."""
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk)
    return digest.hexdigest()


def sha256_stream(stream: BinaryIO, chunk_size: int = CHUNK_SIZE) -> str:
    """Hex SHA-256 of a file-like object, read `chunk_size` bytes at a time."""
    return sha256_chunks(iter(lambda: stream.read(chunk_size), b""))


def sha256_bytes(data: bytes) -> str:
    """Hex SHA-256 of an in-memory buffer."""
    return hashlib.sha256(data).hexdigest()


def digests_match(actual: str | None, expected: str | None) -> bool:
    """Constant-time equality of two hex digests; None never matches."""
    if not actual or not expected:
        return False
    return hmac.compare_digest(actual.lower().encode(), expected.lower().encode())
