"""The per-attempt error record's two reducers (pagehub-io/pagehub#372):
``exception_chain`` (class names and errno only) and ``safe_target``
(scheme, host and port only, or a fixed marker)."""

from __future__ import annotations

import errno
import json
import socket

import httpcore
import httpx
import pytest

from api.runs._attempt_errors import (
    CHAIN_MAX,
    OTHER_CLASS,
    WITHHELD_TARGET,
    exception_chain,
    safe_target,
)

C = "CANARYvalue"


def _raised(outer: BaseException, cause: BaseException | None = None) -> BaseException:
    try:
        raise outer from cause
    except BaseException as e:  # noqa: BLE001
        return e


# ---------- exception_chain ----------


def test_chain_follows_cause_and_carries_errno() -> None:
    reset = ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")
    e = _raised(httpx.ReadError(""), _raised(httpcore.ReadError(), reset))
    assert exception_chain(e) == [
        {"error_class": "ReadError", "errno": None},
        {"error_class": "ReadError", "errno": None},
        {"error_class": "ConnectionResetError", "errno": errno.ECONNRESET},
    ]


def test_chain_follows_context_even_when_suppressed() -> None:
    try:
        try:
            raise ConnectionResetError(errno.ECONNRESET, "x")
        except OSError:
            raise httpx.ReadError("") from None
    except httpx.ReadError as e:
        got = exception_chain(e)
    assert [(x["error_class"], x["errno"]) for x in got] == [
        ("ReadError", None), ("ConnectionResetError", errno.ECONNRESET),
    ]


def test_chain_prefers_cause_over_context() -> None:
    try:
        try:
            raise KeyError("ctx")
        except KeyError:
            raise httpx.ReadError("") from BrokenPipeError(errno.EPIPE, "x")
    except httpx.ReadError as e:
        got = exception_chain(e)
    assert [x["error_class"] for x in got] == ["ReadError", "BrokenPipeError"]


def test_chain_follows_a_falsy_cause() -> None:
    class Falsy(OSError):
        def __bool__(self) -> bool:
            return False

    got = exception_chain(_raised(httpx.ReadError(""), Falsy(errno.ECONNRESET, "x")))
    assert [x["errno"] for x in got] == [None, errno.ECONNRESET]


def test_chain_descends_exception_groups() -> None:
    """anyio raises a group when every address of a name failed."""
    group = ExceptionGroup(C, [
        ConnectionRefusedError(errno.ECONNREFUSED, C), OSError(errno.EHOSTUNREACH, C),
    ])
    got = exception_chain(_raised(httpx.ConnectError(C), group))
    assert [(x["error_class"], x["errno"]) for x in got] == [
        ("ConnectError", None), ("ExceptionGroup", None),
        ("ConnectionRefusedError", errno.ECONNREFUSED), ("OSError", errno.EHOSTUNREACH),
    ]


def test_chain_survives_a_cycle() -> None:
    a, b = httpx.ReadError(""), ConnectionResetError(errno.ECONNRESET, "x")
    a.__cause__, b.__cause__ = b, a
    assert len(exception_chain(a)) == 2


def test_chain_is_bounded_in_depth_and_breadth() -> None:
    deep: BaseException = OSError(errno.EPIPE, "x")
    for _ in range(50):
        deep = _raised(httpx.ReadError(""), deep)
    assert len(exception_chain(deep)) == CHAIN_MAX
    wide = ExceptionGroup("g", [OSError(errno.EPIPE, "x") for _ in range(50)])
    assert len(exception_chain(wide)) == CHAIN_MAX


def test_chain_records_no_free_text() -> None:
    inner = OSError(errno.ECONNRESET, f"strerror {C}", f"/file/{C}", None, f"/file2/{C}")
    inner.add_note(f"note {C}")
    outer = httpx.RemoteProtocolError(f"illegal status line: bytearray(b'{C}')")
    outer.add_note(C)
    outer.request = httpx.Request("POST", f"http://u:{C}@h/{C}?q={C}", headers={"A": C}, content=C)
    got = exception_chain(_raised(outer, _raised(inner, ValueError(C))))
    assert C not in json.dumps(got)
    assert [x["error_class"] for x in got] == ["RemoteProtocolError", "ConnectionResetError", "ValueError"]
    assert all(set(x) == {"error_class", "errno"} for x in got)


def test_class_name_must_be_a_real_known_class() -> None:
    made_up = type(C, (Exception,), {})
    forged = type(C, (Exception,), {"__module__": "httpx"})
    shadow = type("ReadError", (Exception,), {"__module__": "httpx"})
    odd_module = type(C, (Exception,), {"__module__": 5})
    nested = type(C, (Exception,), {"__module__": "httpx", "__qualname__": "ReadError"})
    for cls in (made_up, forged, shadow, odd_module, nested):
        assert exception_chain(cls("x")) == [{"error_class": OTHER_CLASS, "errno": None}], cls


