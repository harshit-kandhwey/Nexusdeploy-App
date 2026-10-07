def resolve_s3_settings(environ, default_bucket="nexusdeploy-attachments"):
    """
    STORAGE_S3_REGION/STORAGE_S3_BUCKET are the provider-neutral names. AWS_REGION/
    S3_BUCKET are deprecated fallback aliases, read only when the new name is unset —
    kept for one release so an existing deployment has time to move over before the
    alias is removed. Returns (region, bucket). The bucket default is only for development: production passes
    default_bucket=None, so an unnamed bucket stays None and startup refuses it (a predictable name is a guess an
    attacker can make).
    """
    region = environ.get("STORAGE_S3_REGION") or environ.get("AWS_REGION") or "us-east-1"
    bucket = environ.get("STORAGE_S3_BUCKET") or environ.get("S3_BUCKET") or default_bucket
    return region, bucket
