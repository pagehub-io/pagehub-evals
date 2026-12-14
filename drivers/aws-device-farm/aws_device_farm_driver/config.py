"""Environment configuration for the AWS Device Farm HTTP driver."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

BackendMode = Literal["aws", "gatekeeper"]


@dataclass(frozen=True)
class DriverSettings:
    backend: BackendMode = "aws"
    aws_region: str = "us-west-2"
    project_arn: str = ""
    default_device_pool_arn: str = ""
    default_test_type: str = "APPIUM_NODE"
    gatekeeper_url: str = ""
    gatekeeper_api_key: str = ""
    gatekeeper_bearer_token: str = ""
    gatekeeper_timeout_seconds: float = 30.0
    driver_api_key: str = ""


def load_driver_settings(env: dict[str, str] | None = None) -> DriverSettings:
    source = env if env is not None else os.environ
    raw_backend = source.get("DRIVER_BACKEND", "aws").strip().lower()
    if raw_backend not in ("aws", "gatekeeper"):
        raise ValueError(f"DRIVER_BACKEND must be 'aws' or 'gatekeeper', got {raw_backend!r}")
    backend: BackendMode = "aws" if raw_backend == "aws" else "gatekeeper"
    timeout = float(source.get("GATEKEEPER_TIMEOUT_SECONDS", "30.0"))
    return DriverSettings(
        backend=backend,
        aws_region=source.get("AWS_REGION", "us-west-2").strip(),
        project_arn=source.get("AWS_DEVICE_FARM_PROJECT_ARN", "").strip(),
        default_device_pool_arn=source.get("AWS_DEVICE_FARM_DEFAULT_POOL_ARN", "").strip(),
        default_test_type=source.get("AWS_DEVICE_FARM_TEST_TYPE", "APPIUM_NODE").strip(),
        gatekeeper_url=source.get("GATEKEEPER_URL", "").strip().rstrip("/"),
        gatekeeper_api_key=source.get("GATEKEEPER_API_KEY", "").strip(),
        gatekeeper_bearer_token=source.get("GATEKEEPER_BEARER_TOKEN", "").strip(),
        gatekeeper_timeout_seconds=timeout,
        driver_api_key=source.get("DRIVER_API_KEY", "").strip(),
    )
