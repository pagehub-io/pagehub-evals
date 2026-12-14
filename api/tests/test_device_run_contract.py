"""Unit tests for the open DeviceRun HTTP contract schemas and driver parity."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from api.device_runs import (
    TERMINAL_DEVICE_RUN_STATUSES,
    CreateDeviceRunRequest,
    DevicePlatform,
    DeviceRunResponse,
    DeviceRunStatus,
)

_DRIVER_ROOT = str(Path(__file__).resolve().parents[2] / "drivers" / "aws-device-farm")


def _sample_device_run(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "dr-001",
        "status": "passed",
        "platform": "ios",
        "app_version": "1.4.2+98",
        "checks": [
            {"name": "cold-launch", "status": "passed", "duration_ms": 1400, "device": "iPhone 15"}
        ],
        "crashes": [],
        "metered_minutes": 4.5,
        "artifact_urls": ["https://artifacts.example.test/runs/dr-001/video.mp4"],
        "provider": "aws-device-farm",
    }
    base.update(overrides)
    return base


def test_create_device_run_request_validation() -> None:
    req = CreateDeviceRunRequest.model_validate(
        {
            "platform": "android",
            "app_version": "2.0.0",
            "app_ref": "s3://builds/app.apk",
            "suite_ref": "s3://builds/tests.zip",
            "device_pool": "top-android",
            "timeout_minutes": 15,
            "metadata": {"run_id": "abc123"},
        }
    )
    assert req.platform == DevicePlatform.ANDROID
    assert req.timeout_minutes == 15

    # extra="forbid" rejects unknown keys
    with pytest.raises(ValidationError):
        CreateDeviceRunRequest.model_validate(
            {
                "platform": "ios",
                "app_version": "1.0",
                "app_ref": "a",
                "suite_ref": "b",
                "aws_secret_access_key": "never",
            }
        )

    # timeout bounds enforced
    with pytest.raises(ValidationError):
        CreateDeviceRunRequest.model_validate(
            {
                "platform": "ios",
                "app_version": "1.0",
                "app_ref": "a",
                "suite_ref": "b",
                "timeout_minutes": 120,
            }
        )


def test_device_run_response_validation_and_terminal_statuses() -> None:
    resp = DeviceRunResponse.model_validate(_sample_device_run())
    assert resp.status == DeviceRunStatus.PASSED
    assert resp.status.value in TERMINAL_DEVICE_RUN_STATUSES
    assert DeviceRunStatus.QUEUED.value not in TERMINAL_DEVICE_RUN_STATUSES
    assert DeviceRunStatus.RUNNING.value not in TERMINAL_DEVICE_RUN_STATUSES


@pytest.mark.parametrize(
    "bad_override",
    [
        {"platform": "windows-phone"},
        {"status": "mystery"},
        {"metered_minutes": -1.0},
        {"metered_minutes": float("nan")},
        {"artifact_urls": ["javascript:alert(1)"]},
        {"artifact_urls": ["file:///etc/passwd"]},
        {"checks": [{"name": "x", "status": "unknown"}]},
        {"crashes": [{"process": "", "message": "boom"}]},
    ],
)
def test_device_run_response_rejects_invalid_payloads(bad_override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DeviceRunResponse.model_validate(_sample_device_run(**bad_override))


def test_core_and_reference_driver_schemas_are_compatible() -> None:
    if _DRIVER_ROOT not in sys.path:
        sys.path.insert(0, _DRIVER_ROOT)
    from aws_device_farm_driver.models import (
        CreateDeviceRunRequest as DriverCreateReq,
    )
    from aws_device_farm_driver.models import (
        DeviceRunResponse as DriverResp,
    )

    req_payload = {
        "platform": "ios",
        "app_version": "1.4.2",
        "app_ref": "s3://b/a.ipa",
        "suite_ref": "s3://b/t.zip",
    }
    assert (
        CreateDeviceRunRequest.model_validate(req_payload).model_dump(mode="json")
        == DriverCreateReq.model_validate(req_payload).model_dump(mode="json")
    )

    resp_payload = _sample_device_run()
    assert (
        DeviceRunResponse.model_validate(resp_payload).model_dump(mode="json")
        == DriverResp.model_validate(resp_payload).model_dump(mode="json")
    )
