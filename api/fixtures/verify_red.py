"""Red-Before-Green & Spec-Quality Validator for Eval-Driven Development.

Before a builder writes feature code, verify the new eval bundle is valid,
non-vacuous, and fails on unmodified main for the right (behavioral)
reason, while every existing ratchet bundle still passes.

    python -m api.fixtures.verify_red --feature-bundle new.json \\
        --ratchet-bundle existing.json --base-url http://127.0.0.1:9000

Prints a JSON report; exit code 0 only for ``VALID_RED``.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterable, Sequence
from typing import Any

from api.fixtures._red_classify import classify_results, summarize
from api.fixtures._red_runner import BundleRunner, HttpBundleRunner
from api.fixtures._spec_lint import lint_fixture_bundle, parse_bundle

VALID_RED = "VALID_RED"
VACUOUS_PASS = "VACUOUS_PASS"
INFRA_ERROR = "INFRA_ERROR"
RATCHET_BROKEN = "RATCHET_BROKEN"
SPEC_INVALID = "SPEC_INVALID"

EXIT_CODES = {VALID_RED: 0, SPEC_INVALID: 2, RATCHET_BROKEN: 3, VACUOUS_PASS: 4, INFRA_ERROR: 5}

__all__ = [
    "EXIT_CODES",
    "INFRA_ERROR",
    "RATCHET_BROKEN",
    "SPEC_INVALID",
    "VACUOUS_PASS",
    "VALID_RED",
    "BundleRunner",
    "HttpBundleRunner",
    "canonical_bundle_bytes",
    "compute_bundle_sha256",
    "lint_fixture_bundle",
    "verify_bundle_sha256",
    "verify_red_before_green",
]


def canonical_bundle_bytes(bundle: Any) -> bytes:
    """Sorted keys, compact separators, UTF-8. ``str``/``bytes`` are parsed first."""
    if isinstance(bundle, bytes | str):
        bundle = json.loads(bundle)
    return json.dumps(
        bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def compute_bundle_sha256(bundle: Any) -> str:
    """Deterministic lock digest: whitespace / key order never change it."""
    return hashlib.sha256(canonical_bundle_bytes(bundle)).hexdigest()


def verify_bundle_sha256(bundle: Any, expected: str) -> bool:
    """True iff ``bundle`` still matches the lock digest ``expected``."""
    return compute_bundle_sha256(bundle) == expected.strip().lower()


def _report(verdict: str, sha: str, lint: list, ratchet: Any, feature: Any, t0: float) -> dict:
    return {
        "verdict": verdict,
        "exit_code": EXIT_CODES[verdict],
        "bundle_sha256": sha,
        "lint_issues": lint,
        "ratchet_summary": ratchet,
        "feature_summary": feature,
        "duration_ms": int((time.monotonic() - t0) * 1000),
    }


async def verify_red_before_green(
    feature_bundle: dict[str, Any],
    *,
    runner: BundleRunner,
    ratchet_bundles: Sequence[dict[str, Any]] = (),
    require_negative: bool = True,
    contract_selectors: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Lint, run ratchets, run the feature bundle, return the verdict report."""
    t0 = time.monotonic()
    sha = compute_bundle_sha256(feature_bundle)
    lint = lint_fixture_bundle(
        feature_bundle, require_negative=require_negative, contract_selectors=contract_selectors
    )
    if any(i["severity"] == "error" for i in lint):
        return _report(SPEC_INVALID, sha, lint, None, None, t0)

    ratchet_checks: list[dict[str, Any]] = []
    for idx, raw in enumerate(ratchet_bundles):
        parsed, errors = parse_bundle(raw)
        if parsed is None:
            for e in errors:
                lint.append({**e, "location": f"ratchet[{idx}].{e['location']}"})
            return _report(SPEC_INVALID, sha, lint, None, None, t0)
        ratchet_checks.extend(classify_results(await runner(parsed)))
    ratchet_summary = summarize(ratchet_checks)
    if ratchet_summary["failures"]:
        return _report(RATCHET_BROKEN, sha, lint, ratchet_summary, None, t0)

    parsed_feature, _ = parse_bundle(feature_bundle)
    assert parsed_feature is not None  # lint already rejected schema errors
    feature_summary = summarize(classify_results(await runner(parsed_feature)))
    if feature_summary["infra_failures"]:
        verdict = INFRA_ERROR
    elif feature_summary["behavioral_failures"] == 0:
        verdict = VACUOUS_PASS
    else:
        verdict = VALID_RED
    return _report(verdict, sha, lint, ratchet_summary, feature_summary, t0)


if __name__ == "__main__":  # pragma: no cover - exercised via _verify_red_cli tests
    from api.fixtures._verify_red_cli import main

    raise SystemExit(main())
