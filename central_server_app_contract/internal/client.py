"""The caller's side: find a service of this Central and call its internal API.

::

    from central_server_app_contract import internal

    r = internal.get("conter-stats", "/stats/last-tests", params={"n": 10})
    if r.ok:
        tests = r.json()["tests"]

    internal.services()          # who is there, in which state
    internal.catalog("conter-stats")   # its internal routes

Paths are relative to ``/internal/v1``. Everything the call needs comes
from what the Central passed at launch (``CONTER_INTERNAL_URL``,
``CONTER_INTERNAL_SECRET``, ``CONTER_SERVICE_NAME``); nothing to configure.

How it finds the other service: it asks the Central for its directory
(``/internal/v1/central/services``, signed like any other call) and keeps
it ``DIRECTORY_TTL`` seconds. The call goes straight to the service's
loopback port — no proxy, no browser rules. Ports move (a restart, an
admin changing them), so when a connection is refused the directory is
read again and the call tried once more, and a service the cached
directory calls stopped is looked up again before giving up; a GET is retried on any network
failure, a POST only when it certainly never arrived.

Errors, so a caller can tell them apart without parsing text:

- ``ServiceUnavailable`` — the service is unknown, stopped, or did not
  answer. Raised fast: the default timeout is short, because a service
  waiting on another must not hang a page.
- ``InternalError`` — the base class; also this service was not launched
  by a Central that gives it an internal API.

An HTTP error from the other service (404, 400, 500…) is not an exception:
it comes back as the ``Response`` with its status, like any HTTP client.
"""

from __future__ import annotations

import json as _json
import os
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode

from central_server_app_contract.internal import protocol as P

DIRECTORY_PATH = "/central/services"
DIRECTORY_TTL = 30.0
# A service the directory said was down is looked up again before giving up,
# but not more often than this: a caller in a loop must not flood the Central.
DOWN_RECHECK = 2.0
DEFAULT_TIMEOUT = 5.0

# What the Central's directory may say about a service that cannot answer.
_DOWN = frozenset({"stopped", "crashed", "maintenance"})
_IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS"})


class InternalError(Exception):
    """Something about the internal API that is not the other side's answer."""


class ServiceUnavailable(InternalError):
    """The service is not there to answer: unknown, stopped or silent."""


@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self):
        return _json.loads(self.body or b"null")

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def _unverified() -> ssl.SSLContext:
    # Loopback, and every app ships the same self-signed pair: verifying it
    # proves nothing. Integrity is the signature (protocol.py).
    return ssl._create_unverified_context()  # noqa: S323


class _Retryable(Exception):
    pass


