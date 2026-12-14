"""IAM-fenced Gatekeeper Lambda backend for the AWS Device Farm driver.

Forwards the open DeviceRun HTTP contract to an HTTPS gatekeeper Lambda (e.g.
API Gateway / Function URL) that holds the narrow AWS Device Farm IAM role, so
neither ``pagehub-evals`` nor local developer machines need raw AWS keys.
"""

from __future__ import annotations

import httpx

from aws_device_farm_driver.config import DriverSettings
from aws_device_farm_driver.errors import (
    BackendUpstreamError,
    DeviceRunNotFoundError,
    InvalidRunReferenceError,
)
from aws_device_farm_driver.models import CreateDeviceRunRequest, DeviceRunResponse


class GatekeeperBackend:
    """Bridges the open DeviceRun contract to an IAM-fenced Gatekeeper Lambda."""

    name = "gatekeeper"

    def __init__(
        self,
        settings: DriverSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    def _base_url(self) -> str:
        if not self._settings.gatekeeper_url:
            raise InvalidRunReferenceError("GATEKEEPER_URL is not configured")
        return self._settings.gatekeeper_url

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._settings.gatekeeper_api_key:
            headers["X-Api-Key"] = self._settings.gatekeeper_api_key
        if self._settings.gatekeeper_bearer_token:
            headers["Authorization"] = f"Bearer {self._settings.gatekeeper_bearer_token}"
        return headers

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url(),
            headers=self._headers(),
            timeout=self._settings.gatekeeper_timeout_seconds,
            transport=self._transport,
        )

    async def create_run(self, req: CreateDeviceRunRequest) -> DeviceRunResponse:
        try:
            async with self._client() as client:
                r = await client.post("/v1/device-runs", json=req.model_dump(mode="json"))
        except httpx.HTTPError as exc:
            raise BackendUpstreamError(f"gatekeeper POST failed: {type(exc).__name__}") from exc
        if r.status_code not in (200, 201, 202):
            raise BackendUpstreamError(f"gatekeeper returned HTTP {r.status_code}")
        return DeviceRunResponse.model_validate(r.json())

    async def get_run(self, run_id: str) -> DeviceRunResponse:
        try:
            async with self._client() as client:
                r = await client.get(f"/v1/device-runs/{run_id}")
        except httpx.HTTPError as exc:
            raise BackendUpstreamError(f"gatekeeper GET failed: {type(exc).__name__}") from exc
        if r.status_code == 404:
            raise DeviceRunNotFoundError(f"device run not found: {run_id}")
        if r.status_code != 200:
            raise BackendUpstreamError(f"gatekeeper returned HTTP {r.status_code}")
        return DeviceRunResponse.model_validate(r.json())

    async def cancel_run(self, run_id: str) -> DeviceRunResponse:
        try:
            async with self._client() as client:
                r = await client.delete(f"/v1/device-runs/{run_id}")
        except httpx.HTTPError as exc:
            raise BackendUpstreamError(f"gatekeeper DELETE failed: {type(exc).__name__}") from exc
        if r.status_code == 404:
            raise DeviceRunNotFoundError(f"device run not found: {run_id}")
        if r.status_code not in (200, 202):
            raise BackendUpstreamError(f"gatekeeper returned HTTP {r.status_code}")
        return DeviceRunResponse.model_validate(r.json())
