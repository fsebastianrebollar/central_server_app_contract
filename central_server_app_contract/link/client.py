"""The station's side of the link: pair once, then keep a copy of the
Central's users that still works when the Central does not answer.

``store`` is a ``control_foundation`` ``UserStore`` (3.3+) or anything with
the same three members: ``replace_users(users, source=)``,
``set_managed(source_or_None)`` and ``managed_by``.

What a station gets, and what it gives up:

- On the first sync every user of the station is replaced by the
  Central's — the ones created here go, and ``conter`` becomes the
  Central's ``conter``, with its password. Atomic: a copy that does not
  validate is not applied at all.
- While linked, users are not created, removed or changed here (the store
  refuses): they are changed in the Central and arrive with the next sync.
- Without the Central the station keeps working on the last copy.
  ``LinkSync`` retries soon after a failure, so the copy catches up as
  soon as the network is back.
- ``unlink`` gives the users back to the station: the last copy stays and
  becomes local. That is also the way out when the Central is gone for
  good.

The state —URL, ``client_id`` and key— is a JSON file next to the
station's data. Whoever can read it can read the user list from the
Central, so it lives with the user database, which is worth as much.
"""

from __future__ import annotations

import json
import logging
import os
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from central_server_app_contract.link import protocol as P

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL = 1800
DEFAULT_RETRY = 60


class LinkError(Exception):
    """Pairing or sync did not work; the message says why, for a person."""


@dataclass
class LinkState:
    central_url: str
    client_id: str
    key: str
    name: str = ""
    paired_at: float = 0.0
    central: str = ""
    version: str = ""
    users: int = 0
    last_ok: float = 0.0
    last_attempt: float = 0.0
    last_error: str = ""
    time_offset: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def source(self) -> str:
        """How the station names who manages its users."""
        if self.central:
            return f"Central {self.central}"
        return f"Central {urlsplit(self.central_url).hostname or self.central_url}"

    def public(self) -> dict[str, Any]:
        """Everything but the key."""
        d = asdict(self)
        d.pop("key", None)
        d.pop("extra", None)
        d["source"] = self.source
        return d


def load_state(path: str | os.PathLike) -> LinkState | None:
    p = Path(path)
    if not p.is_file():
        return None
    data = json.loads(p.read_text("utf-8"))
    known = {f for f in LinkState.__dataclass_fields__}
    return LinkState(**{k: v for k, v in data.items() if k in known})


def save_state(path: str | os.PathLike, state: LinkState) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(asdict(state), indent=2), "utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:  # pragma: no cover - Windows ignores most of it
        pass
    os.replace(tmp, p)


# ---- transport --------------------------------------------------------------

@dataclass
class _Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict:
        try:
            data = json.loads(self.body or b"{}")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}


def _context(verify_tls: bool) -> ssl.SSLContext:
    if verify_tls:
        return ssl.create_default_context()
    # Every Central ships the same self-signed pair: verifying it proves
    # nothing. Integrity comes from the signature (protocol.py).
    return ssl._create_unverified_context()  # noqa: S323


def _call(url: str, *, method: str = "GET", headers: dict | None = None,
          body: bytes | None = None, timeout: float = 10.0,
          verify_tls: bool = False) -> _Reply:
    req = urllib.request.Request(url, data=body, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout,
                                    context=_context(verify_tls)) as r:
            return _Reply(r.status, {k.lower(): v for k, v in r.headers.items()},
                          r.read())
    except urllib.error.HTTPError as e:
        return _Reply(e.code, {k.lower(): v for k, v in e.headers.items()},
                      e.read() or b"")
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise LinkError(f"no answer from {url}: {reason}") from None


def _base(url: str) -> str:
    url = str(url or "").strip().rstrip("/")
    if not url:
        raise LinkError("the Central's address is empty")
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LinkError(f"not an address: {url}")
    return url


# ---- pairing ----------------------------------------------------------------

