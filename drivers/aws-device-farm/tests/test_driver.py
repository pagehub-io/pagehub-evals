"""Mock tests for the AWS Device Farm & Gatekeeper HTTP bridge (no AWS creds)."""

from __future__ import annotations

from typing import Any

import httpx
from aws_device_farm_driver.app import create_app
from aws_device_farm_driver.aws_backend import AwsDeviceFarmBackend
from aws_device_farm_driver.config import DriverSettings
from aws_device_farm_driver.gatekeeper_backend import GatekeeperBackend
from fastapi.testclient import TestClient

PROJECT_ARN = "arn:aws:devicefarm:us-west-2:123456789012:project:proj-1"
POOL_ARN = "arn:aws:devicefarm:us-west-2:123456789012:devicepool:proj-1/pool-1"
RUN_ARN = "arn:aws:devicefarm:us-west-2:123456789012:run:proj-1/run-99"


class _FakeAwsDeviceFarmClient:
    """In-memory fake boto3 devicefarm client progressing QUEUED -> RUNNING -> PASSED."""

    def __init__(self) -> None:
        self.polls = 0
        self.stopped = False
        self.scheduled_kwargs: dict[str, Any] = {}

    def schedule_run(self, **kwargs: Any) -> dict[str, Any]:
        self.scheduled_kwargs = kwargs
        return {"run": {"arn": RUN_ARN, "status": "PENDING", "result": "PENDING", "platform": "ANDROID"}}

    def get_run(self, *, arn: str) -> dict[str, Any]:
        if arn != RUN_ARN:
            raise KeyError(arn)
        self.polls += 1
        if self.stopped:
            return {"run": {"arn": RUN_ARN, "status": "COMPLETED", "result": "STOPPED", "platform": "ANDROID"}}
        if self.polls == 1:
            return {"run": {"arn": RUN_ARN, "status": "RUNNING", "result": "PENDING", "platform": "ANDROID"}}
        return {
            "run": {
                "arn": RUN_ARN,
                "status": "COMPLETED",
                "result": "PASSED",
                "platform": "ANDROID",
                "deviceMinutes": {"metered": 6.5, "total": 7.0},
            }
        }

    def stop_run(self, *, arn: str) -> dict[str, Any]:
        if arn != RUN_ARN:
            raise KeyError(arn)
        self.stopped = True
        return {"run": {"arn": RUN_ARN, "status": "COMPLETED", "result": "STOPPED", "platform": "ANDROID"}}

    def list_jobs(self, *, arn: str) -> dict[str, Any]:
        return {"jobs": [{"arn": "job-1", "device": {"name": "Google Pixel 8"}}]}

    def list_suites(self, *, arn: str) -> dict[str, Any]:
        return {"suites": [{"arn": "suite-1"}]}

    def list_tests(self, *, arn: str) -> dict[str, Any]:
        return {"tests": [{"name": "smoke-login", "result": "PASSED", "deviceMinutes": {"total": 0.1}}]}

    def list_artifacts(self, *, arn: str, type: str) -> dict[str, Any]:
        if type == "LOG":
            return {"artifacts": [{"url": "https://artifacts.example.test/run-99/logcat.txt"}]}
        return {"artifacts": []}


def test_aws_backend_full_lifecycle_without_credentials() -> None:
    fake = _FakeAwsDeviceFarmClient()
    settings = DriverSettings(
        backend="aws",
        project_arn=PROJECT_ARN,
        default_device_pool_arn=POOL_ARN,
        driver_api_key="test-key",
    )
    app = create_app(AwsDeviceFarmBackend(settings, client=fake), settings=settings)

    with TestClient(app) as client:
        assert client.get("/health").json() == {
            "status": "ok",
            "driver": "aws-device-farm",
            "backend": "aws",
        }

        # Driver API key guard enforced when configured
        unauth = client.post(
            "/v1/device-runs",
            json={"platform": "android", "app_version": "1.2.0", "app_ref": "arn:app", "suite_ref": "arn:suite"},
        )
        assert unauth.status_code == 401

        headers = {"X-Driver-Key": "test-key"}
        created = client.post(
            "/v1/device-runs",
            headers=headers,
            json={"platform": "android", "app_version": "1.2.0", "app_ref": "arn:app", "suite_ref": "arn:suite"},
        )
        assert created.status_code == 201, created.text
        run_id = created.json()["id"]
        assert created.json()["status"] == "queued"
        assert fake.scheduled_kwargs["projectArn"] == PROJECT_ARN

        first_poll = client.get(f"/v1/device-runs/{run_id}", headers=headers)
        assert first_poll.status_code == 200
        assert first_poll.json()["status"] == "running"

        second_poll = client.get(f"/v1/device-runs/{run_id}", headers=headers)
        body = second_poll.json()
        assert second_poll.status_code == 200
        assert body["status"] == "passed"
        assert body["platform"] == "android"
        assert body["app_version"] == "1.2.0"
        assert body["metered_minutes"] == 6.5
        assert body["checks"][0]["name"] == "smoke-login"
        assert body["checks"][0]["device"] == "Google Pixel 8"
        assert body["crashes"] == []
        assert body["artifact_urls"] == ["https://artifacts.example.test/run-99/logcat.txt"]

        cancelled = client.delete(f"/v1/device-runs/{run_id}", headers=headers)
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "stopped"

        bad_id = client.get("/v1/device-runs/not-valid", headers=headers)
        assert bad_id.status_code == 400


def test_gatekeeper_backend_forwards_contract_and_auth_headers() -> None:
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.method == "POST" and request.url.path == "/v1/device-runs":
            return httpx.Response(
                201,
                json={
                    "id": "gk-run-1",
                    "status": "queued",
                    "platform": "ios",
                    "app_version": "3.0.0",
                    "checks": [],
                    "crashes": [],
                    "metered_minutes": 0.0,
                    "artifact_urls": [],
                    "provider": "aws-device-farm-gatekeeper",
                },
            )
        if request.method == "GET" and request.url.path == "/v1/device-runs/gk-run-1":
            return httpx.Response(
                200,
                json={
                    "id": "gk-run-1",
                    "status": "passed",
                    "platform": "ios",
                    "app_version": "3.0.0",
                    "checks": [{"name": "launch", "status": "passed", "duration_ms": 900}],
                    "crashes": [],
                    "metered_minutes": 2.1,
                    "artifact_urls": ["https://gatekeeper.example.test/artifacts/video.mp4"],
                    "provider": "aws-device-farm-gatekeeper",
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    settings = DriverSettings(
        backend="gatekeeper",
        gatekeeper_url="https://gatekeeper.example.test",
        gatekeeper_api_key="gk-secret",
    )
    backend = GatekeeperBackend(settings, transport=httpx.MockTransport(handler))
    app = create_app(backend, settings=settings)

    with TestClient(app) as client:
        assert client.get("/health").json()["backend"] == "gatekeeper"
        r = client.post(
            "/v1/device-runs",
            json={"platform": "ios", "app_version": "3.0.0", "app_ref": "s3://b/a.ipa", "suite_ref": "s3://b/t.zip"},
        )
        assert r.status_code == 201 and r.json()["id"] == "gk-run-1"
        g = client.get("/v1/device-runs/gk-run-1")
        assert g.status_code == 200 and g.json()["status"] == "passed"
        missing = client.get("/v1/device-runs/unknown")
        assert missing.status_code == 404
        assert all(h.get("x-api-key") == "gk-secret" for h in seen_headers)
