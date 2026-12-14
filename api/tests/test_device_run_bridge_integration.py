"""Mock-bridge integration tests: ``execute_run`` + ``poll_until`` + AWS Device Farm driver.

Exercises the exact decoupled HTTP bridge architecture (``POST /v1/device-runs`` ->
capture ``$.id`` -> ``GET /v1/device-runs/{{DEVICE_RUN_ID}}`` with ``poll_until`` ->
grade with existing ``json_path_*`` assertions) in-process via ``httpx.ASGITransport``,
requiring zero AWS credentials and zero live sockets.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest

from api.device_runs import DeviceRunResponse
from api.runs import engine as engine_mod
from api.tests.test_engine_retry_budget import _Conn, _evidence
from api.tests.test_runs_engine_concurrency import _FakePool, _patch_pool

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DRIVER_ROOT = str(_REPO_ROOT / "drivers" / "aws-device-farm")
if _DRIVER_ROOT not in sys.path:
    sys.path.insert(0, _DRIVER_ROOT)

from aws_device_farm_driver.app import create_app  # noqa: E402
from aws_device_farm_driver.aws_backend import AwsDeviceFarmBackend  # noqa: E402
from aws_device_farm_driver.config import DriverSettings  # noqa: E402

PROJECT_ARN = "arn:aws:devicefarm:us-west-2:123456789012:project:p1"
POOL_ARN = "arn:aws:devicefarm:us-west-2:123456789012:devicepool:p1/pool1"
RUN_ARN = "arn:aws:devicefarm:us-west-2:123456789012:run:p1/run1"


class _ScriptedAwsClient:
    """Fake boto3 devicefarm client returning a scripted status progression."""

    def __init__(self, *, final_result: str = "PASSED", crash_message: str | None = None) -> None:
        self.final_result = final_result
        self.crash_message = crash_message
        self.get_calls = 0

    def schedule_run(self, **kwargs: Any) -> dict[str, Any]:
        return {"run": {"arn": RUN_ARN, "status": "PENDING", "result": "PENDING", "platform": "ANDROID"}}

    def get_run(self, *, arn: str) -> dict[str, Any]:
        self.get_calls += 1
        if self.get_calls == 1:
            return {"run": {"arn": RUN_ARN, "status": "RUNNING", "result": "PENDING", "platform": "ANDROID"}}
        return {
            "run": {
                "arn": RUN_ARN,
                "status": "COMPLETED",
                "result": self.final_result,
                "platform": "ANDROID",
                "deviceMinutes": {"metered": 5.4, "total": 6.0},
            }
        }

    def list_jobs(self, *, arn: str) -> dict[str, Any]:
        return {"jobs": [{"arn": "job-1", "device": {"name": "Pixel 8"}}]}

    def list_suites(self, *, arn: str) -> dict[str, Any]:
        return {"suites": [{"arn": "suite-1"}]}

    def list_tests(self, *, arn: str) -> dict[str, Any]:
        if self.crash_message:
            return {
                "tests": [
                    {"name": "cold-launch", "result": "PASSED", "deviceMinutes": {"total": 0.1}},
                    {
                        "name": "checkout-submit",
                        "result": "FAILED",
                        "deviceMinutes": {"total": 0.2},
                        "message": self.crash_message,
                    },
                ]
            }
        return {"tests": [{"name": "cold-launch", "result": "PASSED", "deviceMinutes": {"total": 0.1}}]}

    def list_artifacts(self, *, arn: str, type: str) -> dict[str, Any]:
        if type == "FILE":
            return {"artifacts": [{"url": "https://artifacts.example.test/run1/video.mp4"}]}
        return {"artifacts": []}


def _load_fixture_rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build engine request/eval rows directly from ``fixtures/example-device-run.json``."""
    bundle = json.loads((_REPO_ROOT / "fixtures" / "example-device-run.json").read_text())
    env_vars = bundle["environments"][0]["variables"]
    env_vars["DEVICE_FARM_URL"] = "http://bridge.test"

    items: list[dict[str, Any]] = []
    evals: list[dict[str, Any]] = []
    for pos, req in enumerate(bundle["requests"]):
        rid = uuid4()
        poll_until = req.get("poll_until")
        if poll_until:
            # Speed up poll interval for deterministic fast integration test.
            poll_until = {**poll_until, "interval_ms": 10, "max_interval_ms": 20, "timeout_ms": 5000}

        def _render(val: Any) -> Any:
            if isinstance(val, str):
                for k, v in env_vars.items():
                    val = val.replace("{{" + k + "}}", v)
                return val
            if isinstance(val, dict):
                return {k: _render(v) for k, v in val.items()}
            return val

        items.append(
            {
                "position": pos,
                "request_id": rid,
                "name": req["name"],
                "method": req["method"],
                "url": _render(req["url"]),
                "headers": req.get("headers", {}),
                "body": _render(req.get("body")),
                "capture": req.get("capture", {}),
                "timeout_ms": None,
                "poll_until": poll_until,
            }
        )
        for ev in req["evaluations"]:
            evals.append(
                {
                    "id": uuid4(),
                    "request_id": rid,
                    "name": ev["name"],
                    "kind": ev["kind"],
                    "config": ev["config"],
                }
            )
    return items, evals