def pair(central_url: str, code: str, name: str, *,
         state_path: str | os.PathLike, store=None, timeout: float = 10.0,
         verify_tls: bool = False) -> "SyncResult | None":
    """Pair with the Central using the code an admin got there.

    Saves the state and, given a ``store``, syncs straight away: the
    station's users are the Central's from this call on. Returns that
    sync's result (``None`` without a store). Raises ``LinkError`` when the
    pairing itself fails; then nothing was saved.
    """
    base = _base(central_url)
    payload = json.dumps({"code": P.normalize_code(code),
                          "name": str(name or "").strip()}).encode()
    reply = _call(base + P.PAIR_PATH, method="POST", body=payload,
                  headers={"Content-Type": "application/json"},
                  timeout=timeout, verify_tls=verify_tls)
    data = reply.json()
    if reply.status != 200 or not data.get("ok"):
        raise LinkError(data.get("error") or f"the Central said {reply.status}")
    try:
        state = LinkState(central_url=base, client_id=str(data["client_id"]),
                          key=str(data["key"]), name=str(name or "").strip(),
                          paired_at=time.time(),
                          central=str(data.get("central") or ""))
        bytes.fromhex(state.key)
    except (KeyError, ValueError):
        raise LinkError("the Central's answer is not a pairing") from None
    save_state(state_path, state)
    logger.info("linked to %s as %s", base, state.client_id)
    if store is None:
        return None
    return sync(state_path, store, timeout=timeout, verify_tls=verify_tls)


# ---- sync -------------------------------------------------------------------

@dataclass
class SyncResult:
    ok: bool
    changed: bool = False
    users: int | None = None
    error: str = ""


def _signed_once(state: LinkState, method: str, path: str, inm: str,
                 body: bytes, content_type: str, timeout: float,
                 verify_tls: bool) -> tuple[_Reply, str]:
    ts = int(time.time()) + int(state.time_offset or 0)
    nonce = P.new_nonce()
    headers = {
        P.H_CLIENT: state.client_id, P.H_TIME: str(ts), P.H_NONCE: nonce,
        P.H_SIGNATURE: P.sign_request(state.key, method, path, ts, nonce, inm,
                                      body),
    }
    if inm:
        headers["If-None-Match"] = inm
    if body:
        headers["Content-Type"] = content_type
    return _call(state.central_url + path, method=method, headers=headers,
                 body=body if method != "GET" else None,
                 timeout=timeout, verify_tls=verify_tls), nonce


def _signed(state: LinkState, method: str, path: str, *, inm: str = "",
            body: bytes = b"", content_type: str = "application/json",
            timeout: float = 10.0,
            verify_tls: bool = False) -> tuple[_Reply, str]:
    """A signed call; a clock that is off is corrected once with the
    Central's time (kept in ``state.time_offset``: the caller saves it)."""
    reply, nonce = _signed_once(state, method, path, inm, body, content_type,
                                timeout, verify_tls)
    if reply.status == 401 and reply.json().get("error") == "clock":
        server_time = int(reply.json().get("server_time") or 0)
        if server_time:
            state.time_offset = server_time - int(time.time())
            logger.warning("this station's clock is %+d s off the Central's",
                           -state.time_offset)
            reply, nonce = _signed_once(state, method, path, inm, body,
                                        content_type, timeout, verify_tls)
    return reply, nonce


def _is_from_central(state: LinkState, reply: _Reply, nonce: str) -> bool:
    want = P.sign_response(state.key, nonce, reply.status,
                           reply.headers.get("etag", ""), reply.body)
    return P.same(reply.headers.get(P.H_SIGNATURE.lower(), ""), want)


def sync(state_path: str | os.PathLike, store, *, timeout: float = 10.0,
         verify_tls: bool = False) -> SyncResult:
    """Bring the station's users in line with the Central's. Never raises:
    a failure leaves the users as they were and is recorded in the state."""
    state = load_state(state_path)
    if state is None:
        return SyncResult(False, error="not linked")
    state.last_attempt = time.time()
    try:
        result = _sync(state, store, timeout, verify_tls)
    except LinkError as e:
        result = SyncResult(False, error=str(e))
    if result.ok:
        state.last_ok = state.last_attempt
        state.last_error = ""
    else:
        state.last_error = result.error
        logger.warning("link sync with %s failed: %s", state.central_url,
                       result.error)
    save_state(state_path, state)
    return result


