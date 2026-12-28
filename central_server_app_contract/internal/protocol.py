"""The wire format of the internal API — the caller and the callee use this.

The internal API is how the services of one Central talk to each other:
a subapp asks another subapp (or the Central) for something under
``/internal/v1/…``, straight over loopback. It is not the public API
(``/api/v<N>``, tokens per app, for applications outside), and it is not
for browsers: the Central's proxy never forwards it.

There are no tokens to create or copy. The Central hands every service it
launches the same plant secret (``CONTER_INTERNAL_SECRET``) and the
service's own name (``CONTER_SERVICE_NAME``), and every call carries one
header that the contract writes and the contract checks::

    X-Conter-Internal: <caller>;<unix time>;<nonce>;<hmac-sha256 hex>

The signature covers the caller, the method, the path, the query string,
the time, the nonce and the SHA-256 of the body, so a header seen once
says nothing about any other call. A time more than
``CLOCK_SKEW_SECONDS`` away is refused, and so is a nonce already seen
within that window — everything runs on the same machine, so the clock
never gets in the way.

What this does and does not promise, on purpose: every service of a
Central trusts every other one. They share one secret, so any of them can
call any internal route of any other and could claim to be another; the
caller's name is for the callee's logs and decisions, not proof against a
sibling. Whoever can read a service's environment on the server — an
administrator of that machine — has the secret, the same as the SSO
secret today.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time

PREFIX = "/internal/v1"
HEADER = "X-Conter-Internal"

SECRET_ENV = "CONTER_INTERNAL_SECRET"
CENTRAL_URL_ENV = "CONTER_INTERNAL_URL"
SERVICE_NAME_ENV = "CONTER_SERVICE_NAME"

# The Central's own name in the directory and as a caller.
CENTRAL = "conter-central-server"

CLOCK_SKEW_SECONDS = 300

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_NONCE_RE = re.compile(r"^[0-9a-f]{16,64}$")
_SIG_RE = re.compile(r"^[0-9a-f]{64}$")


def is_valid_name(name: str) -> bool:
    """A service name as the Central registers them: lowercase, short."""
    return bool(_NAME_RE.match(name or ""))


def is_internal_path(path: str) -> bool:
    """Is ``path`` (as the app sees it, prefix stripped) internal?"""
    return path == PREFIX or path.startswith(PREFIX + "/")


def _canonical(caller: str, method: str, path: str, query: str, ts: int,
               nonce: str, body: bytes) -> bytes:
    return "\n".join((
        "internal-v1", caller, method.upper(), path, query, str(ts), nonce,
        hashlib.sha256(body or b"").hexdigest(),
    )).encode("utf-8")


def _mac(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def sign(secret: str, caller: str, method: str, path: str, query: str = "",
         body: bytes = b"", *, now: float | None = None,
         nonce: str | None = None) -> str:
    """The ``X-Conter-Internal`` value for one call.

    ``path`` is the decoded path the callee will see (``request.path``),
    ``query`` the raw query string as it goes on the wire, without ``?``.
    """
    if not secret:
        raise ValueError("no internal secret")
    if not is_valid_name(caller):
        raise ValueError(f"not a service name: {caller!r}")
    ts = int(time.time() if now is None else now)
    nonce = nonce or secrets.token_hex(16)
    sig = _mac(secret, _canonical(caller, method, path, query, ts, nonce, body))
    return f"{caller};{ts};{nonce};{sig}"


class NonceCache:
    """The nonces seen within the clock window, so a header is good once."""

    def __init__(self, window: int = CLOCK_SKEW_SECONDS, limit: int = 50_000):
        self._window = window
        self._limit = limit
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def first_time(self, nonce: str, now: float) -> bool:
        with self._lock:
            if len(self._seen) >= self._limit or len(self._seen) % 1024 == 0:
                cutoff = now - 2 * self._window
                self._seen = {n: t for n, t in self._seen.items() if t > cutoff}
            if nonce in self._seen:
                return False
            if len(self._seen) >= self._limit:
                # Full of live nonces: something is flooding us. Refusing
                # is safe — a genuine caller signs a fresh call.
                return False
            self._seen[nonce] = now
            return True


def verify(secret: str, header: str | None, method: str, path: str,
           query: str = "", body: bytes = b"", *,
           nonces: NonceCache | None = None,
           now: float | None = None) -> str | None:
    """The caller's name if ``header`` signs this call, else ``None``.

    Never says why: the callee answers 404 either way.
    """
    if not secret or not header:
        return None
    parts = header.strip().split(";")
    if len(parts) != 4:
        return None
    caller, ts_raw, nonce, sig = parts
    if not (is_valid_name(caller) and _NONCE_RE.match(nonce)
            and _SIG_RE.match(sig) and ts_raw.isdigit()):
        return None
    ts = int(ts_raw)
    now = time.time() if now is None else now
    if abs(now - ts) > CLOCK_SKEW_SECONDS:
        return None
    expected = _mac(secret, _canonical(caller, method, path, query, ts,
                                       nonce, body))
    if not hmac.compare_digest(expected, sig):
        return None
    if nonces is not None and not nonces.first_time(nonce, now):
        return None
    return caller
