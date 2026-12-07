"""Delete one ORIGINAL object to simulate data loss (A4).

    docker compose exec api python scripts/simulate_loss.py "$ORIGINAL_KEY"

Refuses anything outside originals/ so the backup can never be deleted
by mistake during the demo.
"""
import os
import sys

import boto3
from botocore.exceptions import ClientError


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: simulate_loss.py originals/<RUN_ID>/<file_id>/<filename>")
        return 2
    key = sys.argv[1]
    if not key.startswith("originals/"):
        print(f"Refusing to delete {key!r}: only originals/ keys may be deleted")
        return 1

    bucket = os.environ["S3_BUCKET"]
    s3 = boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000")
    try:
        s3.head_object(Bucket=bucket, Key=key)
    except ClientError:
        print(f"Original object not found (already deleted?): {key}")
        return 1
    s3.delete_object(Bucket=bucket, Key=key)
    print(f"Deleted original object for the recovery exercise: {key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