def _sync(state: LinkState, store, timeout: float,
          verify_tls: bool) -> SyncResult:
    # A version only counts while the store still holds that copy: a
    # station whose database was replaced, or unlinked by hand, gets it all.
    inm = P.etag(state.version) if state.version and store.managed_by else ""
    reply, nonce = _signed(state, "GET", P.USERS_PATH, inm=inm,
                           timeout=timeout, verify_tls=verify_tls)

    if reply.status not in (200, 304):
        msg = reply.json().get("error") or f"HTTP {reply.status}"
        if reply.status in (401, 403):
            msg = f"the Central refuses this station ({msg}): unlinked there?"
        return SyncResult(False, error=msg)

    tag = reply.headers.get("etag", "")
    if not _is_from_central(state, reply, nonce):
        return SyncResult(False, error="the answer is not signed by the "
                                       "Central this station paired with")
    if reply.status == 304:
        return SyncResult(True, changed=False, users=state.users)

    data = reply.json()
    users = data.get("users")
    if not isinstance(users, list):
        return SyncResult(False, error="the answer has no user list")
    try:
        users = P.canonical_users(users)
    except (KeyError, TypeError):
        return SyncResult(False, error="the user list is malformed")
    version = P.users_version(users)
    if data.get("version") != version or tag != P.etag(version):
        return SyncResult(False, error="the user list does not match its version")
    state.central = str(data.get("central") or state.central)
    try:
        count = store.replace_users(users, source=state.source)
    except ValueError as e:
        return SyncResult(False, error=f"the Central's users do not fit here: {e}")
    state.version = version
    state.users = count
    logger.info("users synced from %s: %d", state.central_url, count)
    return SyncResult(True, changed=True, users=count)


def unlink(state_path: str | os.PathLike, store=None, *,
           timeout: float = 5.0, verify_tls: bool = False) -> bool:
    """Stop depending on the Central. The last copy stays and becomes local.

    Tells the Central, if it answers, so its list of stations stays true;
    unlinking works the same without it. Returns whether the Central heard.
    """
    state = load_state(state_path)
    told = False
    if state is not None:
        ts = int(time.time()) + int(state.time_offset or 0)
        nonce = P.new_nonce()
        path = P.API_PREFIX + "/unlink"
        try:
            reply = _call(state.central_url + path, method="POST", body=b"",
                          headers={P.H_CLIENT: state.client_id,
                                   P.H_TIME: str(ts), P.H_NONCE: nonce,
                                   P.H_SIGNATURE: P.sign_request(
                                       state.key, "POST", path, ts, nonce)},
                          timeout=timeout, verify_tls=verify_tls)
            told = reply.status == 200
        except LinkError:
            pass
        Path(state_path).unlink(missing_ok=True)
    if store is not None:
        store.set_managed(None)
    return told


# ---- the Central's services -------------------------------------------------

class ServiceMissing(LinkError):
    """The Central answered that the service is not there, or offers
    nothing to stations (an older Central included). Asking again soon is
    pointless."""


