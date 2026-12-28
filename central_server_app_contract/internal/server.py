"""The callee's side: declare internal routes and guard them.

::

    from central_server_app_contract import internal

    bp = internal.InternalBlueprint("stats", __name__)   # /internal/v1/stats/…

    @bp.route("/last-tests")
    def last_tests():
        return {"tests": ..., "asked_by": internal.caller()}

    def pre_login_guard(app):
        internal.install_internal_api(app, bp)
        install_sso_gate(app, ...)      # after: the internal guard goes first

Why it is wired like this:

- **It answers before the login guard and the SSO gate.** An internal call
  has no session and never will. ``install_internal_api`` puts a
  ``before_request`` in ``pre_login_guard`` — the first app hook the
  chassis runs — which, for ``/internal/v1/…`` and only for it, checks
  the signature and calls the view itself: a ``before_request`` that
  returns a response stops the ones after it, guard included. It is the
  pattern the Central already uses for the public API passthrough, and it
  needs no entry in ``public_prefixes`` nor in the SSO gate's public
  endpoints, so neither can be forgotten.
- **Anything that does not sign is a 404**, not a 401: from outside, the
  internal API does not exist. The same for a call that does not come
  from this machine — behind the Central's proxy, the chassis' trusted
  proxy middleware sets the real client address, so a proxied request is
  not loopback even if the proxy forwarded it (it does not: the Central
  cuts ``/services/<n>/internal/…`` too).
- **No secret, no internal API.** A service launched by a Central that
  predates it (or by hand) gets no ``CONTER_INTERNAL_SECRET``: the routes
  are not even registered.
"""

from __future__ import annotations

import ipaddress
import logging
import os

from flask import Blueprint, Flask, abort, g, jsonify, request
from werkzeug.exceptions import MethodNotAllowed, NotFound

from central_server_app_contract.internal import protocol as P

log = logging.getLogger(__name__)

_EXT = "conter_internal"


class InternalBlueprint(Blueprint):
    """A blueprint mounted at ``/internal/v1/<name>``.

    Its own ``before_request`` refuses any call the internal guard did not
    pass, so a route here can never be reached by another way — not even
    if someone registers the blueprint without ``install_internal_api``.
    """

    def __init__(self, name: str, import_name: str, **kwargs):
        if not P.is_valid_name(name):
            raise ValueError(f"not a valid internal API name: {name!r}")
        kwargs.setdefault("url_prefix", f"{P.PREFIX}/{name}")
        super().__init__(f"internal_{name.replace('-', '_').replace('.', '_')}",
                         import_name, **kwargs)
        self.internal_name = name
        self.before_request(_require_internal_caller)


def _require_internal_caller():
    if getattr(g, "internal_caller", None) is None:
        abort(404)
    return None


def caller() -> str | None:
    """Who is calling, inside an internal route (``None`` elsewhere)."""
    return getattr(g, "internal_caller", None)


def _is_loopback(addr: str | None) -> bool:
    try:
        return ipaddress.ip_address((addr or "").split("%")[0]).is_loopback
    except ValueError:
        return False


def _not_found():
    return jsonify({"error": "not found"}), 404


def install_internal_api(app: Flask, *blueprints: InternalBlueprint,
                         secret: str | None = None,
                         service_name: str | None = None) -> bool:
    """Mount ``blueprints`` and the guard. Call it from ``pre_login_guard``.

    ``secret`` and ``service_name`` default to what the Central passes
    (``CONTER_INTERNAL_SECRET``, ``CONTER_SERVICE_NAME``). Returns whether
    the internal API is on: without a secret nothing is registered.
    """
    secret = secret if secret is not None else os.environ.get(P.SECRET_ENV, "")
    service_name = service_name or os.environ.get(P.SERVICE_NAME_ENV, "")
    if not secret:
        log.info("internal API off: no %s", P.SECRET_ENV)
        return False
    if _EXT in app.extensions:
        raise RuntimeError("install_internal_api called twice")

    for bp in blueprints:
        if not isinstance(bp, InternalBlueprint):
            raise TypeError(f"{bp!r} is not an InternalBlueprint")
        app.register_blueprint(bp)

    nonces = P.NonceCache()
    app.extensions[_EXT] = {"service": service_name,
                            "apis": [bp.internal_name for bp in blueprints]}

    def _index():
        if getattr(g, "internal_caller", None) is None:
            abort(404)
        routes = []
        for rule in app.url_map.iter_rules():
            path = rule.rule
            if not P.is_internal_path(path) or path in (P.PREFIX, P.PREFIX + "/"):
                continue
            methods = sorted(m for m in rule.methods
                             if m not in ("HEAD", "OPTIONS"))
            routes.append({"path": path[len(P.PREFIX):], "methods": methods})
        routes.sort(key=lambda r: r["path"])
        return jsonify({"service": service_name or None,
                        "apis": app.extensions[_EXT]["apis"],
                        "routes": routes})

    app.add_url_rule(P.PREFIX + "/", "conter_internal.index", _index,
                     methods=["GET"])

    @app.before_request
    def _internal_guard():
        if not P.is_internal_path(request.path):
            return None
        if not _is_loopback(request.remote_addr):
            return _not_found()
        body = request.get_data(cache=True)
        who = P.verify(secret, request.headers.get(P.HEADER), request.method,
                       request.path,
                       request.query_string.decode("latin-1"), body,
                       nonces=nonces)
        if who is None:
            return _not_found()
        g.internal_caller = who
        if request.endpoint is None or request.endpoint not in app.view_functions:
            # Unknown internal path, or a method the route does not take.
            # Answered here in JSON: the app's own error pages are HTML for
            # people, and a caller should not have to parse them. A redirect
            # (a missing trailing slash) is Flask's to give.
            exc = request.routing_exception
            if isinstance(exc, MethodNotAllowed):
                resp = jsonify({"error": "method not allowed"})
                resp.status_code = 405
                resp.headers["Allow"] = ", ".join(exc.valid_methods or ())
                return resp
            if exc is not None and not isinstance(exc, NotFound):
                raise exc
            return _not_found()
        # Answer here: the hooks after this one (login guard, SSO gate,
        # boot guard) are about people, and this is not a person.
        return app.ensure_sync(app.view_functions[request.endpoint])(
            **(request.view_args or {}))

    return True
