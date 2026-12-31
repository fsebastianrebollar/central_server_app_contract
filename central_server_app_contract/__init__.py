"""Central Server App Contract — the CONTER supervisor contract.

Reduced scope (since v0.2.0): this package is no longer a full web chassis.
The generic chassis (auth UI, design system, settings, wiki, i18n)
lives in ``control_foundation``; what remains here is exactly the
protocol between the Central server and its managed apps — the part
that only makes sense inside a CONTER plant:

- contract.health     — /health /version /icon /shutdown blueprint factory
- contract.cli        — argparse helpers for --headless/--prefix/--info/…
- contract.data_paths — CONTER_DATA_DIR resolver
- location            — the plant's location name (contract 1.7):
                        CONTER_LOCATION + the shared header/login/tab
                        rendering
- version             — bundled-version-file + pyproject reader + uptime
- auth                — RemoteUserStore against the Central's
                        /api/auth/v1 + remote_user_store_from_env
                        + role taxonomy (VALID_ROLES, can_publish)
- sso                 — conter_sso signed cookie: issuer (Central) and
                        gate (subapps), sliding expiry, global logout
- license             — node licence: the Central serves the signed
                        ``.lic``, each subapp validates it itself
                        (CentralLicenseGate, LicenseClient)
- link                — station link: a bench takes all its users from
                        the Central and keeps working offline on the
                        last signed copy; it can also call the services
                        of the Central that offer something to stations
- internal            — internal API (contract 1.9): the services of one
                        Central call each other under /internal/v1, signed
                        with the plant's secret, no tokens

The last full-chassis release is tagged ``v0.1.0``; apps that have not
yet migrated to ``control_foundation`` must pin that tag.
"""

__version__ = "0.11.0"