class StationChannel:
    """Calls to the Central's services in the name of this station.

    ::

        channel = StationChannel(state_path)
        if channel.linked:
            r = channel.request("ini-configurator", "POST", "poll",
                                json={"type": "vision"})
            if r.status == 200:
                r.json()

    Reads the link's state file and never writes it: ``LinkSync`` is its
    only writer, and a clock correction learnt here lives in memory. An
    answer that the Central did not sign is an error whatever it says.
    An HTTP error of the service (400, 404, 409…) is not an exception: it
    comes back with its status.
    """

    def __init__(self, state_path: str | os.PathLike, *,
                 timeout: float = 10.0, verify_tls: bool = False) -> None:
        self.state_path = Path(state_path)
        self.timeout = timeout
        self.verify_tls = verify_tls
        self._offsets: dict[str, int] = {}

    def _state(self) -> LinkState | None:
        try:
            return load_state(self.state_path)
        except (OSError, ValueError, TypeError):
            return None

    @property
    def linked(self) -> bool:
        return self._state() is not None

    def request(self, service: str, method: str, path: str, *, json=None,
                data: bytes | None = None,
                timeout: float | None = None) -> _Reply:
        if json is not None and data is not None:
            raise ValueError("json= or data=, not both")
        state = self._state()
        if state is None:
            raise LinkError("not linked")
        if state.client_id in self._offsets:
            state.time_offset = self._offsets[state.client_id]
        body = data or b""
        kind = "application/octet-stream"
        if json is not None:
            body, kind = _dumps(json), "application/json"
        method = method.upper()
        if method == "GET" and body:
            raise ValueError("a GET has no body")
        full = P.service_path(service, path)
        reply, nonce = _signed(state, method, full, body=body,
                               content_type=kind,
                               timeout=timeout or self.timeout,
                               verify_tls=self.verify_tls)
        self._offsets = {state.client_id: int(state.time_offset or 0)}
        if not _is_from_central(state, reply, nonce):
            if reply.status in (401, 403):
                msg = reply.json().get("error") or f"HTTP {reply.status}"
                raise LinkError(f"the Central refuses this station ({msg}): "
                                "unlinked there?")
            if reply.status == 404:
                # A Central older than this route: nobody signs its 404.
                raise ServiceMissing("the Central does not offer its services "
                                     "to stations")
            raise LinkError(f"the answer (HTTP {reply.status}) is not signed "
                            "by the Central this station paired with")
        if reply.status == 503 and reply.json().get("missing"):
            raise ServiceMissing(reply.json().get("error")
                                 or f"{service} is not there")
        return reply


def _dumps(value) -> bytes:
    return json.dumps(value).encode("utf-8")


# ---- periodic ---------------------------------------------------------------

class LinkSync:
    """A daemon thread that syncs every ``interval`` seconds.

    After a failure it retries sooner — ``retry``, doubling up to
    ``interval`` — so a station that lost the network catches up within a
    minute or two of getting it back, not half an hour later. ``now()``
    asks for a sync without waiting (after pairing, from a button).
    """

    def __init__(self, state_path, store, *, interval: float = DEFAULT_INTERVAL,
                 retry: float = DEFAULT_RETRY, verify_tls: bool = False,
                 on_result: Callable[[SyncResult], None] | None = None) -> None:
        self.state_path = state_path
        self.store = store
        self.interval = max(float(interval), 5.0)
        self.retry = max(min(float(retry), self.interval), 1.0)
        self.verify_tls = verify_tls
        self.on_result = on_result
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> "LinkSync":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name="central-link-sync")
            self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def now(self) -> None:
        self._wake.set()

    def sync_once(self) -> SyncResult:
        with self._lock:
            return sync(self.state_path, self.store,
                        verify_tls=self.verify_tls)

    def _run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            if load_state(self.state_path) is None:
                wait = self.interval
            else:
                try:
                    result = self.sync_once()
                except Exception as e:  # noqa: BLE001 - never kill the thread
                    logger.exception("link sync crashed")
                    result = SyncResult(False, error=str(e))
                if self.on_result is not None:
                    try:
                        self.on_result(result)
                    except Exception:  # noqa: BLE001
                        logger.exception("link on_result failed")
                failures = 0 if result.ok else failures + 1
                wait = (self.interval if result.ok
                        else min(self.retry * 2 ** (failures - 1), self.interval))
            self._wake.wait(wait)
            self._wake.clear()


def start_link_sync(state_path, store, **kw) -> LinkSync:
    return LinkSync(state_path, store, **kw).start()


__all__ = [
    "DEFAULT_INTERVAL", "DEFAULT_RETRY", "LinkError", "LinkState",
    "LinkSync", "ServiceMissing", "StationChannel", "SyncResult", "load_state", "pair", "save_state",
    "start_link_sync", "sync", "unlink",
]
