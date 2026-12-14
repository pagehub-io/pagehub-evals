"""Unit tests for ``poll_until`` schema validation, backoff math, and engine execution."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from api.fixtures.schemas import FixtureBundle, normalize_for_roundtrip
from api.requests.poll_until import PollUntilConfig
from api.runs.schemas import RunRequestResult
from api.tests.test_engine_retry_budget import _eval, _evidence, _item, _run, _Script


def test_poll_until_config_predicates_and_validation() -> None:
    c1 = PollUntilConfig(path="$.status", terminal_values=["passed", "failed"])
    assert c1.is_terminal("passed", missing_sentinel=object())
    assert not c1.is_terminal("running", missing_sentinel=object())

    # Bool vs int strictness: True must not match 1
    c_bool = PollUntilConfig(path="$.done", terminal_values=[True])
    assert c_bool.is_terminal(True, missing_sentinel=object())
    assert not c_bool.is_terminal(1, missing_sentinel=object())

    c_pend = PollUntilConfig(path="$.status", pending_values=["queued", "running"])
    assert not c_pend.is_terminal("queued", missing_sentinel=object())
    assert c_pend.is_terminal("passed", missing_sentinel=object())

    c_exists = PollUntilConfig(path="$.finished_at", exists=True)
    missing = object()
    assert not c_exists.is_terminal(missing, missing_sentinel=missing)
    assert not c_exists.is_terminal(None, missing_sentinel=missing)
    assert c_exists.is_terminal("2026-12-14T20:00:00Z", missing_sentinel=missing)

    # Backoff math and cap
    c_bo = PollUntilConfig(
        path="$.status",
        terminal_values=["done"],
        interval_ms=1000,
        max_interval_ms=2500,
        backoff_factor=2.0,
    )
    assert c_bo.delay_seconds_for_poll(1) == 1.0
    assert c_bo.delay_seconds_for_poll(2) == 2.0
    assert c_bo.delay_seconds_for_poll(3) == 2.5


@pytest.mark.parametrize(
    "bad",
    [
        {"path": "$.status"},  # no predicate
        {"path": "$.status", "terminal_values": ["ok"], "pending_values": ["run"]},  # two predicates
        {"path": "$.status", "exists": False},
        {"path": "$", "terminal_values": ["ok"]},  # bare $
        {"path": "$.status", "terminal_values": ["ok"], "interval_ms": 5000, "max_interval_ms": 1000},
        {"path": "$.status", "terminal_values": [float("nan")]},
        {"path": "$.status", "terminal_values": ["ok"], "unknown_key": 1},
    ],
)
def test_poll_until_config_rejects_invalid(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PollUntilConfig.model_validate(bad)


def _poll_item(poll_until: dict[str, Any], rid=None) -> dict[str, Any]:
    return _item("poll-step", "http://bridge.test/v1/device-runs/r1", rid=rid) | {
        "poll_until": poll_until
    }


@pytest.mark.asyncio
async def test_poll_until_polls_to_terminal_and_grades_final_body() -> None:
    rid = uuid4()
    script = _Script(
        [
            (200, {"status": "queued"}),
            (200, {"status": "running"}),
            (200, {"status": "passed", "metered_minutes": 4.2}),
        ]
    )
    poll_cfg = {
        "path": "$.status",
        "terminal_values": ["passed", "failed"],
        "interval_ms": 10,
        "timeout_ms": 5000,
    }
    evals = [
        _eval(rid, "status_eq", {"expected": 200}),
        _eval(rid, "json_path_eq", {"path": "$.status", "expected": "passed"}) | {"id": uuid4()},
    ]
    conn = await _run([_poll_item(poll_cfg, rid=rid)], evals, script)
    ev = _evidence(conn)
    assert ev["status"] == "passed" and ev["verdict"] == "passed"
    r = ev["evidence"]["requests"][0]
    assert r["attempts"] == 3
    assert r["poll"]["polls"] == 3
    assert r["poll"]["terminal_reached"] is True
    assert r["poll"]["timed_out"] is False
    assert r["poll"]["last_value"] == "passed"


@pytest.mark.asyncio
async def test_poll_until_recovers_from_mid_poll_transient_503_and_timeout() -> None:
    rid = uuid4()
    script = _Script(
        [
            (200, {"status": "running"}),
            (503, {"error": "temporary"}),
            httpx.ReadTimeout("blip"),
            (200, {"status": "passed"}),
        ]
    )
    poll_cfg = {
        "path": "$.status",
        "pending_values": ["queued", "running"],
        "interval_ms": 10,
        "timeout_ms": 5000,
    }
    conn = await _run(
        [_poll_item(poll_cfg, rid=rid)],
        [_eval(rid, "json_path_eq", {"path": "$.status", "expected": "passed"})],
        script,
        _TRANSIENT_BASE_DELAY_MS=1,
    )
    ev = _evidence(conn)
    assert ev["status"] == "passed"
    r = ev["evidence"]["requests"][0]
    assert r["attempts"] == 4
    assert r["poll"]["polls"] == 2
    assert len(r["attempt_errors"]) == 1


@pytest.mark.asyncio
async def test_poll_until_fails_fast_on_404() -> None:
    rid = uuid4()
    script = _Script([(404, {"detail": "missing"}), (200, {"status": "passed"})])
    poll_cfg = {"path": "$.status", "terminal_values": ["passed"], "interval_ms": 10, "timeout_ms": 5000}
    conn = await _run([_poll_item(poll_cfg, rid=rid)], [_eval(rid)], script)
    ev = _evidence(conn)
    assert ev["status"] == "failed"
    assert len(script.calls) == 1
    assert ev["evidence"]["requests"][0]["poll"]["terminal_reached"] is False


@pytest.mark.asyncio
async def test_poll_until_timeout_sets_transport_error_even_with_status_200_eval() -> None:
    rid = uuid4()
    script = _Script([(200, {"status": "running"})] * 5)
    poll_cfg = {
        "path": "$.status",
        "terminal_values": ["passed"],
        "interval_ms": 10,
        "max_polls": 3,
        "timeout_ms": 5000,
    }
    conn = await _run([_poll_item(poll_cfg, rid=rid)], [_eval(rid)], script)
    ev = _evidence(conn)
    assert ev["status"] == "error" and ev["verdict"] == "error"
    r = ev["evidence"]["requests"][0]
    assert r["passed"] is False
    assert r["transport_error"].startswith("poll_until timeout:")
    assert r["poll"]["timed_out"] is True
    assert r["poll"]["polls"] == 3
    assert r["response_body_excerpt"] == {"status": "running"}


@pytest.mark.asyncio
async def test_poll_until_wall_clock_timeout() -> None:
    rid = uuid4()

    async def slow_running():
        await asyncio.sleep(0.06)
        return httpx.Response(200, json={"status": "running"})

    script = _Script([slow_running] * 5)
    poll_cfg = {
        "path": "$.status",
        "terminal_values": ["passed"],
        "interval_ms": 20,
        "timeout_ms": 100,
    }
    conn = await _run([_poll_item(poll_cfg, rid=rid)], [_eval(rid)], script)
    ev = _evidence(conn)
    assert ev["status"] == "error"
    r = ev["evidence"]["requests"][0]
    assert r["poll"]["timed_out"] is True
    assert "timeout_ms=100" in r["transport_error"]


@pytest.mark.asyncio
async def test_poll_until_exhausted_503_cannot_vacuously_pass_json_path_not_exists() -> None:
    rid = uuid4()
    script = _Script([(503, {"error": "unavailable"})] * 4)
    poll_cfg = {
        "path": "$.status",
        "terminal_values": ["passed", "failed"],
        "interval_ms": 10,
        "timeout_ms": 5000,
    }
    evals = [_eval(rid, "json_path_not_exists", {"path": "$.crashes[0]"})]
    conn = await _run(
        [_poll_item(poll_cfg, rid=rid)],
        evals,
        script,
        _TRANSIENT_MAX_ATTEMPTS=4,
        _TRANSIENT_BASE_DELAY_MS=1,
    )
    ev = _evidence(conn)
    assert ev["status"] == "error" and ev["verdict"] == "error"
    r = ev["evidence"]["requests"][0]
    assert r["passed"] is False
    assert r["transport_error"] is not None
    assert "503" in r["transport_error"]
    assert r["attempts"] == 4
    assert r["poll"]["terminal_reached"] is False
    assert r["poll"]["timed_out"] is False


@pytest.mark.asyncio
async def test_poll_until_transient_503_budget_and_timeout_sets_timed_out_and_error() -> None:
    rid_budget = uuid4()

    async def slow_503() -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(503, json={"error": "unavailable"})

    poll_cfg = {
        "path": "$.status",
        "terminal_values": ["passed"],
        "interval_ms": 10,
        "timeout_ms": 5000,
    }
    evals_budget = [_eval(rid_budget, "json_path_not_exists", {"path": "$.crashes[0]"})]
    conn_budget = await _run(
        [_poll_item(poll_cfg, rid=rid_budget)],
        evals_budget,
        _Script([slow_503] * 4),
        RUN_BUDGET_SECONDS=0.02,
        _TRANSIENT_MAX_ATTEMPTS=4,
        _TRANSIENT_BASE_DELAY_MS=1,
    )
    ev_budget = _evidence(conn_budget)
    assert ev_budget["status"] == "error" and ev_budget["verdict"] == "error"
    r_budget = ev_budget["evidence"]["requests"][0]
    assert r_budget["passed"] is False
    assert r_budget["transport_error"] and r_budget["transport_error"].startswith("poll_until timeout:")
    assert r_budget["poll"]["timed_out"] is True

    # Also test poll wall-clock deadline expiring during transient 503 retries
    rid_deadline = uuid4()

    async def slow_503_deadline() -> httpx.Response:
        await asyncio.sleep(0.06)
        return httpx.Response(503, json={"error": "unavailable"})

    poll_cfg_short = {
        "path": "$.status",
        "terminal_values": ["passed"],
        "interval_ms": 10,
        "timeout_ms": 100,
    }
    evals_deadline = [_eval(rid_deadline, "json_path_not_exists", {"path": "$.crashes[0]"})]
    conn_deadline = await _run(
        [_poll_item(poll_cfg_short, rid=rid_deadline)],
        evals_deadline,
        _Script([slow_503_deadline] * 4),
        _TRANSIENT_MAX_ATTEMPTS=4,
        _TRANSIENT_BASE_DELAY_MS=1,
    )
    ev_deadline = _evidence(conn_deadline)
    assert ev_deadline["status"] == "error" and ev_deadline["verdict"] == "error"
    r_deadline = ev_deadline["evidence"]["requests"][0]
    assert r_deadline["passed"] is False
    assert r_deadline["transport_error"] and r_deadline["transport_error"].startswith("poll_until timeout:")
    assert r_deadline["poll"]["timed_out"] is True
    assert r_deadline["attempts"] < 4


def test_fixture_roundtrip_normalization_and_example_device_run() -> None:
    raw = json.loads(Path("fixtures/example-device-run.json").read_text())
    bundle = FixtureBundle.model_validate(raw)
    assert bundle.requests[1].poll_until is not None
    with_null = {
        "version": 1,
        "requests": [{"name": "a", "method": "GET", "url": "http://x", "poll_until": None}],
        "collections": [{"name": "c", "items": ["a"]}],
    }
    norm = normalize_for_roundtrip(with_null)
    assert "poll_until" not in norm["requests"][0]

    # Backward-compatible RunRequestResult without poll field
    old = {
        "request_id": str(uuid4()),
        "request_name": "r",
        "method": "GET",
        "url": "http://x",
        "response_status": 200,
        "latency_ms": 1,
        "passed": True,
    }
    assert RunRequestResult.model_validate(old).poll is None


def test_poll_last_value_is_redacted_and_bounded() -> None:
    from api.runs.engine import _redact_result_in_place

    result = {
        "url": "http://bridge.test/v1/device-runs/r1",
        "response_headers": {},
        "response_body_excerpt": {"status": "tok_SUPERSECRET_123"},
        "transport_error": None,
        "evaluations": [],
        "poll": {
            "polls": 1,
            "elapsed_ms": 12,
            "terminal_reached": True,
            "timed_out": False,
            "last_value": "prefix-" + ("x" * 1005) + "tok_SUPERSECRET_123",
        },
    }
    _redact_result_in_place(result, {"tok_SUPERSECRET_123"})
    assert "SUPERSECRET" not in result["poll"]["last_value"]
    assert len(result["poll"]["last_value"]) <= 1000
