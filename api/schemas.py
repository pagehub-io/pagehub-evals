"""Top-level response models for routes that live in ``api/main.py``."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# What this build of the engine supports beyond what OpenAPI shapes reveal.
# Consumers migrating suites probe this list rather than inferring from
# schema shapes (the builtin, the capture grammar and the retry policy are
# not visible in OpenAPI at all). A runs gate (RUNS_ENABLED=false) still
# answers 503 regardless of what is listed here.
CAPABILITIES: tuple[str, ...] = (
    "kinds:json_path_exists",
    "kinds:json_path_not_exists",
    "kinds:json_path_contains",
    "kinds:json_path_not_contains",
    "kinds:json_path_cmp",
    "kinds:json_path_neq",
    "kinds:json_path_regex",
    "request_timeout_ms",
    "run_id_builtin",
    "config_substitution",
    "filter_capture",
    "transient_retry",
    "run_budget",
    # GET /v1/collections takes limit, cursor, name and owner=me
    # (specs/collections-list-paging.md).
    "collections_list_filters",
    # Async polling on requests + vendor-neutral DeviceRun contract
    # (specs/device-run-contract.md).
    "poll_until",
    "device_run_contract",
)


class HealthResponse(BaseModel):
    status: str
    version: str
    env: str
    git_sha: str
    boot: dict[str, Any] | None = None
    capabilities: list[str]
    # The pagehub-auth key ids this process verifies with (public data;
    # asymmetric-access-tokens §3.2, the precondition for step C and every
    # key rotation's check).
    jwks_kids: list[str]
