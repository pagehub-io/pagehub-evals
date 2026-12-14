"""Unit tests for AWS Device Farm -> open DeviceRun contract mapping."""

from __future__ import annotations

import pytest
from aws_device_farm_driver.mapper import (
    decode_run_arn,
    encode_run_arn,
    extract_artifact_urls,
    extract_checks_and_crashes,
    map_aws_run_to_device_run,
    map_aws_status,
)
from aws_device_farm_driver.models import DeviceCheckStatus, DevicePlatform, DeviceRunStatus

SAMPLE_PROJECT_ARN = "arn:aws:devicefarm:us-west-2:123456789012:project:proj-1"
SAMPLE_ARN = "arn:aws:devicefarm:us-west-2:123456789012:run:proj-1/run-42"


def test_arn_roundtrip_is_url_safe() -> None:
    encoded = encode_run_arn(SAMPLE_ARN)
    assert "/" not in encoded and ":" not in encoded
    assert decode_run_arn(encoded) == SAMPLE_ARN
    assert decode_run_arn(SAMPLE_ARN) == SAMPLE_ARN
    assert decode_run_arn(encoded, expected_project_arn=SAMPLE_PROJECT_ARN) == SAMPLE_ARN


def test_decode_rejects_malformed_and_out_of_scope_ids_without_echoing() -> None:
    with pytest.raises(ValueError) as exc_bad:
        decode_run_arn("not-an-arn-token-SECRET")
    assert "SECRET" not in str(exc_bad.value)

    non_df = encode_run_arn("arn:aws:iam::123456789012:role/SECRET-admin")
    with pytest.raises(ValueError) as exc_non_df:
        decode_run_arn(non_df, expected_project_arn=SAMPLE_PROJECT_ARN)
    assert "SECRET" not in str(exc_non_df.value)

    other_proj = encode_run_arn("arn:aws:devicefarm:us-west-2:123456789012:run:other-SECRET/run-1")
    with pytest.raises(ValueError) as exc_proj:
        decode_run_arn(other_proj, expected_project_arn=SAMPLE_PROJECT_ARN)
    assert "SECRET" not in str(exc_proj.value)


@pytest.mark.parametrize(
    ("aws_status", "aws_result", "expected"),
    [
        ("PENDING", "PENDING", DeviceRunStatus.QUEUED),
        ("SCHEDULING", None, DeviceRunStatus.QUEUED),
        ("RUNNING", "PENDING", DeviceRunStatus.RUNNING),
        ("COMPLETED", "PASSED", DeviceRunStatus.PASSED),
        ("COMPLETED", "FAILED", DeviceRunStatus.FAILED),
        ("COMPLETED", "WARNED", DeviceRunStatus.FAILED),
        ("COMPLETED", "ERRORED", DeviceRunStatus.ERRORED),
        ("COMPLETED", "STOPPED", DeviceRunStatus.STOPPED),
        ("COMPLETED", "SKIPPED", DeviceRunStatus.CANCELLED),
    ],
)
def test_status_mapping(aws_status: str, aws_result: str | None, expected: DeviceRunStatus) -> None:
    assert map_aws_status(aws_status, aws_result) == expected


def test_extracts_checks_crashes_and_filters_unsafe_artifact_urls() -> None:
    tests = [
        {"name": "cold-launch", "result": "PASSED", "deviceMinutes": {"total": 0.1}, "device_name": "Pixel 8"},
        {
            "name": "checkout-flow",
            "result": "FAILED",
            "deviceMinutes": {"total": 0.25},
            "message": "Fatal Exception: NullPointerException at CheckoutActivity",
            "device_name": "Pixel 8",
        },
    ]
    checks, crashes = extract_checks_and_crashes(tests)
    assert len(checks) == 2
    assert checks[0].status == DeviceCheckStatus.PASSED and checks[0].duration_ms == 6000
    assert checks[1].status == DeviceCheckStatus.FAILED
    assert len(crashes) == 1
    assert crashes[0].process == "checkout-flow"
    assert crashes[0].signal == "Fatal Exception"

    urls = extract_artifact_urls(
        [
            {"url": "https://s3.us-west-2.amazonaws.com/bucket/video.mp4"},
            {"url": "https://s3.us-west-2.amazonaws.com/bucket/video.mp4"},
            {"url": "javascript:alert(1)"},
            {"url": "file:///etc/passwd"},
        ]
    )
    assert urls == ["https://s3.us-west-2.amazonaws.com/bucket/video.mp4"]


def test_map_aws_run_to_device_run_populates_all_contract_fields() -> None:
    mapped = map_aws_run_to_device_run(
        {
            "arn": SAMPLE_ARN,
            "status": "COMPLETED",
            "result": "PASSED",
            "platform": "IOS",
            "deviceMinutes": {"metered": 4.25, "total": 5.0},
        },
        fallback_platform=DevicePlatform.ANDROID,
        fallback_app_version="2.3.1",
        tests=[{"name": "launch", "result": "PASSED", "deviceMinutes": {"total": 0.05}}],
        artifacts=[{"url": "https://artifacts.example.test/log.txt"}],
        device_pool="top-ios",
    )
    assert mapped.status == DeviceRunStatus.PASSED
    assert mapped.platform == DevicePlatform.IOS
    assert mapped.app_version == "2.3.1"
    assert mapped.metered_minutes == 4.25
    assert len(mapped.checks) == 1
    assert mapped.crashes == []
    assert mapped.artifact_urls == ["https://artifacts.example.test/log.txt"]
    assert mapped.provider == "aws-device-farm"
