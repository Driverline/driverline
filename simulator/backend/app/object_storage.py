"""Optional S3-compatible object storage for imported dataset archives."""
from __future__ import annotations

from .config import Settings, get_settings


class ObjectStorageError(Exception):
    """Raised when an archive upload fails. The caller must roll back the import."""


def _make_client(settings: Settings):
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=settings.object_storage_endpoint.strip() or None,
        aws_access_key_id=settings.object_storage_access_key.strip() or None,
        aws_secret_access_key=settings.object_storage_secret_key.strip() or None,
        region_name=settings.object_storage_region.strip() or "us-east-1",
    )


def archive_dataset(key: str, data: bytes) -> str | None:
    """Upload a dataset archive when a bucket is configured. Returns its URI or None."""
    settings = get_settings()
    bucket = settings.object_storage_bucket.strip()
    if not bucket:
        return None
    try:
        client = _make_client(settings)
        client.put_object(Bucket=bucket, Key=key, Body=data, ContentType="text/csv")
    except Exception as exc:  # boto3 raises several client and credential errors
        raise ObjectStorageError(str(exc)) from exc
    return f"s3://{bucket}/{key}"
