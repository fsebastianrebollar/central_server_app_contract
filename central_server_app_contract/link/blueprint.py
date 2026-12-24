"""A JSON API for a station's own UI: link, sync now, unlink, status.

The station draws the screen; this does the work. Admin only — on a linked
station the admins are the Central's. Mounted by ``install_central_link``.

``GET  <prefix>/``        → ``{"linked": bool, ...state without the key,
                              "managed_by"}``
``POST <prefix>/pair``    ← ``{"url", "code", "name"}``: pairs and syncs
``POST <prefix>/sync``    → the result of a sync made there and then
``POST <prefix>/unlink``  → users become the station's again
"""

from __future__ import annotations

from typing import Callable

from flask import Blueprint, jsonify, request, session

from central_server_app_contract.link import client as C


def _default_is_admin() -> bool:
    return bool(session.get("is_admin")) and not session.get("is_guest")


def create_link_blueprint(store, state_path, *, syncer: "C.LinkSync | None" = None,
                          is_admin: Callable[[], bool] = _default_is_admin,
                          name: str = "central_link",
                          url_prefix: str = "/api/central-link",
                          verify_tls: bool = False) -> Blueprint:
    bp = Blueprint(name, __name__, url_prefix=url_prefix)

    @bp.before_request
    def _admins_only():
        if not is_admin():
            return jsonify({"error": "Access denied."}), 403
        return None

    def _status():
        state = C.load_state(state_path)
        body = {"linked": state is not None,
                "managed_by": getattr(store, "managed_by", None)}
        if state is not None:
            body.update(state.public())
        return body

    def _result(res: "C.SyncResult | None"):
        body = _status()
        if res is not None:
            body["sync"] = {"ok": res.ok, "changed": res.changed,
                            "users": res.users, "error": res.error}
        return jsonify(body)

    @bp.get("/")
    def status():
        return jsonify(_status())

    @bp.post("/pair")
    def do_pair():
        data = request.get_json(silent=True) or {}
        if C.load_state(state_path) is not None:
            return jsonify({"error": "Already linked. Unlink first."}), 409
        try:
            res = C.pair(data.get("url", ""), data.get("code", ""),
                         data.get("name", ""), state_path=state_path,
                         store=store, verify_tls=verify_tls)
        except C.LinkError as e:
            return jsonify({"error": str(e)}), 400
        return _result(res)

    @bp.post("/sync")
    def do_sync():
        if C.load_state(state_path) is None:
            return jsonify({"error": "Not linked."}), 409
        res = (syncer.sync_once() if syncer is not None
               else C.sync(state_path, store, verify_tls=verify_tls))
        return _result(res)

    @bp.post("/unlink")
    def do_unlink():
        told = C.unlink(state_path, store, verify_tls=verify_tls)
        body = _status()
        body["central_told"] = told
        return jsonify(body)

    return bp


def install_central_link(app, store, state_path, *, interval: float = C.DEFAULT_INTERVAL,
                         retry: float = C.DEFAULT_RETRY, start: bool = True,
                         **bp_kwargs) -> "C.LinkSync":
    """Mount the API and start the periodic sync. Returns the syncer.

    The thread syncs only while there is a link, so a station can call this
    unconditionally at start-up: unlinked, it does nothing until an admin
    pairs it.
    """
    syncer = C.LinkSync(state_path, store, interval=interval, retry=retry,
                        verify_tls=bp_kwargs.get("verify_tls", False))
    app.register_blueprint(create_link_blueprint(store, state_path,
                                                 syncer=syncer, **bp_kwargs))
    if start:
        syncer.start()
    return syncer


__all__ = ["create_link_blueprint", "install_central_link"]
