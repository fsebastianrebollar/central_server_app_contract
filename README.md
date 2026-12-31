# central-server-app-contract

**The CONTER supervisor contract.** This package defines the protocol
between `conter_central_server` and every app it manages — and nothing
else. The generic web chassis it used to ship (auth UI, design system,
settings, wiki, i18n) now lives in
[`control_foundation`](https://github.com/fsebastianrebollar/control_foundation);
apps consume both packages, each for what it owns.

> **Renamed in v0.3.0.** The package was `central-server-app-foundation`
> (import root `central_server_app_foundation`) up to v0.2.0; the repo
> lived at `.../central_server_app_foundation`. Nothing but the name
> changed — update the dependency and rewrite the import root:
>
> ```toml
> "central-server-app-contract @ git+https://github.com/fsebastianrebollar/central_server_app_contract.git"
> ```

> **Still on ≤ v0.1.0?** The last full-chassis release is tagged
> `v0.1.0`. Apps that still import `auth_ui`, `design`, `settings`,
> `settings_ui`, `wiki` or `i18n` must pin that tag — and because that
> tag predates the rename, it still builds the *old* distribution name:
>
> ```toml
> "central-server-app-foundation @ git+https://github.com/fsebastianrebollar/central_server_app_contract.git@v0.1.0"
> ```

## What lives here

| Module | What it is |
|---|---|
| `contract.health` | Blueprint factory for the four contract endpoints: `GET /health`, `GET /version`, `GET /icon`, `POST /shutdown` (bearer token). |
| `contract.metadata` | `normalize_descriptions()`: the optional `{language tag: text}` map `--info` and `/version` both publish (contract v1.6). |
| `contract.cli` | argparse scaffold for the 12 contract flags (`--headless`, `--port`, `--data-dir`, `--prefix`, `--info`, `--auth-url`, …) + preboot handling + `CONTER_*` env propagation. |
| `location` | The plant's location name (contract v1.7): `CONTER_LOCATION` from the Central, and the shared header/login/tab-title rendering (`install_location`). |
| `contract.data_paths` | `CONTER_DATA_DIR` resolver. |
| `version` | Bundled `version.txt` (PyInstaller) + pyproject reader + uptime helper. |
| `auth` | `RemoteUserStore` against the Central's `/api/auth/v1` (contract v1.4), `remote_user_store_from_env()`, and the role taxonomy (`VALID_ROLES`, `can_publish`). |
| `sso` | The `conter_sso` signed cookie: `install_sso_central` (issuer, on the Central) and `install_sso_gate` (subapps), sliding expiry, global logout via `GET /sso/logout`. |
| `license` | Node licence (v1.5): the Central serves the signed `.lic` over `/api/license/v1/current`; each subapp validates it itself with `CentralLicenseGate`. |
| `link` | Station link: a bench pairs once with a code from the Central and from then on keeps a signed copy of the Central's users, synced periodically and used offline. |
| `internal` | Internal API (contract v1.9): the services of one Central call each other under `/internal/v1`, over loopback, with no tokens — the Central hands out the plant's secret and the contract signs and checks every call. |

## Wiring in a `control_foundation` app

```python
from central_server_app_contract.auth import remote_user_store_from_env
from central_server_app_contract.contract import create_health_blueprint
from central_server_app_contract.sso import install_sso_gate

def flask_factory(ui):
    def gate(app):
        secret = os.environ.get("CONTER_SSO_SECRET", "")
        if secret:
            install_sso_gate(app, secret=secret,
                             central_url=os.environ["CONTER_AUTH_URL"],
                             max_age_seconds=8 * 3600)

    return create_control_app(
        ui, ...,
        blueprints=[create_health_blueprint(...), ...],
        user_store=remote_user_store_from_env(),  # None → local SQLite
        enable_health=False,       # /health is the contract's, not the chassis'
        pre_login_guard=gate,      # SSO gate must run before the login guard
    )
```

The three `create_control_app` parameters used above (`user_store`,
`enable_health`, `pre_login_guard`) exist since `control_foundation`
1.1 (with `auth_options` and `is_supervisor_resolver` joining in 1.2).

## Node licence (v1.5)

A CONTER `.lic` is issued **per machine** (the machine code comes from the
hardware) and covers every app on that node — profile `conter-node`, not
one profile per app. The Central is its custodian: it holds the file and
serves it to anyone presenting a service key. **Each subapp validates it
itself.**

Why validate locally instead of trusting a verdict: a tampered Central
could answer "yes" to everything. Verifying the Ed25519 signature in each
process means bypassing the gate requires the private key, which ships in
no artifact. The price is that subapps bundle the crypto (`license_core`);
that is a deliberate trade.

Serving the `.lic` over HTTP does not expose it — it is a **signed**
document, not a secret. Copied to another machine it meets a different
machine code.

```
GET /api/license/v1/current
Headers: Authorization: Bearer <service-key>
→ 200  {"ok": true, "license": "<.lic text>", "profile": "conter-node"}
→ 404  the Central has no licence installed
→ 401  bad or missing service key
```

```python
import time
from central_server_app_contract.license import (
    CentralLicenseGate, LicenseClient, NODE_PROFILE,
)
from control_foundation.paths import app_data_dir
from license_core import compute_fingerprint, verify_license

# The anchor IS local: it measures the passing of time on THIS machine.
# The `.lic` is not — the Central holds it and serves it over HTTP.
anchor = app_data_dir() / "license" / "time_anchor.dat"
anchor.parent.mkdir(parents=True, exist_ok=True)

def verify(lic_text):
    return verify_license(
        lic_text,
        current_fingerprint=compute_fingerprint(),
        system_now=int(time.time()),
        anchor_path=anchor,
        expected_profile=NODE_PROFILE,
        max_internal_ts=0, max_os_ts=0,     # layers 2 and 3, if the app has them
    )

gate = CentralLicenseGate(
    client=LicenseClient(base_url=os.environ["CONTER_AUTH_URL"],
                         service_key=os.environ["CONTER_AUTH_KEY"]),
    verifier=verify,
    on_giving_up=lambda why: request_shutdown(),          # ordered stop
)
boot_guard = make_license_boot_guard(gate, ...)           # control_foundation
```

The verifier calls `license_core.verify_license` **directly**, and not
`control_foundation`'s `LicenseGate`, on purpose: that gate verifies the
`license.dat` **on disk**, which in the node model never exists locally —
the Central custodies the file. Its equivalent for loose text is private
(`_verify`), so wrapping it would tie the app to an internal detail. If
the chassis ever exposes it, this becomes a one-liner and recovers the
gate's cache and dev/prod toggle.

Four decisions baked into `CentralLicenseGate`:

1. **The subapp validates.** It asks for the `.lic` and checks the
   signature locally.
2. **On boot and every ~100 minutes** (`DEFAULT_REFRESH_SECONDS = 6000`).
   Verifying is expensive and a licence changes once a year. Accepted
   trade-off: an expiring licence stays admitted until the next refresh.
3. **A Central that answers "no licence" is not retried** — insisting
   would not change the answer, and it is no reason to shut down: the
   degraded screen is the right outcome.
4. **A Central that does not answer is retried** (`DEFAULT_RETRIES = 3`,
   one minute apart) before giving up. The Central restarts for ordinary
   reasons — a version upgrade, a port change, the panel's restart button
   — and shutting down on the first failure would turn every restart into
   a plant stoppage. Once the retries are exhausted, `on_giving_up` fires
   **once**; that is where the app wires its ordered shutdown. The gate
   never kills a process itself.

## Localized descriptions (v1.6)

The contract's `description` is one language-independent string, and the
supervisor has no idea which locale the operator is reading in. Since
v1.6 an app may publish a `{language tag: text}` map next to it:

```python
APP_DESCRIPTIONS = {"en": "Files", "es": "Ficheros"}

handle_preboot_flags(args, ..., descriptions=APP_DESCRIPTIONS)
create_health_blueprint(..., app_descriptions=APP_DESCRIPTIONS)
```

Both doors then carry the same `descriptions` key — `--info` on stdout
and `GET /version` over HTTP — which matters because the supervisor
compares what it discovered cheaply at registration with what the
running process reports. Pass the map to one and not the other and the
two disagree.

Four things to know:

- **Additive.** Omit the argument and both payloads are byte-for-byte
  what they were before: the key is absent, not empty. No consumer
  needs to change.
- **`description` stays.** It remains the fallback for a locale that
  isn't in the map; `descriptions` never replaces it.
- **Tags are normalized**, lowercased with `_` folded to `-` (`es_ES` →
  `es-es`), so apps can hand over whatever their i18n layer calls a
  locale. `contract.normalize_descriptions` is exported so the Central
  normalizes the same way before matching.
- **Malformed entries vanish**, they don't raise — a hand-edited app
  constant with one bad line must not break service registration. Text
  is plain content: escape it yourself when rendering HTML.

## Location name (v1.7)

The Central owns one setting, the name of the site it is installed in
(`Pamplona`), and every managed app shows it **the same way**, so an
operator with a dozen tabs open knows which plant each one belongs to.

- **Transport**: the `CONTER_LOCATION` env var, set by the Central when it
  spawns the app. Not a flag: an app built before 1.7 would die on an
  unknown flag, while it ignores an unknown variable. A renamed site
  reaches a subapp on its next start.
- **Rendering**, identical everywhere and always uppercase: after the app
  name in the header (thin rule, flat accent colour `--neon-text`, no
  glow), under the app name on the login, left-aligned beside a larger
  logo, and in front of the tab title
  (`PAMPLONA · Conter Stats`, in front because browsers truncate tabs from
  the right). Empty → nothing rendered.

Wiring, three lines:

```python
from central_server_app_contract.location import install_location, LOGIN_TEMPLATE

install_location(app)                                   # after create_control_app
create_control_app(..., auth_options=dict(login_template=LOGIN_TEMPLATE, ...))
```

```jinja
{# the app's base.html, which status/settings/user base templates must point to #}
{% block app_styles %}...{% include "conter_contract/location_head.html" %}{% endblock %}
```

The templates are served from Python (`DictLoader`), not package data, so
no `.spec` change is needed. `normalize_location` never raises and drops
anything that is not a letter, a digit or one of ` -./()#+,_`;
`is_valid_location` is the validator the Central puts on its setting.

## Guest access (v1.8)

The Central's login offers **Access as guest**: no password, a session with
role `guest`. Since 1.8 that guest travels by SSO like any user — the token
carries `"g": true` and never admin — and **each app decides** whether it
lets one in and what a guest sees there. Nothing is blocked by default rule
beyond that: an app that lets guests in is responsible for every route a
guest can reach.

- **Keeping them out is the default.** `install_sso_gate(...,
  allow_guest=False)` answers a guest with a plain 403 (or with
  `guest_denied()`), public endpoints excepted. An app that upgrades the
  contract without deciding stays closed.
- **Letting them in**: `allow_guest=True`. The session then says
  `is_guest=True`, `role="guest"`, `is_admin=False`; what a guest may see
  is the app's own business, decided from those keys.
- **Declare it** with the same value in `--info` and `/version`:
  `handle_preboot_flags(..., guest_access=True)` and
  `create_health_blueprint(..., guest_access=True)`. The Central shows a
  guest only the apps whose `/version` says `true`, and its proxy answers
  403 to the rest — which is what keeps a guest out of an app older than
  1.8, which would take the guest for one more user.

```python
install_sso_gate(app, ..., allow_guest=True)
create_health_blueprint(..., guest_access=True)
handle_preboot_flags(args, ..., guest_access=True)
```

## Station link

A **station** is a machine on the plant's network that is not a subapp —
a test bench with its own login. Linking it hands its users over to the
Central: from then on the bench has **exactly** the Central's accounts,
`conter` included, and none of its own.

```python
from central_server_app_contract.link import install_central_link

install_central_link(app, user_store, state_path=data_dir / "central_link.json")
```

`user_store` is the chassis' `UserStore` (control_foundation ≥ the
version with `replace_users`). That gives the station:

- `GET /api/central-link` — linked or not, to which Central, last sync and
  its error. Admin only, like the three below.
- `POST /api/central-link/pair` `{"url", "code", "name"}` — pairs with a
  one-time code an admin of the Central generated (*Settings → Linked
  stations*, valid 10 minutes) and syncs at once. 409 if already linked.
- `POST /api/central-link/sync` — sync now.
- `POST /api/central-link/unlink` — tells the Central (best effort), forgets
  the key and gives the accounts back to the bench **as they are**.

What happens on each sync:

1. A `GET /api/link/v1/users` signed with the station's own key (HMAC over
   method, path, time, a nonce and the `If-None-Match`). The Central
   answers 304 when nothing changed, which is most of the time.
2. A 200 is accepted only if its signature (over the same nonce, the
   status, the ETag and the body) checks out, and its version matches its
   body. Then `UserStore.replace_users` swaps **all** accounts in one
   transaction: the ones not in the Central are deleted, `conter` takes the
   Central's password, and the users page goes read-only.
3. Anything else — no network, a 5xx, a bad signature, a clock more than
   five minutes off (retried once with the Central's time) — changes
   nothing. The bench keeps logging people in against the last copy, and
   `LinkSync` retries after a minute, doubling up to the normal interval
   (30 minutes by default).

The copy carries **password hashes**, never passwords. The link runs over
the Central's self-signed HTTPS without verifying it, like everything else
on the plant's network; integrity comes from the per-station key, which
only the two ends know. The key lives in `state_path` (mode 600): anyone
who can read that file can read the users' hashes from the Central until
the station is removed there.

### Calling a service of the Central from a station

A linked station can also talk to the Central's services. It is always the
station that calls — the Central never needs to reach a bench:

```python
from central_server_app_contract.link import LinkError, ServiceMissing, StationChannel

channel = StationChannel(data_dir / "central_link.json")
if channel.linked:
    r = channel.request("ini-configurator", "POST", "poll", json={"type": "vision"})
```

That is `POST /api/link/v1/services/ini-configurator/poll`, signed with the
station's key **including the body**, and the answer is accepted only if the
Central signed it for this very request. The Central hands it to the
service's internal route `/internal/v1/stations/poll` adding who calls
(`?station=<client_id>&name=…`): a service opens itself to stations by
installing an `InternalBlueprint("stations")`, and nothing else of it is
reachable. `ServiceMissing` (a `LinkError`) means the service is not there
or offers nothing to stations: ask again later, not soon.

## Internal API (v1.9)

How the services of one Central talk to each other. **Private and separate
from the public API**: the public one is `/api/v<N>`, for applications
outside, with a token per app; this one is `/internal/v1`, only between
the services the Central launched, and with nothing to create or copy.

**The callee** declares routes on an `InternalBlueprint` and installs it in
`pre_login_guard`, **before** the SSO gate:

```python
from central_server_app_contract import internal

stats = internal.InternalBlueprint("stats", __name__)   # /internal/v1/stats/…

@stats.route("/last-tests")
def last_tests():
    n = int(request.args.get("n", 10))
    return {"tests": ..., "asked_by": internal.caller()}

def gate(app):
    internal.install_internal_api(app, stats)    # first
    install_sso_gate(app, ...)                   # then the people
```

**The caller** names the service and the path, relative to `/internal/v1`:

```python
r = internal.get("conter-stats", "/stats/last-tests", params={"n": 10})
if r.ok:
    tests = r.json()["tests"]

internal.post("ini-configurator", "/files/reload", json={"file": "x.ini"})
internal.services()                 # the Central's services and their state
internal.catalog("conter-stats")    # its internal routes
internal.get(internal.CENTRAL, "/central/services")   # the Central is one too
```

What makes it safe without tokens:

- **The Central gives every service it launches three variables**:
  `CONTER_INTERNAL_SECRET` (one per plant), `CONTER_INTERNAL_URL` (the
  Central, on loopback) and `CONTER_SERVICE_NAME`. By environment, not by
  flag: an app that predates 1.9 ignores them, and the secret is in no
  one's command line.
- **Every call carries `X-Conter-Internal`**, an HMAC-SHA256 over caller,
  method, path, query, time, nonce and body hash. More than five minutes
  off, a nonce already seen, or any part changed — refused.
- **Anything that does not sign is a 404**, not a 401: from outside the
  internal API does not exist. Nor does a call that is not from this
  machine — and the Central's proxy never forwards
  `/services/<n>/internal/…`, whatever the path looks like.
- **People never reach it.** The guard answers the call itself, so the
  login guard and the SSO gate never see it, and an `InternalBlueprint`
  refuses on its own anything the guard did not pass — even mounted by
  hand. A user session is not a signature.
- **No secret, no internal API**: launched by hand or by an older Central,
  `install_internal_api` registers nothing and returns `False`.

What the caller gets:

- a `Response` (`status`, `ok`, `json()`, `text`, `headers`) for any HTTP
  answer, errors included — a 404 or a 500 from the other service is an
  answer, not an exception. Unknown routes and wrong methods answer in
  JSON;
- `ServiceUnavailable` when the service is unknown, stopped, or does not
  answer, fast (5 s timeout by default). The directory is kept 30 s; a
  refused connection (the port moved) reads it again and retries once, and
  a service the cached copy calls stopped is looked up again — at most
  every 2 s — so one that is back is seen at once;
- `InternalError` (the base) when this service has no internal API at all.

The trust model, said plainly: **every service of a Central trusts every
other one**. There is one secret per plant, so any of them can call any
internal route and could claim to be another; `internal.caller()` is for
logs and decisions, not proof against a sibling. Whoever can read a
service's environment on the server — an administrator of that machine —
has the secret, as with the SSO secret. The calls go over loopback, to the
port the Central gave the service, without the proxy and without TLS
verification (every app ships the same self-signed pair).

## Contract summary (v1.9)

- **Endpoints**: `GET /health` → `{status, version, uptime_seconds, db}`;
  `GET /version` → `{app, version, built, contract, display_name,
  description}` plus `descriptions` when the app publishes one (v1.6)
  and `guest_access` when it declares it (v1.8);
  `GET /icon` → PNG; `POST /shutdown` (Bearer
  `CONTER_SHUTDOWN_TOKEN`) → clean exit.
- **Preboot**: `--version` and `--info` print and exit without booting
  Flask or touching the DB.
- **Env**: `CONTER_DATA_DIR`, `CONTER_SHUTDOWN_TOKEN`,
  `CONTER_URL_PREFIX`, `CONTER_AUTH_URL`, `CONTER_AUTH_KEY`,
  `CONTER_SSO_SECRET`, `CONTER_LOCATION` (v1.7), `CONTER_INTERNAL_SECRET`,
  `CONTER_INTERNAL_URL` and `CONTER_SERVICE_NAME` (v1.9), `LOG_LEVEL`.
- **Internal API** (v1.9): `/internal/v1/…` between the services of one
  Central, signed with the plant's secret, never through the proxy. See
  *Internal API* above.
- **Log level**: precedence is flag > `CONTER_LOG_LEVEL` > `LOG_LEVEL`,
  and the canonical tuple is exported as
  `contract.LOG_LEVEL_ENV_VARS` — pass it to the chassis instead of
  writing the literal:

  ```python
  from central_server_app_contract.contract import LOG_LEVEL_ENV_VARS
  from control_foundation.runtime.logging_pref import resolve_cli_level

  level = resolve_cli_level(args.log_level, env_vars=LOG_LEVEL_ENV_VARS)
  setup_logging_from_conf(config_dir(), config_key=..., level=level)
  ```

  `apply_contract_env` exports `LOG_LEVEL` **only when someone asked for a
  level** (the flag on the command line, or one of those variables already
  set). Since v0.5.0: exporting it always made the chassis believe a level
  had been requested on every boot, which left the `.conf`'s `[logging]`
  section decorative — the operator edited it from Settings, saved, and
  nothing happened. That also means the order of these two calls no longer
  matters.
- **Central auth**: subapps launched with `--auth-url`/`--auth-key`
  verify credentials against the Central; with `--sso-secret` the
  shared `conter_sso` cookie replaces the local login.

## Tests

```bash
pip install -e ".[test]"
pytest
```