def test_class_of_an_unlisted_module_is_not_named(monkeypatch: pytest.MonkeyPatch) -> None:
    here = __import__("sys").modules[__name__]
    cls = type(C, (Exception,), {"__module__": __name__})
    monkeypatch.setattr(here, C, cls, raising=False)
    assert exception_chain(cls())[0]["error_class"] == OTHER_CLASS


def test_errno_only_known_ints_from_the_oserror_slot() -> None:
    class Sneaky(OSError):
        @property
        def errno(self):  # noqa: ANN201
            return 13

    class Plain(Exception):
        errno = 104

    class IntSub(int):
        pass

    assert exception_chain(Sneaky(errno.ECONNRESET, "x"))[0]["errno"] == errno.ECONNRESET
    assert exception_chain(Plain())[0]["errno"] is None
    for bad in (C, 4111111111111111, -99999, True, IntSub(104), None, 104.0):
        assert exception_chain(OSError(bad, "x"))[0]["errno"] is None, bad
    assert exception_chain(socket.gaierror(socket.EAI_NONAME, "x"))[0]["errno"] == socket.EAI_NONAME
    # Resolver codes mean something only on gaierror.
    assert exception_chain(OSError(socket.EAI_NONAME, "x"))[0]["errno"] is None


# ---------- safe_target ----------


@pytest.mark.parametrize(("url", "want"), [
    ("http://target.test/x", "http://target.test"),
    ("https://target.test", "https://target.test"),
    ("http://target.test:8001/a/b", "http://target.test:8001"),
    ("http://127.0.0.1:8001?x=1", "http://127.0.0.1:8001"),
    ("http://host.docker.internal:8001#f", "http://host.docker.internal:8001"),
    ("http://[::1]:8001/x", "http://[::1]:8001"),
    (f"http://target.test/{C}?q={C}#{C}", "http://target.test"),
    (f"http://target.test?{C}", "http://target.test"),
    (f"http://target.test#{C}", "http://target.test"),
])
def test_target_is_scheme_host_port_only(url: str, want: str) -> None:
    assert safe_target(url, {}, set()) == want


@pytest.mark.parametrize("url", [
    "", "/x", "target.test/x", f"u:{C}@host/x", f"//u:{C}@host/x", f"{C}://host/x", f"ftp://{C}/x",
    f"http://u:{C}@host/x", f"http://{C}@host/x", f"http://{C}/pw@host/x", f"http://u:123/{C}@host/x",
    f"http://{C}?pw@host/x", f"http://{C}#pw@host/x", f"http://{C}\\@host/x",
    f"http://{C}%40host/x", f"http://{C}%2Fhost", f"http://a b{C}/x", f"http://{C}\n.test/x",
    f"http://{C}\x00/x", f"http://{C}é.test/x", f"http://host:{C}/x", "http://host:123456/x",
    "http://host:99999/x", "http://host:/x", "http://host:١٢/x", "http:///x", "http://", f"http://[{C}]/x",
    f"http://[fe80::1%{C}]/x", "http://h;x/", "http://h,x/", f"http://{'a' * 300}/x", "http://-h/x",
    "{{BASE_URL}}/x", "http://{{H}}/x", "http://a{{H}}b.test/x", "http://h{{H}}/x", "http://h:{{P}}/x", "http://h:80{{P}}/x",
    "http://u:{{T}}@h/x", "{{S}}://h/x", "http://{h/x",
])
def test_odd_or_unresolved_target_is_the_fixed_marker(url: str) -> None:
    assert safe_target(url, {}, set()) == WITHHELD_TARGET


def test_target_renders_plain_variables_only() -> None:
    assert safe_target("{{BASE_URL}}/x", {"BASE_URL": "http://h.test:80"}, set()) == "http://h.test:80"
    # Nothing a variable's VALUE spells is rendered again.
    assert safe_target("{{A}}/x", {"A": "http://{{B}}", "B": C}, set()) == WITHHELD_TARGET
    assert safe_target("http://{{A}}B}}/x", {"A": "{{", "B": C}, set()) == WITHHELD_TARGET


@pytest.mark.parametrize("secret", [
    "CANARYpre/CANARYsuf", "CANARYpre?CANARYsuf", "CANARYpre#CANARYsuf", "xxCANARYpre", "CANARYpre",
    "canaryPRE/canarysuf", "p://canarypre", "CANARYpreCANARYsuf", "CANARYpre CANARYsuf", "ARYp",
])
def test_target_never_shows_part_of_a_stored_secret(secret: str) -> None:
    """A plain variable or a literal that spells a stored secret, or a part of it."""
    tail = {"CANARYpre?CANARYsuf": "?", "CANARYpre#CANARYsuf": "#"}.get(secret, "/")
    assert safe_target(f"http://CANARYpre{tail}CANARYsuf", {}, {secret}) == WITHHELD_TARGET


def test_target_with_its_secrets_after_the_authority_is_kept() -> None:
    assert safe_target("http://target.test/hook/{{T}}?k={{T}}", {}, {"CANARYpre?suf"}) == "http://target.test"
    assert safe_target("http://target.test/lit?k=SECRETlit", {}, {"SECRETlit"}) == "http://target.test"
