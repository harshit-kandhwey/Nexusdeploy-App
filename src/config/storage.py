def resolve_s3_settings(environ):
    """
    STORAGE_S3_REGION/STORAGE_S3_BUCKET are the provider-neutral names. AWS_REGION/
    S3_BUCKET are deprecated fallback aliases, read only when the new name is unset —
    kept for one release so an existing deployment has time to move over before the
    alias is removed. Returns (region, bucket); never None, each has its own default.
    """
    region = environ.get("STORAGE_S3_REGION") or environ.get("AWS_REGION") or "us-east-1"
    bucket = environ.get("STORAGE_S3_BUCKET") or environ.get("S3_BUCKET") or "nexusdeploy-attachments"
    return region, bucket
