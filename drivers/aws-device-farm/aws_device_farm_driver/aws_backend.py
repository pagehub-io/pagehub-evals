"""Direct AWS Device Farm backend (boto3-backed, lazily imported).

Accepts an injected boto3-compatible client so unit and integration tests run
without ``boto3`` installed and without live AWS credentials.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from aws_device_farm_driver.config import DriverSettings
from aws_device_farm_driver.errors import (
    BackendUpstreamError,
    DeviceRunNotFoundError,
    InvalidRunReferenceError,
)
from aws_device_farm_driver.mapper import (
    decode_run_arn,
    map_aws_run_to_device_run,
    map_aws_status,
)
from aws_device_farm_driver.models import (
    CreateDeviceRunRequest,
    DevicePlatform,
    DeviceRunResponse,
    DeviceRunStatus,
)


@dataclass
class _RunContext:
    platform: DevicePlatform
    app_version: str
    device_pool: str | None


def _is_not_found_exc(exc: Exception) -> bool:
    resp = getattr(exc, "response", None)
    if isinstance(resp, dict):
        code = (resp.get("Error") or {}).get("Code", "")
        if code in ("NotFoundException", "ResourceNotFoundException"):
            return True
    return type(exc).__name__ in ("NotFoundException", "KeyError")


def _extract_run_payload(resp: Any, op: str) -> dict[str, Any]:
    """Validate that an AWS Device Farm API response contains a ``run`` object with ``arn``."""
    if not isinstance(resp, dict):
        raise BackendUpstreamError(f"{op} returned malformed response: expected object")
    run_payload = resp.get("run")
    if not isinstance(run_payload, dict) or not isinstance(run_payload.get("arn"), str):
        raise BackendUpstreamError(f"{op} returned malformed response: missing run payload")
    return run_payload


class AwsDeviceFarmBackend:
    """Bridges the open DeviceRun contract to AWS Device Farm APIs."""

    name = "aws"

    def __init__(self, settings: DriverSettings, *, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client
        self._contexts: dict[str, _RunContext] = {}

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise BackendUpstreamError(
                "boto3 is required for DRIVER_BACKEND=aws; install drivers/aws-device-farm/requirements.txt"
            ) from exc
        self._client = boto3.client("devicefarm", region_name=self._settings.aws_region)
        return self._client

    async def create_run(self, req: CreateDeviceRunRequest) -> DeviceRunResponse:
        if not self._settings.project_arn:
            raise InvalidRunReferenceError("AWS_DEVICE_FARM_PROJECT_ARN is not configured")
        pool_arn = req.device_pool or self._settings.default_device_pool_arn
        if not pool_arn:
            raise InvalidRunReferenceError(
                "device_pool is required when AWS_DEVICE_FARM_DEFAULT_POOL_ARN is unset"
            )

        client = self._get_client()
        run_name = f"pagehub-{req.platform.value}-{req.app_version}"[:256]
        kwargs: dict[str, Any] = {
            "projectArn": self._settings.project_arn,
            "appArn": req.app_ref,
            "devicePoolArn": pool_arn,
            "name": run_name,
            "test": {
                "type": self._settings.default_test_type,
                "testPackageArn": req.suite_ref,
            },
            "executionConfiguration": {
                "jobTimeoutMinutes": req.timeout_minutes,
            },
        }
        try:
            resp = await asyncio.to_thread(client.schedule_run, **kwargs)
        except Exception as exc:  # noqa: BLE001
            raise BackendUpstreamError(f"schedule_run failed: {type(exc).__name__}") from exc

        run_payload = _extract_run_payload(resp, "schedule_run")
        try:
            mapped = map_aws_run_to_device_run(
                run_payload,
                fallback_platform=req.platform,
                fallback_app_version=req.app_version,
                device_pool=pool_arn,
            )
        except (AttributeError, KeyError, TypeError, ValueError, ValidationError) as exc:
            raise BackendUpstreamError(
                f"schedule_run returned malformed run payload: {type(exc).__name__}"
            ) from exc
        self._contexts[mapped.id] = _RunContext(
            platform=req.platform,
            app_version=req.app_version,
            device_pool=pool_arn,
        )
        return mapped

    def _resolve_run_arn(self, run_id: str) -> str:
        if not self._settings.project_arn:
            raise InvalidRunReferenceError("AWS_DEVICE_FARM_PROJECT_ARN is not configured")
        try:
            return decode_run_arn(run_id, expected_project_arn=self._settings.project_arn)
        except ValueError as exc:
            raise InvalidRunReferenceError(str(exc)) from exc

    async def get_run(self, run_id: str) -> DeviceRunResponse:
        arn = self._resolve_run_arn(run_id)

        client = self._get_client()
        try:
            resp = await asyncio.to_thread(client.get_run, arn=arn)
        except Exception as exc:  # noqa: BLE001
            if _is_not_found_exc(exc):
                raise DeviceRunNotFoundError(f"device run not found: {run_id}") from exc
            raise BackendUpstreamError(f"get_run failed: {type(exc).__name__}") from exc

        run_payload = _extract_run_payload(resp, "get_run")
        raw_status = run_payload.get("status")
        raw_result = run_payload.get("result")
        status = map_aws_status(
            raw_status if isinstance(raw_status, str) else "",
            raw_result if isinstance(raw_result, str) else None,
        )
        if status in (DeviceRunStatus.QUEUED, DeviceRunStatus.RUNNING):
            tests: list[dict[str, Any]] = []
            artifacts: list[dict[str, Any]] = []
        else:
            tests = await self._collect_tests(client, arn)
            artifacts = await self._collect_artifacts(client, arn)
        ctx = self._contexts.get(run_id)
        try:
            return map_aws_run_to_device_run(
                run_payload,
                fallback_platform=ctx.platform if ctx else DevicePlatform.ANDROID,
                fallback_app_version=ctx.app_version if ctx else "unknown",
                tests=tests,
                artifacts=artifacts,
                device_pool=ctx.device_pool if ctx else None,
            )
        except (AttributeError, KeyError, TypeError, ValueError, ValidationError) as exc:
            raise BackendUpstreamError(
                f"get_run returned malformed run payload: {type(exc).__name__}"
            ) from exc

    async def cancel_run(self, run_id: str) -> DeviceRunResponse:
        arn = self._resolve_run_arn(run_id)

        client = self._get_client()
        try:
            resp = await asyncio.to_thread(client.stop_run, arn=arn)
        except Exception as exc:  # noqa: BLE001
            if _is_not_found_exc(exc):
                raise DeviceRunNotFoundError(f"device run not found: {run_id}") from exc
            raise BackendUpstreamError(f"stop_run failed: {type(exc).__name__}") from exc

        run_payload = _extract_run_payload(resp, "stop_run")
        ctx = self._contexts.get(run_id)
        try:
            return map_aws_run_to_device_run(
                run_payload,
                fallback_platform=ctx.platform if ctx else DevicePlatform.ANDROID,
                fallback_app_version=ctx.app_version if ctx else "unknown",
                device_pool=ctx.device_pool if ctx else None,
            )
        except (AttributeError, KeyError, TypeError, ValueError, ValidationError) as exc:
            raise BackendUpstreamError(
                f"stop_run returned malformed run payload: {type(exc).__name__}"
            ) from exc

    async def _collect_tests(self, client: Any, run_arn: str) -> list[dict[str, Any]]:
        if not hasattr(client, "list_jobs"):
            return []
        collected: list[dict[str, Any]] = []
        try:
            jobs = (await asyncio.to_thread(client.list_jobs, arn=run_arn)).get("jobs", [])
            for job in jobs:
                device_name = (job.get("device") or {}).get("name")
                suites = (await asyncio.to_thread(client.list_suites, arn=job["arn"])).get(
                    "suites", []
                )
                for suite in suites:
                    tests = (await asyncio.to_thread(client.list_tests, arn=suite["arn"])).get(
                        "tests", []
                    )
                    for test in tests:
                        entry = dict(test)
                        if device_name:
                            entry["device_name"] = device_name
                        collected.append(entry)
        except Exception:  # noqa: BLE001
            return collected
        return collected

    async def _collect_artifacts(self, client: Any, run_arn: str) -> list[dict[str, Any]]:
        if not hasattr(client, "list_artifacts"):
            return []
        artifacts: list[dict[str, Any]] = []
        for art_type in ("FILE", "LOG", "SCREENSHOT"):
            try:
                resp = await asyncio.to_thread(client.list_artifacts, arn=run_arn, type=art_type)
                artifacts.extend(resp.get("artifacts", []))
            except Exception:  # noqa: BLE001
                continue
        return artifacts
