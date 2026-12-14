"""Async ``poll_until`` step execution helper for ``api/runs/engine.py``.

Repeatedly invokes the single-attempt executor until a terminal-state
predicate holds on the response body, a fatal/non-2xx status occurs,
consecutive transient failures exceed the retry cap, or the poll/run
timeout expires.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from api.requests.poll_until import PollUntilConfig
from api.runs._attempt_errors import safe_target

ExecuteOnceFn = Callable[[], Awaitable[tuple[dict[str, Any], Any, bool, bool]]]
ResolvePathFn = Callable[[Any, str], Any]
BudgetExceededFn = Callable[[], bool]


def _poll_meta(
    polls: int,
    started_monotonic: float,
    *,
    terminal_reached: bool,
    timed_out: bool = False,
    last_value: Any = None,
) -> dict[str, Any]:
    return {
        "polls": polls,
        "elapsed_ms": max(0, int((time.monotonic() - started_monotonic) * 1000)),
        "terminal_reached": terminal_reached,
        "timed_out": timed_out,
        "last_value": last_value,
    }


async def execute_poll_until(
    *,
    poll_cfg: PollUntilConfig,
    execute_once: ExecuteOnceFn,
    resolve_path: ResolvePathFn,
    missing_sentinel: Any,
    budget_exceeded: BudgetExceededFn,
    transient_statuses: frozenset[int],
    transient_max_attempts: int,
    transient_base_delay_ms: int,
    req_url: str,
    plain_vars: dict[str, str],
    secret_values: set[str],
) -> tuple[dict[str, Any], Any, int, list[dict[str, Any]], bool]:
    """Run an async ``poll_until`` loop.

    Returns ``(result_dict, raw_response_body, attempts, attempt_errors, fired)``.
    The returned ``result_dict`` carries a ``"poll"`` telemetry dict.
    """
    poll_started = time.monotonic()
    deadline = poll_started + (poll_cfg.timeout_ms / 1000.0)
    attempts = 0
    polls = 0
    consecutive_transient = 0
    attempt_errors: list[dict[str, Any]] = []
    last_observed: Any = None
    fired_any = False

    while True:
        attempts += 1
        result_dict, raw_body, transient, fired = await execute_once()
        fired_any = fired_any or fired
        exc_chain = result_dict.pop("_exc_chain", None)
        if exc_chain is not None:
            attempt_errors.append(
                {
                    "attempt": attempts,
                    "chain": exc_chain,
                    "elapsed_ms": result_dict["latency_ms"],
                    "target": safe_target(req_url, plain_vars, secret_values),
                }
            )

        status = result_dict["response_status"]
        is_transient = transient or (
            result_dict["transport_error"] is None and status in transient_statuses
        )
        if is_transient:
            consecutive_transient += 1
            remaining = deadline - time.monotonic()
            over_budget = budget_exceeded()
            if (
                consecutive_transient < transient_max_attempts
                and remaining > 0
                and not over_budget
            ):
                delay = min(
                    transient_base_delay_ms / 1000.0 * (2 ** (consecutive_transient - 1)),
                    remaining,
                )
                await asyncio.sleep(delay)
                continue
            timed_out = remaining <= 0 or over_budget
            if result_dict["transport_error"] is None:
                if over_budget:
                    result_dict["transport_error"] = (
                        f"poll_until timeout: run budget exceeded after {attempts} attempt(s) "
                        f"(last HTTP {status})"
                    )
                elif remaining <= 0:
                    result_dict["transport_error"] = (
                        f"poll_until timeout: terminal state not reached after {attempts} "
                        f"attempt(s) (timeout_ms={poll_cfg.timeout_ms}, last HTTP {status})"
                    )
                else:
                    result_dict["transport_error"] = (
                        f"poll_until aborted: consecutive transient HTTP {status} "
                        f"({consecutive_transient}/{transient_max_attempts})"
                    )
            result_dict["poll"] = _poll_meta(
                polls,
                poll_started,
                terminal_reached=False,
                timed_out=timed_out,
                last_value=last_observed,
            )
            return result_dict, raw_body, attempts, attempt_errors, fired_any

        consecutive_transient = 0

        # Non-transient transport failure (SSRF block, invalid URL, etc.)
        if result_dict["transport_error"] is not None:
            result_dict["poll"] = _poll_meta(
                polls, poll_started, terminal_reached=False, last_value=last_observed
            )
            return result_dict, raw_body, attempts, attempt_errors, fired_any

        polls += 1

        # Non-2xx (e.g. 401/403/404/410/500): fail fast and evaluate assertions.
        if not (200 <= status < 300):
            result_dict["poll"] = _poll_meta(
                polls, poll_started, terminal_reached=False, last_value=last_observed
            )
            return result_dict, raw_body, attempts, attempt_errors, fired_any

        observed = resolve_path(raw_body, poll_cfg.path)
        last_observed = None if observed is missing_sentinel else observed

        if poll_cfg.is_terminal(observed, missing_sentinel=missing_sentinel):
            result_dict["poll"] = _poll_meta(
                polls, poll_started, terminal_reached=True, last_value=last_observed
            )
            return result_dict, raw_body, attempts, attempt_errors, fired_any

        if poll_cfg.max_polls is not None and polls >= poll_cfg.max_polls:
            result_dict["transport_error"] = (
                f"poll_until timeout: max_polls ({poll_cfg.max_polls}) reached "
                f"without terminal state"
            )
            result_dict["poll"] = _poll_meta(
                polls,
                poll_started,
                terminal_reached=False,
                timed_out=True,
                last_value=last_observed,
            )
            return result_dict, raw_body, attempts, attempt_errors, fired_any

        if budget_exceeded():
            result_dict["transport_error"] = (
                f"poll_until timeout: run budget exceeded after {polls} poll(s)"
            )
            result_dict["poll"] = _poll_meta(
                polls,
                poll_started,
                terminal_reached=False,
                timed_out=True,
                last_value=last_observed,
            )
            return result_dict, raw_body, attempts, attempt_errors, fired_any

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result_dict["transport_error"] = (
                f"poll_until timeout: terminal state not reached after {polls} poll(s) "
                f"(timeout_ms={poll_cfg.timeout_ms})"
            )
            result_dict["poll"] = _poll_meta(
                polls,
                poll_started,
                terminal_reached=False,
                timed_out=True,
                last_value=last_observed,
            )
            return result_dict, raw_body, attempts, attempt_errors, fired_any

        await asyncio.sleep(min(poll_cfg.delay_seconds_for_poll(polls), remaining))
