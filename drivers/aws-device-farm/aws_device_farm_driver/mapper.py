"""Pure mapping functions between AWS Device Farm responses and DeviceRun."""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any
from urllib.parse import urlsplit

from aws_device_farm_driver.models import (
    DeviceCheckResult,
    DeviceCheckStatus,
    DeviceCrashRecord,
    DevicePlatform,
    DeviceRunResponse,
    DeviceRunStatus,
)

_QUEUED_AWS_STATUSES = frozenset(
    {
        "PENDING",
        "PENDING_CONCURRENCY",
        "PENDING_DEVICE",
        "PROCESSING",
        "SCHEDULING",
        "PREPARING",
    }
)
_RUNNING_AWS_STATUSES = frozenset({"RUNNING", "STOPPING"})

_CRASH_SIGNAL_RE = re.compile(
    r"\b(SIGABRT|SIGSEGV|SIGBUS|SIGILL|SIGTRAP|EXC_BAD_ACCESS|ANR|Fatal Exception)\b",
    re.IGNORECASE,
)


def encode_run_arn(arn: str) -> str:
    """Encode an AWS Device Farm run ARN into a URL-safe opaque id."""
    return base64.urlsafe_b64encode(arn.encode("utf-8")).rstrip(b"=").decode("ascii")


def decode_run_arn(run_id: str) -> str:
    """Decode an encoded run id back into an AWS ARN."""
    if run_id.startswith("arn:aws:devicefarm:"):
        return run_id
    padded = run_id + "=" * (-len(run_id) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"invalid device run id: {run_id!r}") from exc
    if not decoded.startswith("arn:"):
        raise ValueError(f"decoded run id is not an AWS ARN: {decoded!r}")
    return decoded


def map_aws_status(aws_status: str, aws_result: str | None) -> DeviceRunStatus:
    """Translate AWS Device Farm (status, result) into canonical DeviceRunStatus."""
    st = (aws_status or "").upper()
    if st in _QUEUED_AWS_STATUSES:
        return DeviceRunStatus.QUEUED
    if st in _RUNNING_AWS_STATUSES:
        return DeviceRunStatus.RUNNING
    res = (aws_result or "").upper()
    if res == "PASSED":
        return DeviceRunStatus.PASSED
    if res in ("FAILED", "WARNED"):
        return DeviceRunStatus.FAILED
    if res == "ERRORED":
        return DeviceRunStatus.ERRORED
    if res == "STOPPED":
        return DeviceRunStatus.STOPPED
    if res == "SKIPPED":
        return DeviceRunStatus.CANCELLED
    return DeviceRunStatus.ERRORED


def map_aws_platform(raw_platform: str | None, fallback: DevicePlatform) -> DevicePlatform:
    if not raw_platform:
        return fallback
    low = raw_platform.lower()
    if "ios" in low:
        return DevicePlatform.IOS
    if "android" in low:
        return DevicePlatform.ANDROID
    return fallback


def map_aws_test_status(aws_result: str | None) -> DeviceCheckStatus:
    res = (aws_result or "").upper()
    if res == "PASSED":
        return DeviceCheckStatus.PASSED
    if res in ("FAILED", "WARNED"):
        return DeviceCheckStatus.FAILED
    if res == "SKIPPED":
        return DeviceCheckStatus.SKIPPED
    return DeviceCheckStatus.ERRORED


def extract_checks_and_crashes(
    tests: list[dict[str, Any]],
) -> tuple[list[DeviceCheckResult], list[DeviceCrashRecord]]:
    checks: list[DeviceCheckResult] = []
    crashes: list[DeviceCrashRecord] = []
    for t in tests:
        name = str(t.get("name") or "unnamed-test")
        status = map_aws_test_status(t.get("result"))
        mins = float((t.get("deviceMinutes") or {}).get("total") or 0.0)
        duration_ms = max(0, int(mins * 60_000))
        message = t.get("message")
        device = t.get("device_name")
        checks.append(
            DeviceCheckResult(
                name=name,
                status=status,
                duration_ms=duration_ms,
                message=str(message)[:2000] if message else None,
                device=str(device)[:200] if device else None,
            )
        )
        if message:
            match = _CRASH_SIGNAL_RE.search(str(message))
            if match:
                crashes.append(
                    DeviceCrashRecord(
                        process=name,
                        signal=match.group(1),
                        message=str(message)[:2000],
                        device=str(device)[:200] if device else None,
                    )
                )
    return checks, crashes


def extract_artifact_urls(artifacts: list[dict[str, Any]]) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for art in artifacts:
        url = art.get("url")
        if not isinstance(url, str):
            continue
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            continue
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def map_aws_run_to_device_run(
    run_payload: dict[str, Any],
    *,
    fallback_platform: DevicePlatform = DevicePlatform.ANDROID,
    fallback_app_version: str = "unknown",
    tests: list[dict[str, Any]] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    device_pool: str | None = None,
) -> DeviceRunResponse:
    arn = str(run_payload["arn"])
    status = map_aws_status(run_payload.get("status", ""), run_payload.get("result"))
    platform = map_aws_platform(run_payload.get("platform"), fallback_platform)
    dm = run_payload.get("deviceMinutes") or {}
    metered = float(dm.get("metered") if dm.get("metered") is not None else dm.get("total", 0.0))
    checks, crashes = extract_checks_and_crashes(tests or [])
    artifact_urls = extract_artifact_urls(artifacts or [])
    return DeviceRunResponse(
        id=encode_run_arn(arn),
        status=status,
        platform=platform,
        app_version=fallback_app_version,
        checks=checks,
        crashes=crashes,
        metered_minutes=max(0.0, metered),
        artifact_urls=artifact_urls,
        provider="aws-device-farm",
        device_pool=device_pool or run_payload.get("devicePoolArn"),
        started_at=run_payload.get("started"),
        finished_at=run_payload.get("stopped"),
        error=run_payload.get("message") if status == DeviceRunStatus.ERRORED else None,
    )
