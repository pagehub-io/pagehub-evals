"""HTTP runner adapter for the red-before-green verifier.

Fires a parsed ``FixtureBundle`` through the run engine's own per-request
executor (``api.runs.engine._execute_request``) so a check here means
exactly what it means in a real run. No DB: rows are built from the bundle.
The ``httpx`` transport is injectable so tests stay in-process.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from api.fixtures._spec_lint import feature_groups
from api.fixtures.schemas import FixtureBundle
from api.runs.engine import _apply_captures, _execute_request

# A runner takes a parsed bundle and returns one raw result dict per request
# fired (``RunRequestResult``-shaped, as produced by ``_execute_request``).
BundleRunner = Callable[[FixtureBundle], Awaitable[list[dict[str, Any]]]]


class HttpBundleRunner:
    """Run every collection of a bundle, in order, against ``base_url``."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        environment: str | None = None,
        variables: dict[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 10.0,
        env_name: str = "development",
    ) -> None:
        self.base_url = base_url
        self.environment = environment
        self.variables = dict(variables or {})
        self.transport = transport
        self.timeout_s = timeout_s
        self.env_name = env_name

    def _subs(self, bundle: FixtureBundle) -> dict[str, str]:
        envs = bundle.environments
        if self.environment is not None:
            envs = [e for e in envs if e.name == self.environment]
        subs: dict[str, str] = dict(envs[0].variables) if envs else {}
        subs.update(self.variables)
        if self.base_url:
            subs["BASE_URL"] = self.base_url.rstrip("/")
        return subs

    async def __call__(self, bundle: FixtureBundle) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        async with httpx.AsyncClient(transport=self.transport) as client:
            for group, requests in feature_groups(bundle):
                subs = self._subs(bundle)  # captures are scoped per collection
                for req in requests:
                    row = {
                        "id": req.name,
                        "name": req.name,
                        "method": req.method,
                        "url": req.url,
                        "headers": req.headers,
                        "body": req.body,
                    }
                    evals = [
                        {"id": ev.name, "name": ev.name, "kind": ev.kind.value,
                         "config": dict(ev.config)}
                        for ev in req.evaluations
                    ]
                    timeout_s = req.timeout_ms / 1000 if req.timeout_ms else self.timeout_s
                    result, body, _transient, _fired = await _execute_request(
                        client, row, evals, subs, self.env_name,
                        timeout_s=timeout_s, timeout_ms=req.timeout_ms,
                    )
                    result.pop("_exc_chain", None)
                    result.pop("_error_suffix", None)
                    result["collection"] = group
                    if result["transport_error"] is None:
                        _apply_captures(body, req.capture, subs)
                    results.append(result)
        return results