class InternalClient:
    """Calls the internal API of the services of one Central."""

    def __init__(self, *, central_url: str, secret: str, caller: str,
                 timeout: float = DEFAULT_TIMEOUT,
                 directory_ttl: float = DIRECTORY_TTL,
                 directory: Callable[[], Iterable[dict]] | None = None):
        """``directory`` gives the services without asking the Central:
        for the Central itself, which has them at hand."""
        if not central_url:
            raise InternalError("no Central address for the internal API")
        if not secret:
            raise InternalError("no internal secret")
        if not P.is_valid_name(caller):
            raise InternalError(f"not a service name: {caller!r}")
        self.central_url = central_url.rstrip("/")
        self.caller = caller
        self.timeout = timeout
        self._secret = secret
        self._ttl = directory_ttl
        self._own_directory = directory
        self._lock = threading.Lock()
        self._directory: dict[str, dict] | None = None
        self._read_at = 0.0

    @classmethod
    def from_env(cls, **kwargs) -> "InternalClient":
        """The client the Central's launch environment describes."""
        url = os.environ.get(P.CENTRAL_URL_ENV, "")
        secret = os.environ.get(P.SECRET_ENV, "")
        name = os.environ.get(P.SERVICE_NAME_ENV, "")
        if not (url and secret and name):
            raise InternalError(
                "no internal API here: this service was not launched by a "
                "Central that offers one")
        return cls(central_url=url, secret=secret, caller=name, **kwargs)

    # ---- directory ---------------------------------------------------------

    def services(self, *, refresh: bool = False) -> list[dict]:
        """The Central's services: name, display name, state, version, url."""
        return sorted(self._read_directory(refresh).values(),
                      key=lambda s: s["name"])

    def _read_directory(self, refresh: bool = False) -> dict[str, dict]:
        if self._own_directory is not None:
            return {e["name"]: e for e in self._own_directory()}
        with self._lock:
            fresh = (self._directory is not None
                     and time.monotonic() - self._read_at < self._ttl)
            if fresh and not refresh:
                return self._directory
        try:
            r = self._send(self.central_url, "GET", DIRECTORY_PATH, retry=True)
        except _Retryable:
            raise ServiceUnavailable(
                f"the Central did not answer at {self.central_url}") from None
        if r.status != 200:
            raise ServiceUnavailable(
                f"the Central's directory answered {r.status}")
        try:
            entries = r.json()["services"]
            directory = {e["name"]: e for e in entries}
        except (ValueError, KeyError, TypeError):
            raise InternalError("the Central's directory is not readable") from None
        with self._lock:
            self._directory = directory
            self._read_at = time.monotonic()
        return directory

    def _age(self) -> float:
        with self._lock:
            return time.monotonic() - self._read_at

    def _base_of(self, service: str, refresh: bool = False) -> str:
        if service == P.CENTRAL:
            return self.central_url
        directory = self._read_directory(refresh)
        entry = directory.get(service)
        down = entry is None or entry.get("status") in _DOWN or not entry.get("url")
        if down and not refresh and self._age() > DOWN_RECHECK:
            # Maybe it was just added or has just come back: one fresh look
            # before giving up — the cached copy can be 30 s old.
            directory = self._read_directory(True)
            entry = directory.get(service)
        if entry is None:
            raise ServiceUnavailable(f"{service}: no such service in this Central")
        if entry.get("status") in _DOWN or not entry.get("url"):
            raise ServiceUnavailable(
                f"{service}: {entry.get('status') or 'not reachable'}")
        return entry["url"].rstrip("/")

    # ---- calls -------------------------------------------------------------

    def catalog(self, service: str) -> dict:
        """The internal routes ``service`` serves."""
        r = self.request(service, "GET", "/")
        if r.status != 200:
            raise ServiceUnavailable(
                f"{service}: no internal API (answered {r.status})")
        return r.json()

    def request(self, service: str, method: str, path: str, *,
                params: dict | None = None, json=None,
                data: bytes | None = None, headers: dict | None = None,
                timeout: float | None = None) -> Response:
        method = method.upper()
        if json is not None and data is not None:
            raise ValueError("json= or data=, not both")
        hdrs = dict(headers or {})
        body = data or b""
        if json is not None:
            body = _json.dumps(json).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        query = urlencode(params or {}, doseq=True)
        base = self._base_of(service)
        try:
            return self._send(base, method, path, query=query, body=body,
                              headers=hdrs, timeout=timeout,
                              retry=method in _IDEMPOTENT)
        except _Retryable:
            pass
        # Refused: the port may have moved. Ask again and try once more.
        base = self._base_of(service, refresh=True)
        try:
            return self._send(base, method, path, query=query, body=body,
                              headers=hdrs, timeout=timeout, retry=True)
        except _Retryable:
            raise ServiceUnavailable(f"{service}: no answer at {base}") from None

    def get(self, service: str, path: str, **kw) -> Response:
        return self.request(service, "GET", path, **kw)

    def post(self, service: str, path: str, **kw) -> Response:
        return self.request(service, "POST", path, **kw)

    def put(self, service: str, path: str, **kw) -> Response:
        return self.request(service, "PUT", path, **kw)

    def patch(self, service: str, path: str, **kw) -> Response:
        return self.request(service, "PATCH", path, **kw)

    def delete(self, service: str, path: str, **kw) -> Response:
        return self.request(service, "DELETE", path, **kw)

    def _send(self, base: str, method: str, path: str, *, query: str = "",
              body: bytes = b"", headers: dict | None = None,
              timeout: float | None = None, retry: bool) -> Response:
        """One signed call. A network failure raises ``_Retryable`` when
        the call may be tried again — any failure with ``retry``, a refused
        connection always (it never arrived) — and ``ServiceUnavailable``
        otherwise."""
        if not path.startswith("/"):
            path = "/" + path
        full = P.PREFIX + path
        hdrs = dict(headers or {})
        hdrs[P.HEADER] = P.sign(self._secret, self.caller, method, full,
                                query, body)
        url = base + quote(full, safe="/:@!$&'()*+,;=-._~")
        if query:
            url += "?" + query
        req = urllib.request.Request(url, data=body if body else None,
                                     method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout,
                                        context=_unverified()) as r:
                return Response(r.status,
                                {k.lower(): v for k, v in r.headers.items()},
                                r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, {k.lower(): v for k, v in e.headers.items()},
                            e.read() or b"")
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", e)
            refused = isinstance(reason, ConnectionRefusedError)
            if retry or refused:
                raise _Retryable() from None
            raise ServiceUnavailable(f"no answer from {base}: {reason}") from None


# ---- the module-level shortcuts --------------------------------------------

_default: InternalClient | None = None
_default_lock = threading.Lock()


def default_client() -> InternalClient:
    """The process' client, built from the launch environment once."""
    global _default
    with _default_lock:
        if _default is None:
            _default = InternalClient.from_env()
        return _default


def reset_default_client() -> None:
    """Forget the process' client (tests; a changed environment)."""
    global _default
    with _default_lock:
        _default = None


def services(**kw) -> list[dict]:
    return default_client().services(**kw)


def catalog(service: str) -> dict:
    return default_client().catalog(service)


def request(service: str, method: str, path: str, **kw) -> Response:
    return default_client().request(service, method, path, **kw)


def get(service: str, path: str, **kw) -> Response:
    return default_client().get(service, path, **kw)


def post(service: str, path: str, **kw) -> Response:
    return default_client().post(service, path, **kw)


def put(service: str, path: str, **kw) -> Response:
    return default_client().put(service, path, **kw)


def patch(service: str, path: str, **kw) -> Response:
    return default_client().patch(service, path, **kw)


def delete(service: str, path: str, **kw) -> Response:
    return default_client().delete(service, path, **kw)
