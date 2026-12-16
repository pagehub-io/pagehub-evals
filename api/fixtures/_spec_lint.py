"""Static spec-quality linter for EDD feature bundles.

Pure: no DB, no network. Validates a candidate bundle against
``FixtureBundle`` and rejects vacuous / weak evals with machine-readable
codes before any request is fired.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any

from pydantic import ValidationError

from api.fixtures.schemas import FixtureBundle, FixtureRequest

SCHEMA_INVALID = "SCHEMA_INVALID"
EMPTY_EVALUATIONS = "EMPTY_EVALUATIONS"
STATUS_ONLY_ASSERTIONS = "STATUS_ONLY_ASSERTIONS"
MISSING_NEGATIVE_OR_EDGE_CASE = "MISSING_NEGATIVE_OR_EDGE_CASE"
BRITTLE_SELECTOR = "BRITTLE_SELECTOR"
INVALID_JSONPATH = "INVALID_JSONPATH"

_NEGATIVE_KINDS = frozenset({"json_path_not_exists", "json_path_not_contains", "json_path_neq"})
_NEGATIVE_WORDS = re.compile(
    r"invalid|unauthori[sz]ed|forbidden|not[-_ ]?found|missing|empty|boundary|edge|"
    r"negative|reject|error|denied|overflow|limit",
    re.IGNORECASE,
)
_SELECTOR_KEYS = frozenset({"selector", "css", "locator", "element", "target_selector"})
_BRITTLE_SELECTOR = re.compile(
    r":nth-(?:child|of-type|last-child|last-of-type)\("  # positional
    r"|\.(?:css|sc|jsx|emotion|styled)-[A-Za-z0-9]{4,}"  # css-in-js hashes
    r"|\.[A-Za-z][\w-]*__[\w-]*?[A-Za-z0-9]{5,}\b"  # css-modules name__hash
    r"|\.[a-z]{1,3}[0-9][A-Za-z0-9]{4,}\b"  # minified hash classes (.a1b2c3)
)


def issue(code: str, severity: str, message: str, location: str) -> dict[str, str]:
    return {"code": code, "severity": severity, "message": message, "location": location}


def parse_bundle(raw: dict[str, Any]) -> tuple[FixtureBundle | None, list[dict[str, str]]]:
    try:
        return FixtureBundle.model_validate(raw), []
    except ValidationError as exc:
        return None, [
            issue(SCHEMA_INVALID, "error", e["msg"], ".".join(str(p) for p in e["loc"]) or "$")
            for e in exc.errors()
        ]


def feature_groups(bundle: FixtureBundle) -> list[tuple[str, list[FixtureRequest]]]:
    """Each collection with its requests; a collection-less bundle is one group."""
    by_name = {r.name: r for r in bundle.requests}
    if not bundle.collections:
        return [("<bundle>", list(bundle.requests))]
    return [(c.name, [by_name[n] for n in c.items]) for c in bundle.collections]


def _is_negative(req: FixtureRequest) -> bool:
    if _NEGATIVE_WORDS.search(req.name):
        return True
    for ev in req.evaluations:
        kind, cfg = ev.kind.value, ev.config
        if kind in _NEGATIVE_KINDS or _NEGATIVE_WORDS.search(ev.name):
            return True
        if kind == "status_eq" and int(cfg.get("expected", 0)) >= 400:
            return True
        if kind == "json_path_eq" and cfg.get("expected") in ([], {}, "", 0, None, False):
            return True
        if kind == "json_path_cmp":  # numeric boundary assertion
            return True
    return False


def _selector_strings(value: Any, key: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _selector_strings(v, str(k).lower())
    elif isinstance(value, list):
        for v in value:
            yield from _selector_strings(v, key)
    elif isinstance(value, str) and key in _SELECTOR_KEYS:
        yield value


def lint_fixture_bundle(
    raw: dict[str, Any],
    *,
    require_negative: bool = True,
    contract_selectors: Iterable[str] | None = None,
) -> list[dict[str, str]]:
    """Return lint issues (``severity`` is ``error`` or ``warning``)."""
    bundle, issues = parse_bundle(raw)
    if bundle is None:
        return issues
    for group, requests in feature_groups(bundle):
        kinds: list[str] = []
        for req in requests:
            loc = f"collections[{group}].requests[{req.name}]"
            if not req.evaluations:
                issues.append(issue(EMPTY_EVALUATIONS, "error", "request has zero evaluations", loc))
            for ev in req.evaluations:
                kinds.append(ev.kind.value)
                path = ev.config.get("path")
                if isinstance(path, str) and not path.startswith("$"):
                    issues.append(issue(INVALID_JSONPATH, "error",
                                        f"JSONPath {path!r} must start with '$'",
                                        f"{loc}.evaluations[{ev.name}]"))
        if kinds and all(k == "status_eq" for k in kinds):
            issues.append(issue(
                STATUS_ONLY_ASSERTIONS, "error",
                "collection asserts only HTTP status; add body/JSONPath/behavioral assertions",
                f"collections[{group}]",
            ))
    if bundle.requests and not any(_is_negative(r) for r in bundle.requests):
        issues.append(issue(
            MISSING_NEGATIVE_OR_EDGE_CASE, "error" if require_negative else "warning",
            "bundle has no negative/error/boundary/empty-state assertion", "$",
        ))
    if contract_selectors is not None:
        allowed = set(contract_selectors)
        for req in bundle.requests:
            sources = [req.body, req.headers] + [ev.config for ev in req.evaluations]
            for sel in _selector_strings(sources):
                if sel not in allowed and _BRITTLE_SELECTOR.search(sel):
                    issues.append(issue(BRITTLE_SELECTOR, "error",
                                        f"uncontracted brittle selector {sel!r}",
                                        f"requests[{req.name}]"))
    return issues
