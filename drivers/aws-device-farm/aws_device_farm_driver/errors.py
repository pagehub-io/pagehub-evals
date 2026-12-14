"""Shared driver exception hierarchy mapped to HTTP statuses in ``app.py``."""

from __future__ import annotations


class DriverError(Exception):
    """Base error raised by a Device Farm driver backend."""


class DeviceRunNotFoundError(DriverError):
    """Requested device run id does not exist on the upstream provider."""


class InvalidRunReferenceError(DriverError):
    """Malformed run id, missing project/pool ARN, or unsupported reference."""


class BackendUpstreamError(DriverError):
    """Upstream AWS Device Farm or Gatekeeper Lambda returned an error."""
