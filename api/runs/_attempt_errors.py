"""What a failed attempt's record may hold (pagehub-io/pagehub#372).

Only facts nobody outside this codebase can write: exception class names,
errno ints, and the target's scheme, host and port. Never an exception's
text (a peer can echo the request into it), and never the URL's userinfo,
path, query or fragment: ``request_name`` already identifies the route.
"""

from __future__ import annotations

import errno
import re
import socket
import sys
from typing import Any

CHAIN_MAX = 8
OTHER_CLASS = "(other)"
WITHHELD_TARGET = "(target withheld)"

# Top-level packages whose exception classes may be named.
_NAMED_PACKAGES = frozenset({
    "builtins", "asyncio", "socket", "ssl", "json", "httpx", "httpcore", "h11", "anyio",
})
_RESOLVER_ERRNOS = frozenset(
    int(v) for k, v in vars(socket).items() if k.startswith("EAI_")
)
_TOKEN_RE = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")
# Anchored and fail-closed: a plain host (or a bracketed IPv6 literal), an
# optional port, then the end of the authority. No userinfo, no escapes.
_TARGET_RE = re.compile(
    r"(https?)://"
    r"([A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:.]{2,45}\])"
    r"(?::([0-9]{1,5}))?(?=[/?#]|\Z)"
)


def _class_name(exc: BaseException) -> str:
    """The class's name, only when it IS that name in a known package.

    ``type(text, ...)`` makes a class named anything, and ``__module__`` is
    settable, so the name is looked up and must give this very class.
    """
    cls = type(exc)
    module, name = cls.__module__, cls.__name__
    if not isinstance(module, str) or module.partition(".")[0] not in _NAMED_PACKAGES:
        return OTHER_CLASS
    if getattr(sys.modules.get(module), "__dict__", {}).get(name) is not cls:
        return OTHER_CLASS
    return name


def _errno(exc: BaseException) -> int | None:
    """The C-level errno slot (a subclass cannot override it), known codes only."""
    if not isinstance(exc, OSError):
        return None
    value = OSError.errno.__get__(exc)
    if type(value) is not int:
        return None
    if value in errno.errorcode:
        return value
    if isinstance(exc, socket.gaierror) and value in _RESOLVER_ERRNOS:
        return value
    return None


def exception_chain(exc: BaseException) -> list[dict[str, Any]]:
    """Class name and errno of ``exc`` and what caused it, outermost first.

    Follows ``__cause__`` (else ``__context__``, suppressed or not) and the
    members of an exception group, at most ``CHAIN_MAX`` links, cycle-safe.
    """
    links: list[dict[str, Any]] = []
    seen: set[int] = set()
    todo: list[BaseException] = [exc]
    while todo and len(links) < CHAIN_MAX:
        e = todo.pop(0)
        if id(e) in seen:
            continue
        seen.add(id(e))
        links.append({"error_class": _class_name(e), "errno": _errno(e)})
        members = list(e.exceptions) if isinstance(e, BaseExceptionGroup) else []
        cause = e.__cause__ if e.__cause__ is not None else e.__context__
        todo[:0] = members + ([cause] if cause is not None else [])
    return links


def safe_target(template: str, plain_vars: dict[str, str], secret_values: set[str]) -> str:
    """``scheme://host[:port]`` of a request URL, or ``WITHHELD_TARGET``.

    Works on the pre-substitution ``template``: only ``plain_vars`` (never a
    stored secret, never a captured value) are rendered, once. Any other
    ``{{VAR}}`` keeps its braces, which the host grammar refuses, so no part
    of a secret can be in the result however it would split the URL.
    """
    url = _TOKEN_RE.sub(lambda m: str(plain_vars.get(m.group(1), m.group(0))), template)
    m = _TARGET_RE.match(url)
    # An '@' past the match may mean that what looks like a host is userinfo.
    if m is None or "@" in url or int(m.group(3) or 0) > 65535:
        return WITHHELD_TARGET
    # A literal or a plain variable can still spell a stored secret (or the
    # start of one that runs on past the authority).
    host, folded = m.group(2).lower(), url.lower()
    for secret in (s.lower() for s in secret_values if s):
        at = folded.find(secret)
        if 0 <= at < m.end() or host in secret:
            return WITHHELD_TARGET
    return m.group(0)
