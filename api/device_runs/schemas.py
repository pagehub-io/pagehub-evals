"""Open, vendor-neutral DeviceRun HTTP bridge contract.

Any mobile Device Farm driver (AWS Device Farm, local Appium/emulators,
BrowserStack, Maestro Cloud, etc.) implements:

  - ``POST /v1/device-runs`` -> returns ``DeviceRunResponse`` (201 or 202)
  - ``GET  /v1/device-runs/{id}`` -> returns ``DeviceRunResponse`` (200)
  - ``DELETE /v1/device-runs/{id}`` (optional) -> cancels an in-flight run

Keeping this module free of FastAPI, DB, and cloud-provider dependencies lets
both ``pagehub-evals`` core and third-party drivers validate the same contract.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DevicePlatform(str, Enum):
    IOS = "ios"
    ANDROID = "android"


class DeviceRunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    ERRORED = "errored"
    STOPPED = "stopped"
    CANCELLED = "cancelled"


TERMINAL_DEVICE_RUN_STATUSES: frozenset[str] = frozenset(
    {
        DeviceRunStatus.PASSED.value,
        DeviceRunStatus.FAILED.value,
        DeviceRunStatus.ERRORED.value,
        DeviceRunStatus.STOPPED.value,
        DeviceRunStatus.CANCELLED.value,
    }
)


class DeviceCheckStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    ERRORED = "errored"


class CreateDeviceRunRequest(BaseModel):
    """Request body for ``POST /v1/device-runs`` on any Device Farm bridge."""

    model_config = ConfigDict(extra="forbid")

    platform: DevicePlatform
    app_version: str = Field(..., min_length=1, max_length=200)
    app_ref: str = Field(..., min_length=1, max_length=2000)
    suite_ref: str = Field(..., min_length=1, max_length=2000)
    device_pool: str | None = Field(default=None, max_length=200)
    timeout_minutes: int = Field(default=20, ge=1, le=60)
    metadata: dict[str, str] = Field(default_factory=dict)


class DeviceCheckResult(BaseModel):
    """Single test/check outcome within a DeviceRun."""

    name: str = Field(..., min_length=1, max_length=300)
    status: DeviceCheckStatus
    duration_ms: int = Field(default=0, ge=0)
    message: str | None = Field(default=None, max_length=2000)
    device: str | None = Field(default=None, max_length=200)


class DeviceCrashRecord(BaseModel):
    """Captured native/runtime crash observed during a DeviceRun."""

    process: str = Field(..., min_length=1, max_length=300)
    signal: str | None = Field(default=None, max_length=120)
    message: str = Field(..., min_length=1, max_length=2000)
    device: str | None = Field(default=None, max_length=200)
    stack_excerpt: str | None = Field(default=None, max_length=4000)


def _validate_http_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise ValueError(f"artifact_urls entries must be http(s) URLs: {url!r}")
    return url


class DeviceRunResponse(BaseModel):
    """Canonical response body for ``POST /v1/device-runs`` and ``GET /v1/device-runs/{id}``."""

    id: str = Field(..., min_length=1, max_length=512)
    status: DeviceRunStatus
    platform: DevicePlatform
    app_version: str = Field(..., min_length=1, max_length=200)
    checks: list[DeviceCheckResult] = Field(default_factory=list)
    crashes: list[DeviceCrashRecord] = Field(default_factory=list)
    metered_minutes: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    artifact_urls: list[str] = Field(default_factory=list)
    provider: str | None = Field(default=None, max_length=120)
    device_pool: str | None = Field(default=None, max_length=200)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = Field(default=None, max_length=2000)

    @field_validator("artifact_urls")
    @classmethod
    def _check_artifact_urls(cls, urls: list[str]) -> list[str]:
        return [_validate_http_url(u) for u in urls]
