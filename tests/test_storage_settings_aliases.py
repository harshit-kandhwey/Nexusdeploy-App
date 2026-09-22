"""X3: STORAGE_S3_REGION/STORAGE_S3_BUCKET are the provider-neutral names.
AWS_REGION/S3_BUCKET are deprecated fallback aliases, kept for one release."""

import pytest

from src.config.storage import resolve_s3_settings


def test_defaults_when_nothing_is_set():
    assert resolve_s3_settings({}) == ("us-east-1", "nexusdeploy-attachments")


def test_the_new_names_are_used_when_set():
    environ = {"STORAGE_S3_REGION": "eu-west-1", "STORAGE_S3_BUCKET": "my-bucket"}
    assert resolve_s3_settings(environ) == ("eu-west-1", "my-bucket")


def test_the_old_names_are_a_fallback_when_the_new_ones_are_unset():
    environ = {"AWS_REGION": "eu-west-1", "S3_BUCKET": "legacy-bucket"}
    assert resolve_s3_settings(environ) == ("eu-west-1", "legacy-bucket")


@pytest.mark.parametrize(
    "environ, expected",
    [
        ({"STORAGE_S3_REGION": "eu-west-1", "AWS_REGION": "us-west-2"}, "eu-west-1"),
        ({"AWS_REGION": "us-west-2"}, "us-west-2"),
    ],
)
def test_the_new_region_name_wins_over_the_old_one(environ, expected):
    region, _ = resolve_s3_settings(environ)
    assert region == expected


@pytest.mark.parametrize(
    "environ, expected",
    [
        ({"STORAGE_S3_BUCKET": "new-bucket", "S3_BUCKET": "old-bucket"}, "new-bucket"),
        ({"S3_BUCKET": "old-bucket"}, "old-bucket"),
    ],
)
def test_the_new_bucket_name_wins_over_the_old_one(environ, expected):
    _, bucket = resolve_s3_settings(environ)
    assert bucket == expected
