"""``execute_run`` keeps what each failed attempt failed with, and nothing a
peer, an exception's text or a credential could put there
(pagehub-io/pagehub#372). Real sockets and the real httpx where it matters."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import errno
import json
import logging
import socket
import struct
import sys
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

import httpx
import pytest

from api.runs import engine as engine_mod
from api.runs.schemas import RunEvidence
from api.tests.test_engine_retry_budget import _eval, _evidence, _item, _run, _Script
from api.tests.test_runs_engine_concurrency import _initial_read_row

MARKER = "(target withheld)"


def _classes(entry: dict[str, Any]) -> list[str]:
    return [link["error_class"] for link in entry["chain"]]


@contextlib.contextmanager
def _environment(variables: dict[str, str], secrets: dict[str, str]):
    """Give the run an environment: plain variables plus stored secrets."""

    async def _load(_conn, _env_id):  # noqa: ANN001, ANN202
        return {**variables, **secrets}, set(secrets)

    row = _initial_read_row(collection_id=uuid4(), environment_id=uuid4())
    with (
        patch.object(engine_mod, "load_substitution_map_with_secret_keys", _load),
        patch("api.tests.test_engine_retry_budget._initial_read_row", lambda **_: row),
    ):
        yield


@contextlib.asynccontextmanager
async def _peer(first: Callable[[bytes, asyncio.StreamWriter], Any]) -> AsyncIterator[int]:
    """A server whose first connection runs ``first``; later ones answer 200."""
    seen = 0

    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        nonlocal seen
        seen += 1
        head = await r.readuntil(b"\r\n\r\n")
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                head += await r.readexactly(int(line.split(b":")[1]))
        if seen == 1:
            first(head, w)
        else:
            w.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\nok")
            await w.drain()
        w.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


def _reset(_head: bytes, w: asyncio.StreamWriter) -> None:
    # Winsock uses two unsigned shorts for linger, POSIX uses two ints.
    linger = struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0)
    w.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
    w.transport.abort()


# ---------- what is kept ----------


@pytest.mark.asyncio
async def test_real_connection_reset_shows_errno_on_a_passed_run() -> None:
    rid = uuid4()
    async with _peer(_reset) as port:
        item = _item(rid=rid, url=f"http://127.0.0.1:{port}/x")
        ev = _evidence(await _run([item], [_eval(rid)], None, _TRANSIENT_BASE_DELAY_MS=1))
    r = ev["evidence"]["requests"][0]
    assert ev["status"] == "passed" and r["attempts"] == 2 and r["transport_error"] is None
    (entry,) = r["attempt_errors"]
    assert set(entry) == {"attempt", "chain", "elapsed_ms", "target"}
    assert entry["attempt"] == 1 and entry["target"] == f"http://127.0.0.1:{port}"
    assert isinstance(entry["elapsed_ms"], int) and entry["elapsed_ms"] >= 0
    # Windows Proactor reports a reset during read as EOF. Both HTTP
    # layers surface a protocol error and have no OS errno to preserve.
    if sys.platform == "win32" and isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop):
        assert entry["chain"] == [{"error_class": "RemoteProtocolError", "errno": None}] * 2
        return
    assert entry["chain"][0] == {"error_class": "ReadError", "errno": None}
    assert entry["chain"][-1] == {"error_class": "ConnectionResetError", "errno": errno.ECONNRESET}


@pytest.mark.asyncio
async def test_real_refused_connect_shows_errno() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    rid = uuid4()
    item = _item(rid=rid, url=f"http://127.0.0.1:{port}/x")
    r = _evidence(await _run([item], [_eval(rid)], None, _TRANSIENT_BASE_DELAY_MS=1))["evidence"]["requests"][0]
    assert [a["attempt"] for a in r["attempt_errors"]] == [1, 2, 3, 4]
    # Windows ConnectEx failures can map to EINVAL in the Python errno slot.
    expected = errno.ECONNREFUSED
    if sys.platform == "win32" and isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop):
        expected = errno.EINVAL
    for a in r["attempt_errors"]:
        assert {"error_class": "ConnectionRefusedError", "errno": expected} in a["chain"]


@pytest.mark.asyncio
async def test_silent_refire_keeps_every_attempt_error() -> None:
    """Two transport errors then a pass: the run passes (verdict unchanged),
    but the evidence keeps BOTH failed attempts, not only the final one."""
    rid = uuid4()
    script = _Script([httpx.ReadTimeout("slow one"), httpx.ConnectError("refused two"), (200, {})])
    conn = await _run([_item(rid=rid, timeout_ms=1500)], [_eval(rid)], script, _TRANSIENT_BASE_DELAY_MS=1)
    ev = _evidence(conn)
    r = ev["evidence"]["requests"][0]
    assert ev["status"] == "passed" and r["attempts"] == 3
    assert r["transport_error"] is None
    assert [(a["attempt"], _classes(a)) for a in r["attempt_errors"]] == [
        (1, ["ReadTimeout"]), (2, ["ConnectError"]),
    ]
    assert all(a["target"] == "http://target.test" for a in r["attempt_errors"])


@pytest.mark.asyncio
async def test_exhausted_attempts_keep_all_four_and_final_error_is_unchanged() -> None:
    rid = uuid4()
    script = _Script([httpx.ReadTimeout("slow")] * 4)
    conn = await _run([_item(rid=rid, timeout_ms=1500)], [_eval(rid)], script, _TRANSIENT_BASE_DELAY_MS=1)
    r = _evidence(conn)["evidence"]["requests"][0]
    assert [a["attempt"] for a in r["attempt_errors"]] == [1, 2, 3, 4]
    # The final transport_error is still the last attempt's, byte for byte.
    assert r["transport_error"] == "ReadTimeout: slow (timeout_ms=1500)"


@pytest.mark.asyncio
async def test_attempt_ceiling_is_recorded_per_attempt() -> None:
    rid = uuid4()

    async def never_finishes():
        await asyncio.sleep(5)

    script = _Script([never_finishes] * 2 + [(200, {})])
    conn = await _run(
        [_item(rid=rid, timeout_ms=100)], [_eval(rid)], script,
        _TRANSIENT_BASE_DELAY_MS=1, _ATTEMPT_CEILING_EXTRA_SECONDS=0.02,
    )
    r = _evidence(conn)["evidence"]["requests"][0]
    assert r["attempts"] == 3
    assert [(a["attempt"], _classes(a)[0]) for a in r["attempt_errors"]] == [
        (1, "TimeoutError"), (2, "TimeoutError"),
    ]


@pytest.mark.asyncio
async def test_non_transient_transport_error_recorded_once() -> None:
    rid = uuid4()
    script = _Script([httpx.LocalProtocolError("Illegal header value b' lead'"), (200, {})])
    conn = await _run([_item(rid=rid)], [_eval(rid)], script, _TRANSIENT_BASE_DELAY_MS=1)
    r = _evidence(conn)["evidence"]["requests"][0]
    assert r["attempts"] == 1
    assert [(a["attempt"], _classes(a)) for a in r["attempt_errors"]] == [(1, ["LocalProtocolError"])]


@pytest.mark.asyncio
async def test_other_exception_is_recorded() -> None:
    rid = uuid4()
    conn = await _run([_item(rid=rid)], [_eval(rid)], _Script([ValueError("x")]), _TRANSIENT_BASE_DELAY_MS=1)
    r = _evidence(conn)["evidence"]["requests"][0]
    assert [(a["attempt"], _classes(a)) for a in r["attempt_errors"]] == [(1, ["ValueError"])]


@pytest.mark.asyncio
async def test_status_retry_is_not_a_transport_error_record() -> None:
    """A 503 re-fire is retried, but it is not a transport error: no entry."""
    rid = uuid4()
    script = _Script([(503, {}), (200, {})])
    conn = await _run([_item(rid=rid)], [_eval(rid)], script, _TRANSIENT_BASE_DELAY_MS=1)
    r = _evidence(conn)["evidence"]["requests"][0]
    assert r["attempts"] == 2 and r["attempt_errors"] == []


@pytest.mark.asyncio
async def test_blocked_item_records_no_attempt_errors() -> None:
    """A header the sanitiser drops never fires, so there is no attempt to record."""
    rid = uuid4()
    item = _item(rid=rid) | {"headers": {"X-Bad": "a\nb"}}
    conn = await _run([item], [_eval(rid)], None, _TRANSIENT_BASE_DELAY_MS=1)
    r = _evidence(conn)["evidence"]["requests"][0]
    assert r["attempts"] == 0 and r["attempt_errors"] == []


@pytest.mark.asyncio
async def test_unrendered_url_fired_attempt_is_recorded() -> None:
    rid = uuid4()
    conn = await _run([_item(rid=rid, url="{{BASE_URL}}/x")], [_eval(rid)], None, _TRANSIENT_BASE_DELAY_MS=1)
    r = _evidence(conn)["evidence"]["requests"][0]
    assert [(a["attempt"], _classes(a)[0], a["target"]) for a in r["attempt_errors"]] == [
        (1, "UnsupportedProtocol", MARKER),
    ]


def test_attempt_errors_default_empty_for_old_evidence() -> None:
    ev = RunEvidence.model_validate({"requests": [{
        "request_id": str(uuid4()), "request_name": "r", "method": "GET", "url": "http://x",
        "response_status": 200, "latency_ms": 1, "passed": True,
    }]})
    assert ev.requests[0].attempt_errors == []


# ---------- what is never kept ----------

# The marks every canary below carries, in each form a peer could send back.
_MARKS = ["CANARY", "canary", "Q0FOQVJZ", "YRANAC", "%43%41%4E%41%52%59", "C.A.N.A.R.Y", "43414e415259"]


def _assert_clean(text: str) -> None:
    for mark in _MARKS:
        assert mark not in text, f"{mark} in {text[:400]}"


def _reflect(head: bytes, w: asyncio.StreamWriter) -> None:
    """A malformed status line carrying the whole request back, in many forms."""
    raw = b" ".join(head.split())
    secret = b"CANARYstored/pre?suf"
    forms = [
        raw, secret, quote(secret).encode(), b"".join(b"%%%02X" % c for c in secret),
        base64.b64encode(secret), secret[::-1], b".".join(bytes([c]) for c in secret), secret.hex().encode(),
        secret[:9] + b" " + secret[9:],
    ]
    w.write(b" ".join(forms) + b"\r\n\r\n")


@pytest.mark.asyncio
async def test_reflected_request_never_reaches_evidence_or_logs(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str],
) -> None:
    """A peer answers attempt 1 with the request it was sent, then passes."""
    rid = uuid4()
    caplog.set_level(logging.INFO)
    async with _peer(_reflect) as port:
        item = _item(rid=rid, url="{{BASE_URL}}/CANARYpath/{{T}}?tok=CANARYquery&t={{T}}#CANARYfrag") | {
            "method": "POST",
            "headers": {
                "Authorization": "Bearer CANARYbearer", "X-Signature": "CANARYsig", "X-Token": "{{T}}",
            },
            "body": {"k": "CANARYbody", "t": "{{T}}"},
        }
        with _environment({"BASE_URL": f"http://127.0.0.1:{port}"}, {"T": "CANARYstored/pre?suf"}):
            ev = _evidence(await _run([item], [_eval(rid)], None, _TRANSIENT_BASE_DELAY_MS=1))
    r = ev["evidence"]["requests"][0]
    assert ev["status"] == "passed" and r["attempts"] == 2
    (entry,) = r["attempt_errors"]
    assert _classes(entry)[0] == "RemoteProtocolError"
    assert entry["target"] == f"http://127.0.0.1:{port}"
    _assert_clean(json.dumps(r["attempt_errors"]))
    # Everything persisted, less the pre-existing top-level ``url`` (its
    # literal, non-secret parts are kept by design), and no stored secret there.
    _assert_clean(json.dumps(ev["evidence"] | {"requests": [r | {"url": ""}]}))
    assert "CANARYstored" not in r["url"]
    # httpx's own INFO line carries the URL of an answered request, as before
    # this record existed; nothing else may log any of it.
    _assert_clean("\n".join(
        logging.Formatter().format(rec) for rec in caplog.records if rec.name != "httpx"
    ))
    out, err = capsys.readouterr()
    _assert_clean(out + err)


@pytest.mark.asyncio
async def test_exception_text_notes_and_chain_text_never_kept(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str],
) -> None:
    rid = uuid4()
    caplog.set_level(logging.DEBUG)
    made_up = type("CANARYclass", (Exception,), {})
    steps: list[Any] = []
    for cls in (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError):
        e = cls("CANARYmessage")
        e.add_note("CANARYnote")
        inner = made_up("CANARYinner")
        inner.__context__ = OSError(errno.ECONNRESET, "CANARYstrerror", "CANARYfile")
        e.__cause__ = inner
        steps.append(e)
    conn = await _run([_item(rid=rid)], [_eval(rid)], _Script(steps + [(200, {})]), _TRANSIENT_BASE_DELAY_MS=1)
    ev = _evidence(conn)
    r = ev["evidence"]["requests"][0]
    assert ev["status"] == "passed" and len(r["attempt_errors"]) == 3
    for a in r["attempt_errors"]:
        assert a["chain"][-1] == {"error_class": "ConnectionResetError", "errno": errno.ECONNRESET}
    _assert_clean(json.dumps(ev["evidence"]))
    _assert_clean(caplog.text)
    out, err = capsys.readouterr()
    _assert_clean(out + err)


@pytest.mark.parametrize(("url", "secret", "want"), [
    ("http://t.test/hook/{{T}}", "CANARYpre?CANARYsuf", "http://t.test"),
    ("http://t.test/hook/{{T}}", "CANARYpre#CANARYsuf", "http://t.test"),
    ("http://t.test/hook/{{T}}", "CANARYpre/CANARYsuf", "http://t.test"),
    ("http://t.test/hook/{{T}}", "CANARYpre@CANARYsuf", "http://t.test"),
    ("http://t.test/hook/{{T}}", "C" * 495 + "CANARYlong" + "Y" * 600, "http://t.test"),
    ("http://u:{{T}}@host.test/x", "ab@CANARY/suf", MARKER),
    ("http://u:CANARYuser@target.test/x", "unused-secret", MARKER),
    ("http://{{T}}/x", "CANARYhost", MARKER),
    ("{{T}}/x", "http://CANARYhost", MARKER),
    ("http://t.test:{{T}}/x", "80/CANARY", MARKER),
    ("http://t.test{{T}}", "/CANARY", MARKER),
    ("http://{{PLAIN}}/CANARYsuf", "CANARYpre/CANARYsuf", MARKER),
    ("http://{{NESTED}}/x", "CANARYhost", MARKER),
])
@pytest.mark.asyncio
async def test_stored_secret_never_in_a_target(url: str, secret: str, want: str) -> None:
    rid = uuid4()
    script = _Script([httpx.ReadTimeout("slow"), (200, {})])
    with _environment({"PLAIN": "CANARYpre", "NESTED": "{{T}}"}, {"T": secret}):
        conn = await _run([_item(rid=rid, url=url)], [_eval(rid)], script, _TRANSIENT_BASE_DELAY_MS=1)
    entries = _evidence(conn)["evidence"]["requests"][0]["attempt_errors"]
    assert [a["target"] for a in entries] == [want]
    _assert_clean(json.dumps(entries))


@pytest.mark.asyncio
async def test_captured_value_never_in_a_target() -> None:
    """A response body (the peer's free text) may be captured under any name,
    including one that shadows a plain variable."""
    rid1, rid2 = uuid4(), uuid4()
    items = [
        _item("a", url="{{H}}/x", rid=rid1) | {"capture": {"H": "$.h"}},
        _item("b", url="{{H}}/x", rid=rid2) | {"position": 1},
    ]
    script = _Script([
        httpx.ReadTimeout("slow"), (200, {"h": "http://CANARYcaptured.test"}),
        httpx.ReadTimeout("slow"), (200, {}),
    ])
    with _environment({"H": "http://t.test"}, {}):
        conn = await _run(items, [_eval(rid1), _eval(rid2)], script, _TRANSIENT_BASE_DELAY_MS=1)
    r1, r2 = _evidence(conn)["evidence"]["requests"]
    assert [a["target"] for a in r1["attempt_errors"]] == ["http://t.test"]
    assert [a["target"] for a in r2["attempt_errors"]] == [MARKER]
    _assert_clean(json.dumps(r2["attempt_errors"]))


@pytest.mark.asyncio
async def test_long_url_is_not_stored_in_the_record() -> None:
    rid = uuid4()
    script = _Script([httpx.ReadTimeout("slow"), (200, {})])
    conn = await _run(
        [_item(rid=rid, url="http://t.test/" + "p" * 3000)], [_eval(rid)], script, _TRANSIENT_BASE_DELAY_MS=1,
    )
    assert len(json.dumps(_evidence(conn)["evidence"]["requests"][0]["attempt_errors"])) < 300
