"""Shared bundle builders for the verify_red tests."""

from __future__ import annotations

from typing import Any


def ev(name: str, kind: str, **config: Any) -> dict[str, Any]:
    return {"name": name, "kind": kind, "config": config}


def req(name: str, url: str, *evals: dict[str, Any], method: str = "GET") -> dict[str, Any]:
    return {"name": name, "method": method, "url": url, "evaluations": list(evals)}


def bundle(*requests: dict[str, Any], collection: str = "feature") -> dict[str, Any]:
    return {
        "version": 1,
        "environments": [{"name": "local", "variables": {"BASE_URL": "http://target.test"}}],
        "requests": list(requests),
        "collections": [{"name": collection, "items": [r["name"] for r in requests]}],
    }


def feature_bundle() -> dict[str, Any]:
    """A good EDD bundle: body assertion + an unauthorized negative case."""
    return bundle(
        req("get-widget", "{{BASE_URL}}/widgets/1",
            ev("ok", "status_eq", expected=200),
            ev("color", "json_path_eq", path="$.color", expected="blue")),
        req("widget-unauthorized", "{{BASE_URL}}/widgets/1?anon=1",
            ev("denied", "status_eq", expected=401),
            ev("err-code", "json_path_eq", path="$.error", expected="unauthorized")),
    )


def ratchet_bundle() -> dict[str, Any]:
    return bundle(
        req("health", "{{BASE_URL}}/health",
            ev("ok", "status_eq", expected=200),
            ev("up", "json_path_eq", path="$.status", expected="ok")),
        collection="ratchet",
    )
