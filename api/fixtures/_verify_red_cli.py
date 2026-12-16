"""CLI for ``python -m api.fixtures.verify_red``."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx

from api.fixtures.verify_red import (
    EXIT_CODES,
    SPEC_INVALID,
    VALID_RED,
    HttpBundleRunner,
    compute_bundle_sha256,
    lint_fixture_bundle,
    verify_bundle_sha256,
    verify_red_before_green,
)

EXIT_USAGE = 64
EXIT_TAMPERED = 6


def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load_selectors(path: str | None) -> list[str] | None:
    if path is None:
        return None
    text = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return [ln.strip() for ln in text.splitlines() if ln.strip()]
    return [str(s) for s in data]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m api.fixtures.verify_red", description=__doc__)
    p.add_argument("--feature-bundle", required=True, help="candidate feature bundle JSON")
    p.add_argument("--ratchet-bundle", action="append", default=[],
                   help="existing regression bundle JSON (repeatable)")
    p.add_argument("--base-url", help="target base URL; overrides {{BASE_URL}}")
    p.add_argument("--environment", help="bundle environment to take variables from")
    p.add_argument("--var", action="append", default=[], metavar="KEY=VALUE",
                   help="extra substitution variable (repeatable)")
    p.add_argument("--require-negative", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--contract-selectors", help="JSON list or newline file of allowed selectors")
    p.add_argument("--expect-sha256", help="fail (exit 6) if the bundle digest differs")
    p.add_argument("--lint-only", action="store_true", help="lint + digest, no HTTP")
    p.add_argument("--timeout-s", type=float, default=10.0)
    p.add_argument("--output", help="also write the JSON report to this path")
    return p


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        feature = _load_json(args.feature_bundle)
        ratchets = [_load_json(p) for p in args.ratchet_bundle]
        selectors = _load_selectors(args.contract_selectors)
        variables = dict(v.split("=", 1) for v in args.var)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return EXIT_USAGE

    if args.expect_sha256 and not verify_bundle_sha256(feature, args.expect_sha256):
        report: dict[str, Any] = {"verdict": "TAMPERED", "exit_code": EXIT_TAMPERED,
                                  "bundle_sha256": compute_bundle_sha256(feature),
                                  "expected_sha256": args.expect_sha256}
    elif args.lint_only:
        lint = lint_fixture_bundle(feature, require_negative=args.require_negative,
                                   contract_selectors=selectors)
        verdict = SPEC_INVALID if any(i["severity"] == "error" for i in lint) else VALID_RED
        report = {"verdict": "LINT_OK" if verdict == VALID_RED else verdict,
                  "exit_code": EXIT_CODES[verdict],
                  "bundle_sha256": compute_bundle_sha256(feature), "lint_issues": lint}
    else:
        runner = HttpBundleRunner(args.base_url, environment=args.environment,
                                  variables=variables, transport=transport,
                                  timeout_s=args.timeout_s)
        report = asyncio.run(verify_red_before_green(
            feature, runner=runner, ratchet_bundles=ratchets,
            require_negative=args.require_negative, contract_selectors=selectors,
        ))
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    print(text)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    return int(report["exit_code"])
