"""The wire protocol of the station link — both sides use this module.

A *station* (a test bench, a ControlTest app: anything on the plant's
network that is not one of the Central's managed subapps) takes its users
from the Central. Two calls:

``POST /api/link/v1/pair`` — ``{"code": "ABCD-EFGH", "name": "Bench 3"}``
    The code is single-use, shown by the Central to an admin and valid for
    ``PAIRING_CODE_TTL`` seconds. The answer carries the station's
    ``client_id`` and its own ``key`` (hex): the only moment the key
    travels. From then on every call is signed with it.

``GET /api/link/v1/users`` — signed request, signed answer
    ``200 {"version", "central", "users": [{username, password_hash,
    role}]}`` or ``304`` when ``If-None-Match`` already names the version.

``ANY /api/link/v1/services/<service>/<path>`` — signed both ways
    The Central hands the call to one of its services (``ini-configurator``,
    say) and its answer back, saying which station it comes from. The
    station always starts the conversation: the Central never has to reach
    a bench, which may be behind a firewall, asleep or in window mode.
    Only the routes a service offers to stations are reachable: its
    internal ``/stations/…`` ones (``internal``, contract 1.9). No query
    string —it would not be signed— and plain characters in the path; what
    has to be said goes in the body, which the signature covers. A service
    that is not there, or has nothing for stations, is ``503 {"missing":
    true, "error"}``.

Why it is shaped like this:

- **The password never travels, and does not need to.** The Central and a
  station built on ``control_foundation`` keep the same werkzeug hash, so
  the copy is the hash as it is. A station checks passwords locally, with
  no network: it keeps working when the Central does not answer.
- **Integrity is the HMAC, not TLS.** Every Central and every app ships the
  same self-signed pair, so TLS here encrypts against passive listeners
  on the LAN but proves nothing about who answers. A forged user list —
  an extra admin on a bench — is the attack that matters, and it needs
  the station's key. Same posture as the login form of any app in the
  plant: an active man-in-the-middle with that public pair is out of
  scope for all of them.
- **Answers are bound to the request.** The request carries a nonce and
  the answer's signature covers it, so an old answer — with a user the
  Central has since removed — cannot be replayed. The Central refuses a
  nonce it has seen and a time out of ``CLOCK_SKEW_SECONDS``; a station
  whose clock is wrong learns the Central's time from the refusal
  (``server_time``) and retries once.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from typing import Any, Iterable

API_PREFIX = "/api/link/v1"
PAIR_PATH = f"{API_PREFIX}/pair"
USERS_PATH = f"{API_PREFIX}/users"
SERVICES_PREFIX = f"{API_PREFIX}/services"

_SERVICE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# The signature covers the path as text: with nothing to escape there is only
# one way to write it, whatever proxy or server reads it on the way.
_PATH_RE = re.compile(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*")

PAIRING_CODE_TTL = 600
CLOCK_SKEW_SECONDS = 300

H_CLIENT = "X-Conter-Link"
H_TIME = "X-Conter-Time"
H_NONCE = "X-Conter-Nonce"
H_SIGNATURE = "X-Conter-Signature"

# Without 0/O and 1/I/L: an admin reads it aloud to someone at a bench.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_pairing_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_code(code: str) -> str:
    """``abcd efgh`` / ``ABCD-EFGH`` / ``abcdefgh`` → ``ABCD-EFGH``."""
    raw = "".join(ch for ch in str(code or "").upper() if ch.isalnum())
    return f"{raw[:4]}-{raw[4:]}" if len(raw) == 8 else raw


def new_client_id() -> str:
    return secrets.token_hex(8)


def new_key() -> str:
    return secrets.token_hex(32)


def new_nonce() -> str:
    return secrets.token_hex(16)


def _mac(key: str, *parts: str | bytes) -> str:
    msg = b"\n".join(p if isinstance(p, bytes) else p.encode("utf-8")
                     for p in parts)
    return hmac.new(bytes.fromhex(key), msg, hashlib.sha256).hexdigest()


def service_path(service: str, path: str) -> str:
    """The path of a service's route for stations: ``("ini-configurator",
    "poll")`` → ``/api/link/v1/services/ini-configurator/poll``."""
    path = str(path or "").strip("/")
    if not _SERVICE_RE.fullmatch(str(service or "")):
        raise ValueError(f"not a service name: {service!r}")
    if not _PATH_RE.fullmatch(path) or ".." in path.split("/"):
        raise ValueError(f"not a path for a service: {path!r}")
    return f"{SERVICES_PREFIX}/{service}/{path}"


def sign_request(key: str, method: str, path: str, ts: int | str,
                 nonce: str, if_none_match: str = "",
                 body: bytes = b"") -> str:
    """The signature covers the body when there is one. Without it the
    result is the one of contract 1.8, so both ends can be of either."""
    parts = ["req", method.upper(), path, str(ts), nonce, if_none_match or ""]
    if body:
        parts.append(hashlib.sha256(body).hexdigest())
    return _mac(key, *parts)


def sign_response(key: str, nonce: str, status: int, etag: str,
                  body: bytes) -> str:
    return _mac(key, "resp", nonce, str(status), etag or "", body)


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(str(a or ""), str(b or ""))


def canonical_users(users: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    """The list as it travels: three keys, sorted by name."""
    out = [{"username": str(u["username"]),
            "password_hash": str(u["password_hash"]),
            "role": str(u["role"])} for u in users]
    return sorted(out, key=lambda u: u["username"])


def users_version(users: Iterable[dict[str, Any]]) -> str:
    """A version that changes when any name, hash or role does."""
    blob = json.dumps(canonical_users(users), sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:32]


def etag(version: str) -> str:
    return f'"{version}"'


__all__ = [
    "API_PREFIX", "CLOCK_SKEW_SECONDS", "CODE_ALPHABET", "H_CLIENT",
    "H_NONCE", "H_SIGNATURE", "H_TIME", "PAIRING_CODE_TTL", "PAIR_PATH",
    "SERVICES_PREFIX", "USERS_PATH", "canonical_users", "etag", "new_client_id", "new_key",
    "new_nonce", "new_pairing_code", "normalize_code", "same",
    "service_path", "sign_request", "sign_response", "users_version",
]
