"""FastAPI HTTP bridge exposing the open DeviceRun contract."""

from __future__ import annotations

import hmac
from typing import Protocol

from fastapi import Depends, FastAPI, Header, HTTPException

from aws_device_farm_driver.aws_backend import AwsDeviceFarmBackend
from aws_device_farm_driver.config import DriverSettings, load_driver_settings
from aws_device_farm_driver.errors import (
    BackendUpstreamError,
    DeviceRunNotFoundError,
    InvalidRunReferenceError,
)
from aws_device_farm_driver.gatekeeper_backend import GatekeeperBackend
from aws_device_farm_driver.models import CreateDeviceRunRequest, DeviceRunResponse


class DeviceFarmBackend(Protocol):
    name: str

    async def create_run(self, req: CreateDeviceRunRequest) -> DeviceRunResponse: ...
    async def get_run(self, run_id: str) -> DeviceRunResponse: ...
    async def cancel_run(self, run_id: str) -> DeviceRunResponse: ...


def build_backend(settings: DriverSettings) -> DeviceFarmBackend:
    if settings.backend == "gatekeeper":
        return GatekeeperBackend(settings)
    return AwsDeviceFarmBackend(settings)


def create_app(
    backend: DeviceFarmBackend | None = None,
    *,
    settings: DriverSettings | None = None,
) -> FastAPI:
    cfg = settings or load_driver_settings()
    active_backend = backend or build_backend(cfg)

    def _require_driver_key(
        x_driver_key: str | None = Header(default=None, alias="X-Driver-Key"),
    ) -> None:
        if not cfg.driver_api_key:
            return
        if not x_driver_key or not hmac.compare_digest(x_driver_key, cfg.driver_api_key):
            raise HTTPException(status_code=401, detail="Invalid or missing X-Driver-Key")

    app = FastAPI(
        title="pagehub-evals AWS Device Farm Driver",
        description="Vendor-neutral DeviceRun HTTP bridge for AWS Device Farm and Gatekeeper Lambdas.",
        version="0.1.0",
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "driver": "aws-device-farm",
            "backend": active_backend.name,
        }

    @app.post(
        "/v1/device-runs",
        response_model=DeviceRunResponse,
        status_code=201,
        dependencies=[Depends(_require_driver_key)],
    )
    async def create_device_run(body: CreateDeviceRunRequest) -> DeviceRunResponse:
        try:
            return await active_backend.create_run(body)
        except InvalidRunReferenceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except BackendUpstreamError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get(
        "/v1/device-runs/{run_id:path}",
        response_model=DeviceRunResponse,
        dependencies=[Depends(_require_driver_key)],
    )
    async def get_device_run(run_id: str) -> DeviceRunResponse:
        try:
            return await active_backend.get_run(run_id)
        except InvalidRunReferenceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except DeviceRunNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except BackendUpstreamError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.delete(
        "/v1/device-runs/{run_id:path}",
        response_model=DeviceRunResponse,
        dependencies=[Depends(_require_driver_key)],
    )
    async def cancel_device_run(run_id: str) -> DeviceRunResponse:
        try:
            return await active_backend.cancel_run(run_id)
        except InvalidRunReferenceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except DeviceRunNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except BackendUpstreamError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return app


app = create_app()
