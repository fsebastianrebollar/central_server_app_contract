# Claude context — central_server_app_contract

Onboarding brief for a Claude Code session working on this repo. Read it
before touching code.

---

## What this project is (v0.2.0 — reduced scope)

`central_server_app_contract` is **the CONTER supervisor contract**:
the protocol between `conter_central_server` (portal + process
supervisor running on plant servers) and every app it manages. It is
deliberately small — 17 source files — and everything in it is
CONTER-specific by design.

It used to be a full Flask chassis (auth UI, design system, settings,
wiki, i18n). That generic chassis was vendored into and superseded by
[`control_foundation`](https://github.com/fsebastianrebollar/control_foundation)
(the foundation for controlcore-based apps), and in v0.2.0 this repo
was cut down to the non-overlapping remainder. **Do not add generic
chassis code back here** — if something is useful outside CONTER, it
belongs in `control_foundation`.

**GitHub**: https://github.com/fsebastianrebollar/central_server_app_contract
**Python package name**: `central-server-app-contract`
**Import root**: `central_server_app_contract`
**Version**: `0.10.0` · contract version: **1.9** (0.10.0 added `internal`, the API between the services of one Central: new env vars from the Central, so the contract number moved; 0.9.0 added `link` and relative SSO redirects behind the proxy without moving it)

The name was `central-server-app-foundation` up to v0.2.0; v0.3.0 renamed
it (repo, distribution and import root) to match what the package
actually became in v0.2.0 — a contract, not a foundation. The rename is
the *only* change in v0.3.0: no code, no contract version bump.

The last full-chassis release is tagged **`v0.1.0`**, which predates the
rename and therefore still builds `central-server-app-foundation` with
the old import root. Apps not yet migrated to `control_foundation` pin
that tag in their pyproject and keep the old imports.

### Layering

```
controlcore            actor runtime (FWObject/ObjectManager)
  └─ control_foundation    generic chassis: runtime+UI+auth+settings+status
       └─ central_server_app_contract   ← THIS: the CONTER protocol
            └─ apps    conter_central_server, conter-stats, ini-configurator
```

### Current consumers

| App | Status |
|---|---|
| conter_central_server | unpinned (tracks the default branch), imports `central_server_app_contract` |
| ini-configurator | unpinned, same; also vendors this repo as a submodule at `libs/central_server_app_contract` |
| conter-stats | pinned `v0.1.0` (full chassis) until migrated to control_foundation — keeps the old `central_server_app_foundation` imports |

## Modules

- `contract/health.py` — factory for the four contract endpoints:
  `GET /health` (`{status, version, uptime_seconds, db}`), `GET
  /version` (`{app, version, built, contract, display_name,
  description}`, plus `descriptions` when `app_descriptions=` is
  passed), `GET /icon`, `POST /shutdown` (Bearer
  `CONTER_SHUTDOWN_TOKEN`, `os._exit(0)` after 200 ms). No token set →
  `/shutdown` is 404 and the supervisor falls back to SIGTERM.
- `contract/cli.py` — `build_parser` (the 12 contract flags),
  `handle_preboot_flags` (`--version`/`--info` print and exit without
  booting Flask; `descriptions=` adds the same optional map as
  `/version`), `apply_contract_env` (propagates flags to `CONTER_*`
  env vars), `normalize_prefix`.
- `contract/metadata.py` — `normalize_descriptions`: the optional
  `{language tag: text}` map added in contract 1.6, published by both
  `--info` and `/version`. Additive — an app that passes nothing gets
  the pre-1.6 payloads byte for byte. Tags are lowercased with `_`
  folded to `-`; malformed entries are dropped rather than raising,
  because this metadata must never break service registration.
  Exported from `contract` so the Central normalizes identically.
- `sso/` — the SSO cookie: issuer (`install_sso_central`) and gate
  (`install_sso_gate`). Since contract 1.8 a guest of the Central travels
  too (`"g": true` in the token, never admin) and the gate keeps guests out
  unless the app passes `allow_guest=True`; the app declares the same as
  `guest_access` in `--info` and `/version`, which is what the Central reads
  to offer it to guests. There is deliberately no generic read-only rule
  for guests: each app decides what a guest sees, and its tests prove it.
- `location.py` — the plant's location name (contract 1.7):
  `CONTER_LOCATION` env var (not a flag: a pre-1.7 app would die on an
  unknown flag), `normalize_location` / `is_valid_location`, and
  `install_location(app)`, which serves `location_head.html` and
  `login.html` from a `DictLoader` (no package data → no `.spec`
  change). The CSS hooks the chassis' `.app-header-brand` and
  `.login-header` with pseudo-elements: control_foundation has no slot
  for a site label. It is UI in the contract on purpose — it renders a
  contract value, identically in every CONTER app — and if the chassis
  grows that slot, this is where it switches.
- `contract/data_paths.py` — `get_data_dir()` / `override_path()`
  honoring `CONTER_DATA_DIR`.
- `version.py` — `resolve_version` (PyInstaller `version.txt` →
  pyproject → `"dev"`), `resolve_build_date`, `get_uptime_seconds`.
- `auth/remote_store.py` — `RemoteUserStore`: duck type of a local
  user store, backed by the Central's `/api/auth/v1` (urllib, Bearer
  service key, TLS unverified by default — self-signed cert on plant
  LAN). Writes that would fork the user base raise `ValueError`.
