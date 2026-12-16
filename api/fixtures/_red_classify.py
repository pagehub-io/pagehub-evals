"""Classify every check of a bundle run as passed / behavioral / infra.

A behavioral failure is a genuine assertion mismatch on a response the
target really produced (wrong value, missing field, a 404 for an unbuilt
endpoint). An infra failure is anything that prevented a real check:
transport errors (refused, DNS, TLS, timeout), unrendered ``{{VAR}}``s, a
5xx or 401/403/407 the eval did not ask for, a non-JSON body under a
JSONPath assertion, or an evaluator crash / invalid pattern.
"""

from __future__ import annotations

from typing import Any

PASSED = "passed"
BEHAVIORAL = "behavioral"
INFRA = "infra"

_AUTH_STATUSES = frozenset({401, 403, 407})


def _expected_statuses(result: dict[str, Any]) -> set[int]:
    out: set[int] = set()
    for ev in result.get("evaluations", []):
        if ev.get("kind") == "status_eq":
            expected = (ev.get("detail") or {}).get("expected")
            if isinstance(expected, int):
                out.add(expected)
    return out


def _request_infra_reason(result: dict[str, Any]) -> str | None:
    if result.get("transport_error"):
        return f"transport: {result['transport_error']}"
    if result.get("substitution_missed"):
        return "unrendered variables: " + ",".join(result["substitution_missed"])
    status = int(result.get("response_status") or 0)
    if status in _expected_statuses(result):
        return None
    if status >= 500:
        return f"server error {status}"
    if status in _AUTH_STATUSES:
        return f"auth failure {status}"
    if not result.get("evaluations"):
        return "no evaluations ran"
    return None


def _eval_infra_reason(ev: dict[str, Any], result: dict[str, Any]) -> str | None:
    if ev.get("error"):
        return f"evaluator error: {ev['error']}"
    detail = ev.get("detail") or {}
    if "invalid_pattern" in detail:
        return f"invalid pattern: {detail['invalid_pattern']}"
    body = result.get("response_body_excerpt")
    status = int(result.get("response_status") or 0)
    if (
        str(ev.get("kind", "")).startswith("json_path")
        and isinstance(body, str)
        and body.strip()
        and status < 400
    ):
        return "parse: response body is not JSON"
    return None


def classify_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per check: request, evaluation, kind, outcome, reason."""
    checks: list[dict[str, Any]] = []
    for result in results:
        base = {
            "collection": result.get("collection"),
            "request": result.get("request_name"),
            "status": result.get("response_status"),
        }
        req_reason = _request_infra_reason(result)
        evals = result.get("evaluations") or []
        if req_reason is not None and not evals:
            checks.append({**base, "evaluation": None, "kind": None,
                           "outcome": INFRA, "reason": req_reason})
            continue
        for ev in evals:
            rec = {**base, "evaluation": ev.get("name"), "kind": ev.get("kind")}
            reason = req_reason or (None if ev.get("passed") else _eval_infra_reason(ev, result))
            if reason is not None:
                rec.update(outcome=INFRA, reason=reason)
            elif ev.get("passed"):
                rec.update(outcome=PASSED, reason=None)
            else:
                rec.update(outcome=BEHAVIORAL, reason=_mismatch(ev))
            checks.append(rec)
    return checks


def _mismatch(ev: dict[str, Any]) -> str:
    detail = ev.get("detail") or {}
    if "expected" in detail:
        return f"expected {detail.get('expected')!r}, observed {detail.get('observed')!r}"
    return "assertion mismatch"


def summarize(checks: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {k: sum(1 for c in checks if c["outcome"] == k) for k in (PASSED, BEHAVIORAL, INFRA)}
    return {
        "total_checks": len(checks),
        "passed": counts[PASSED],
        "behavioral_failures": counts[BEHAVIORAL],
        "infra_failures": counts[INFRA],
        "failures": [c for c in checks if c["outcome"] != PASSED],
    }
