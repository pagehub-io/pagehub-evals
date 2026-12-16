"""Spec-quality linter + SHA-256 lock digest for api.fixtures.verify_red."""

from __future__ import annotations

import copy
import json

from api.fixtures.verify_red import (
    compute_bundle_sha256,
    lint_fixture_bundle,
    verify_bundle_sha256,
)
from api.tests._red_bundles import bundle, ev, feature_bundle, req


def _codes(issues: list[dict]) -> list[str]:
    return [i["code"] for i in issues]


def test_good_feature_bundle_is_clean() -> None:
    assert lint_fixture_bundle(feature_bundle()) == []


def test_schema_invalid_bundle() -> None:
    issues = lint_fixture_bundle({"version": 99, "requests": []})
    assert _codes(issues) == ["SCHEMA_INVALID"]


def test_empty_evaluations() -> None:
    b = feature_bundle()
    b["requests"][0]["evaluations"] = []
    issues = lint_fixture_bundle(b)
    assert "EMPTY_EVALUATIONS" in _codes(issues)
    hit = next(i for i in issues if i["code"] == "EMPTY_EVALUATIONS")
    assert hit["severity"] == "error" and "get-widget" in hit["location"]


def test_status_only_assertions() -> None:
    b = bundle(
        req("a", "{{BASE_URL}}/a", ev("ok", "status_eq", expected=200)),
        req("b-invalid", "{{BASE_URL}}/b", ev("bad", "status_eq", expected=400)),
    )
    assert _codes(lint_fixture_bundle(b)) == ["STATUS_ONLY_ASSERTIONS"]


def test_missing_negative_is_error_by_default_and_warning_when_disabled() -> None:
    b = bundle(req("get", "{{BASE_URL}}/x",
                   ev("ok", "status_eq", expected=200),
                   ev("name", "json_path_eq", path="$.name", expected="x")))
    [issue] = lint_fixture_bundle(b)
    assert issue["code"] == "MISSING_NEGATIVE_OR_EDGE_CASE" and issue["severity"] == "error"
    [issue] = lint_fixture_bundle(b, require_negative=False)
    assert issue["severity"] == "warning"


def test_empty_state_counts_as_edge_case() -> None:
    b = bundle(req("list", "{{BASE_URL}}/x",
                   ev("none-yet", "json_path_eq", path="$.items", expected=[])))
    assert lint_fixture_bundle(b) == []


def test_invalid_jsonpath_rejected() -> None:
    b = feature_bundle()
    b["requests"][0]["evaluations"][1]["config"]["path"] = "color"
    assert "INVALID_JSONPATH" in _codes(lint_fixture_bundle(b))


def test_brittle_selector_only_with_contract_list() -> None:
    b = feature_bundle()
    b["requests"][0]["body"] = {"selector": "div > li:nth-child(3)",
                                "steps": [{"css": ".css-1x2y3z4"}, {"css": "#checkout"}]}
    b["requests"][0]["method"] = "POST"
    assert lint_fixture_bundle(b) == []  # no contract declared → not checked
    issues = lint_fixture_bundle(b, contract_selectors=["#checkout"])
    assert _codes(issues) == ["BRITTLE_SELECTOR", "BRITTLE_SELECTOR"]
    contracted = ["#checkout", "div > li:nth-child(3)", ".css-1x2y3z4"]
    assert lint_fixture_bundle(b, contract_selectors=contracted) == []


def test_sha256_is_deterministic_across_formatting_and_key_order() -> None:
    b = feature_bundle()
    reordered = json.loads(json.dumps(b), object_pairs_hook=lambda kv: dict(reversed(kv)))
    pretty = json.dumps(b, indent=4)
    digest = compute_bundle_sha256(b)
    assert len(digest) == 64
    assert compute_bundle_sha256(reordered) == digest
    assert compute_bundle_sha256(pretty) == digest
    assert compute_bundle_sha256(pretty.encode("utf-8")) == digest


def test_sha256_detects_tampering() -> None:
    b = feature_bundle()
    lock = compute_bundle_sha256(b)
    tampered = copy.deepcopy(b)
    tampered["requests"][0]["evaluations"][1]["config"]["expected"] = "red"
    assert verify_bundle_sha256(b, lock)
    assert verify_bundle_sha256(b, lock.upper())
    assert not verify_bundle_sha256(tampered, lock)
    weakened = copy.deepcopy(b)
    weakened["requests"][0]["evaluations"].pop()
    assert compute_bundle_sha256(weakened) != lock
