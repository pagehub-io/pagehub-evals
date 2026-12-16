"""Red-before-green verdicts against an in-process target (httpx.MockTransport)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from api.fixtures._verify_red_cli import main
from api.fixtures.verify_red import HttpBundleRunner, compute_bundle_sha256, verify_red_before_green
from api.tests._red_bundles import feature_bundle, ratchet_bundle

Handler = Callable[[httpx.Request], httpx.Response]


def _target(*, built: bool = False, health: str = "ok", widget_status: int = 404) -> Handler:
    """``main`` today: health works; /widgets is unbuilt unless ``built``."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": health})
        if request.url.path.startswith("/widgets"):
            if "anon" in request.url.query.decode():
                return httpx.Response(401, json={"error": "unauthorized"})
            if built:
                return httpx.Response(200, json={"color": "blue"})
            return httpx.Response(widget_status, json={"detail": "Not Found"})
        return httpx.Response(404, json={"detail": "Not Found"})

    return handler


async def _verify(handler: Handler | httpx.AsyncBaseTransport, **kw) -> dict:
    transport = handler if isinstance(handler, httpx.AsyncBaseTransport) else httpx.MockTransport(handler)
    runner = HttpBundleRunner("http://target.test", transport=transport)
    return await verify_red_before_green(
        feature_bundle(), runner=runner, ratchet_bundles=[ratchet_bundle()], **kw
    )


async def test_valid_red_on_unbuilt_endpoint() -> None:
    report = await _verify(_target())
    assert report["verdict"] == "VALID_RED" and report["exit_code"] == 0
    assert report["bundle_sha256"] == compute_bundle_sha256(feature_bundle())
    assert report["ratchet_summary"]["passed"] == 2
    fs = report["feature_summary"]
    assert fs["infra_failures"] == 0 and fs["behavioral_failures"] == 2 and fs["passed"] == 2
    assert {f["request"] for f in fs["failures"]} == {"get-widget"}
    assert isinstance(report["duration_ms"], int)


async def test_vacuous_pass_when_feature_already_works() -> None:
    report = await _verify(_target(built=True))
    assert report["verdict"] == "VACUOUS_PASS" and report["exit_code"] != 0
    assert report["feature_summary"]["failures"] == []


async def test_ratchet_broken_short_circuits_feature_run() -> None:
    report = await _verify(_target(health="degraded"))
    assert report["verdict"] == "RATCHET_BROKEN" and report["exit_code"] != 0
    assert report["feature_summary"] is None
    assert report["ratchet_summary"]["failures"][0]["request"] == "health"


@pytest.mark.parametrize("status", [500, 503, 403])
async def test_infra_error_on_server_or_auth_failure(status: int) -> None:
    report = await _verify(_target(widget_status=status))
    assert report["verdict"] == "INFRA_ERROR" and report["exit_code"] != 0
    assert report["feature_summary"]["infra_failures"] >= 1


async def test_infra_error_on_connection_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        raise httpx.ConnectError("connection refused", request=request)

    report = await _verify(handler)
    assert report["verdict"] == "INFRA_ERROR"
    reasons = [f["reason"] for f in report["feature_summary"]["failures"]]
    assert any("ConnectError" in r for r in reasons)


async def test_infra_error_on_non_json_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if "anon" in request.url.query.decode():
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(200, text="<html>oops</html>")

    report = await _verify(handler)
    assert report["verdict"] == "INFRA_ERROR"
    assert any("parse" in f["reason"] for f in report["feature_summary"]["failures"])


async def test_spec_invalid_skips_run() -> None:
    calls: list[str] = []

    async def runner(_bundle):
        calls.append("x")
        return []

    bad = feature_bundle()
    bad["requests"][0]["evaluations"] = []
    report = await verify_red_before_green(bad, runner=runner)
    assert report["verdict"] == "SPEC_INVALID" and calls == []
    assert "EMPTY_EVALUATIONS" in [i["code"] for i in report["lint_issues"]]


def test_cli_end_to_end(tmp_path, capsys) -> None:
    feat, rat, out = tmp_path / "f.json", tmp_path / "r.json", tmp_path / "report.json"
    feat.write_text(json.dumps(feature_bundle()))
    rat.write_text(json.dumps(ratchet_bundle()))
    args = ["--feature-bundle", str(feat), "--ratchet-bundle", str(rat),
            "--base-url", "http://target.test", "--output", str(out)]
    assert main(args, transport=httpx.MockTransport(_target())) == 0
    report = json.loads(out.read_text())
    assert report["verdict"] == "VALID_RED"
    assert json.loads(capsys.readouterr().out)["verdict"] == "VALID_RED"
    assert main(args, transport=httpx.MockTransport(_target(built=True))) == 4

    lock = report["bundle_sha256"]
    assert main(["--feature-bundle", str(feat), "--lint-only", "--expect-sha256", lock]) == 0
    tampered = feature_bundle()
    tampered["requests"][0]["evaluations"].pop()
    feat.write_text(json.dumps(tampered))
    assert main(["--feature-bundle", str(feat), "--lint-only", "--expect-sha256", lock]) == 6
    assert main(["--feature-bundle", str(tmp_path / "missing.json")]) == 64