- `auth/factory.py` — `remote_user_store_from_env()`: returns a
  `RemoteUserStore` when `CONTER_AUTH_URL` is set, else `None` (caller
  keeps its local store; in `control_foundation`,
  `create_control_app(user_store=None)` builds the local SQLite one).
- `auth/roles.py` — `VALID_ROLES = ("operator", "supervisor",
  "admin")`, `can_publish`. Contract vocabulary: these strings travel
  in API responses and the SSO cookie.
- `sso/token.py` — `conter_sso` cookie: `issue_token` /
  `validate_token` (itsdangerous, salt `conter-sso-v1`).
- `sso/integration.py` — `install_sso_central` (issuer, on the
  Central) and `install_sso_gate` (subapps: cookie is the source of
  truth, `/login` redirects to the Central, sliding expiry, logout via
  `<central>/sso/logout`). Relies on cookies ignoring the port: all
  apps share the host. **Behind the Central's proxy** (`request.script_root`
  set) every redirect to the Central is **relative** — `../../sso/logout`
  from `/services/<app>/logout` — and the "come back here" URL is the
  prefixed path. An absolute URL built from the subapp's own view of the
  request named `127.0.0.1:<its port>`, which the proxy then rewrote
  under the prefix: logging out from a subapp landed on a 404 and signed
  nobody out. A relative one means the same thing to the proxy, the
  browser and a test client.
- `link/` — station link: a station on the plant's network (a bench,
  not a subapp) takes **all** its users from the Central and keeps
  working on its last copy when the Central is unreachable.
  `protocol.py` is the wire format both sides share (pairing code,
  HMAC-signed requests and responses, ETag); `client.py` pairs, syncs
  (`sync()` never raises: it reports), unlinks and runs the periodic
  `LinkSync`; `blueprint.py` gives the station's own screen a JSON API
  and `install_central_link` mounts it with the thread. The Central's
  side is in the Central (`/api/link/v1`). The store it writes to is
  the chassis' `UserStore` (`replace_users`, `set_managed`): see README,
  *Station link*.
- `internal/` — the internal API (contract 1.9): the services of one
  Central call each other under `/internal/v1`, over loopback, with no
  tokens. `protocol.py` is the signed header (`X-Conter-Internal`: HMAC
  over caller, method, path, query, time, nonce and body hash; 300 s skew,
  nonces remembered) and the three env vars the Central passes
  (`CONTER_INTERNAL_SECRET`, `CONTER_INTERNAL_URL`, `CONTER_SERVICE_NAME`);
  `server.py` has `InternalBlueprint` and `install_internal_api`, which
  goes in `pre_login_guard` and **answers the call itself** — the login
  guard and the SSO gate never see it, anything unsigned or not from
  loopback is a 404, and no secret means nothing is registered;
  `client.py` finds the service in the Central's directory
  (`/internal/v1/central/services`, cached 30 s, re-read when a port
  refuses or a cached "stopped" may be stale) and returns a `Response`,
  raising `ServiceUnavailable` only when nobody can answer. One secret per
  plant on purpose: every service of a Central trusts every other one. The
  Central's side (the secret, the directory, the proxy that never forwards
  `/internal`) is in the Central. See README, *Internal API*.
- `license/client.py` — `LicenseClient`: fetches the signed `.lic`
  from the Central's `GET /api/license/v1/current` (Bearer service
  key); `LicenseUnavailable` when the Central doesn't answer.
- `license/gate.py` — `CentralLicenseGate` (the `LicensingGate`
  consumed by `control_foundation`): fetch, cache, validate locally
  with `license_core`, decide. One `.lic` per machine, profile
  `NODE_PROFILE = "conter-node"`. A "no licence" answer is not
  retried; an unreachable Central is (`DEFAULT_RETRIES`, one minute
  apart), then `on_giving_up` fires once.

## Wiring into a control_foundation app

`create_control_app` grew three hooks for this package
(`feat/conter-integration-hooks`): `user_store=` (inject the
`RemoteUserStore`), `enable_health=False` (free `/health` for the
contract blueprint), `pre_login_guard=` (install `install_sso_gate`
**before** the login guard — from `on_ready` it would run too late).
See README for the canonical snippet.

## Conventions

- Keyword-only constructor/factory params; docstrings explain the *why*.
- stdlib transport (urllib) in `remote_store` — no requests dependency.
- Tests: `pytest` (`pip install -e ".[test]"`); a fake threaded HTTP
  server stands in for the Central in `tests/test_remote_store.py`.
- Every module keeps its own test file under `tests/`.
