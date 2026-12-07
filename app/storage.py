"""MinIO (S3 API) access: the only module that talks to object storage.

S3 key layout, all inside one private bucket:
    originals/<RUN_ID>/<file_id>/<filename>   uploaded bytes
    backups/<RUN_ID>/<file_id>/<filename>     worker's verified copy
    restored/<RUN_ID>/<file_id>/<filename>    copy made by POST /restore

Every object carries its SHA-256 as user metadata (x-amz-meta-sha256).
"""
import io

import boto3
from botocore.exceptions import ClientError

from .config import settings
from .integrity import CHUNK_SIZE, sha256_chunks

s3 = boto3.client("s3", endpoint_url=settings.s3_endpoint_url)

SHA256_META = "sha256"  # boto3 sends it as the x-amz-meta-sha256 header


class ObjectMissing(Exception):
    """The catalogue points at a key that no longer exists in MinIO."""


# --- key helpers -------------------------------------------------------------

def object_key(prefix: str, run_id: str, file_id, filename: str) -> str:
    """Build `<prefix>/<run_id>/<file_id>/<filename>`."""
    return f"{prefix}/{run_id}/{file_id}/{filename}"


# --- bucket setup ------------------------------------------------------------

def ensure_private_bucket() -> None:
    """Create the bucket if needed and make sure no anonymous policy exists.

    MinIO buckets are private by default. Deleting any bucket policy keeps
    it that way even if someone made it public from the console.
    """
    try:
        s3.head_bucket(Bucket=settings.s3_bucket)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        try:
            s3.create_bucket(Bucket=settings.s3_bucket)
        except ClientError as create_exc:
            # The API and the worker start together; either may win the race.
            if create_exc.response["Error"]["Code"] not in {
                "BucketAlreadyOwnedByYou", "BucketAlreadyExists"
            }:
                raise
    try:
        s3.delete_bucket_policy(Bucket=settings.s3_bucket)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchBucketPolicy":
            raise


# --- object operations -------------------------------------------------------

def put_bytes(key: str, data: bytes, sha256: str) -> None:
    """Upload bytes and tag them with their SHA-256 metadata."""
    s3.put_object(
        Bucket=settings.s3_bucket,
        Key=key,
        Body=io.BytesIO(data),
        Metadata={SHA256_META: sha256},
    )


def copy_object(source_key: str, destination_key: str) -> None:
    """Server-side copy inside the bucket; MinIO copies metadata too."""
    s3.copy_object(
        Bucket=settings.s3_bucket,
        Key=destination_key,
        CopySource={"Bucket": settings.s3_bucket, "Key": source_key},
        MetadataDirective="COPY",
    )


def open_object(key: str):
    """Return the streaming body of an object, or raise ObjectMissing."""
    try:
        return s3.get_object(Bucket=settings.s3_bucket, Key=key)["Body"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {"NoSuchKey", "404"}:
            raise ObjectMissing(key) from exc
        raise


def stream_sha256(key: str) -> str:
    """Download an object in 64 KiB chunks and return its SHA-256."""
    body = open_object(key)
    try:
        return sha256_chunks(body.iter_chunks(chunk_size=CHUNK_SIZE))
    finally:
        body.close()


def metadata_sha256(key: str) -> str | None:
    """The x-amz-meta-sha256 value stored on an object."""
    head = s3.head_object(Bucket=settings.s3_bucket, Key=key)
    return head.get("Metadata", {}).get(SHA256_META)


def delete_object(key: str) -> None:
    s3.delete_object(Bucket=settings.s3_bucket, Key=key)