async def _run_against_bridge(fake_aws: _ScriptedAwsClient) -> dict[str, Any]:
    settings = DriverSettings(
        backend="aws",
        project_arn=PROJECT_ARN,
        default_device_pool_arn=POOL_ARN,
    )
    driver_app = create_app(AwsDeviceFarmBackend(settings, client=fake_aws), settings=settings)
    items, evals = _load_fixture_rows()
    conn = _Conn(items, evals)
    pool = _FakePool(conn)
    real_async_client = httpx.AsyncClient

    def _asgi_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return real_async_client(*args, transport=httpx.ASGITransport(app=driver_app), **kwargs)

    with _patch_pool(pool), patch.object(engine_mod.httpx, "AsyncClient", _asgi_client):
        await engine_mod.execute_run(uuid4())
    return _evidence(conn)


@pytest.mark.asyncio
async def test_mock_bridge_device_run_passes_end_to_end() -> None:
    fake = _ScriptedAwsClient(final_result="PASSED")
    ev = await _run_against_bridge(fake)
    assert ev["status"] == "passed" and ev["verdict"] == "passed"
    schedule_res, poll_res = ev["evidence"]["requests"]

    assert schedule_res["response_status"] == 201
    assert schedule_res["captured"] == ["DEVICE_RUN_ID"]
    assert poll_res["response_status"] == 200
    assert poll_res["poll"]["polls"] == 2
    assert poll_res["poll"]["terminal_reached"] is True
    assert poll_res["poll"]["last_value"] == "passed"

    # Final evidence body conforms strictly to the open DeviceRun contract.
    parsed = DeviceRunResponse.model_validate(poll_res["response_body_excerpt"])
    assert parsed.status.value == "passed"
    assert parsed.metered_minutes == 5.4
    assert parsed.crashes == []
    assert parsed.artifact_urls == ["https://artifacts.example.test/run1/video.mp4"]


@pytest.mark.asyncio
async def test_mock_bridge_crashing_device_run_fails_assertions() -> None:
    fake = _ScriptedAwsClient(
        final_result="FAILED",
        crash_message="SIGABRT in checkout-submit: assertion failure",
    )
    ev = await _run_against_bridge(fake)
    assert ev["status"] == "failed" and ev["verdict"] == "failed"
    poll_res = ev["evidence"]["requests"][1]
    assert poll_res["poll"]["terminal_reached"] is True
    assert poll_res["poll"]["last_value"] == "failed"

    by_name = {e["name"]: e["passed"] for e in poll_res["evaluations"]}
    assert by_name["device-run-status-200"] is True
    assert by_name["device-run-passed"] is False
    assert by_name["device-run-zero-crashes"] is False
    assert by_name["device-run-no-failed-checks"] is False
    assert by_name["device-run-within-minute-budget"] is True

    parsed = DeviceRunResponse.model_validate(poll_res["response_body_excerpt"])
    assert len(parsed.crashes) == 1 and parsed.crashes[0].signal == "SIGABRT"
