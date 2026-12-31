"""Internal API: services of one Central calling each other.

What has to be true, because it is what makes it safe without tokens:

- a call the contract did not sign does not exist (404), and neither does
  one that does not come from this machine;
- a signature covers the whole call: another method, path, query, body or
  caller breaks it; an old one and a repeated one are refused;
- the login guard and the SSO gate never see an internal call, and an
  internal route is never reachable by another way;
- the caller finds the other service through the Central, and survives it
  moving to another port.
"""

from __future__ import annotations

import socket
import threading
import time

import pytest
from flask import Flask, jsonify, redirect, request, session
from werkzeug.serving import make_server

from central_server_app_contract import internal
from central_server_app_contract.internal import protocol as P

SECRET = "plant-secret"


# ---- protocol ----------------------------------------------------------------

def _verify(header, method="GET", path="/internal/v1/x", query="", body=b"",
            **kw):
    return P.verify(SECRET, header, method, path, query, body, **kw)


def test_a_signed_call_names_its_caller():
    h = P.sign(SECRET, "file-parser", "GET", "/internal/v1/x")
    assert _verify(h) == "file-parser"


@pytest.mark.parametrize("change", [
    {"method": "POST"}, {"path": "/internal/v1/y"}, {"query": "a=1"},
    {"body": b"{}"},
])
def test_the_signature_covers_the_whole_call(change):
    h = P.sign(SECRET, "file-parser", "GET", "/internal/v1/x")
    assert _verify(h, **change) is None


def test_another_caller_cannot_reuse_a_signature():
    caller, rest = P.sign(SECRET, "file-parser", "GET",
                          "/internal/v1/x").split(";", 1)
    assert _verify("conter-stats;" + rest) is None


def test_another_secret_does_not_sign():
    h = P.sign("other", "file-parser", "GET", "/internal/v1/x")
    assert _verify(h) is None


def test_an_old_call_is_refused():
    h = P.sign(SECRET, "a", "GET", "/internal/v1/x",
               now=time.time() - P.CLOCK_SKEW_SECONDS - 5)
    assert _verify(h) is None


def test_a_repeated_call_is_refused():
    nonces = P.NonceCache()
    h = P.sign(SECRET, "a", "GET", "/internal/v1/x")
    assert _verify(h, nonces=nonces) == "a"
    assert _verify(h, nonces=nonces) is None


@pytest.mark.parametrize("header", [
    None, "", "garbage", "a;1;2", "A;1;0123456789abcdef;" + "0" * 64,
    "a;x;0123456789abcdef;" + "0" * 64,
])
def test_a_malformed_header_is_nothing(header):
    assert _verify(header) is None


def test_no_secret_never_verifies():
    h = P.sign(SECRET, "a", "GET", "/internal/v1/x")
    assert P.verify("", h, "GET", "/internal/v1/x") is None
    with pytest.raises(ValueError):
        P.sign("", "a", "GET", "/internal/v1/x")


# ---- callee ------------------------------------------------------------------

def _callee(secret=SECRET, name="conter-stats", install=True):
    app = Flask(__name__)
    app.secret_key = "k"
    bp = internal.InternalBlueprint("stats", __name__)

    @bp.route("/last")
    def last():
        return jsonify({"n": request.args.get("n"), "by": internal.caller(),
                        "session": session.get("user_id")})

    @bp.route("/echo", methods=["POST"])
    def echo():
        return jsonify({"got": request.get_json(), "by": internal.caller()})

    @bp.route("/boom")
    def boom():
        return jsonify({"error": "bad"}), 400

    if install:
        on = internal.install_internal_api(app, bp, secret=secret,
                                           service_name=name)
    else:
        app.register_blueprint(bp)
        on = False

    # What every app has after pre_login_guard: a guard for people.
    @app.before_request
    def _people_only():
        if not session.get("user_id"):
            return redirect("/login")
        return None

    @app.route("/login")
    def login():
        return "login"

    app.config["internal_on"] = on
    return app


def _signed(client, method, path, *, query="", json=None, caller="file-parser",
            secret=SECRET, remote="127.0.0.1"):
    import json as _j
    body = _j.dumps(json).encode() if json is not None else b""
    h = P.sign(secret, caller, method, path, query, body)
    url = path + ("?" + query if query else "")
    return client.open(url, method=method, data=body or None,
                       content_type="application/json" if body else None,
                       headers={P.HEADER: h},
                       environ_base={"REMOTE_ADDR": remote})


def test_a_signed_call_goes_past_the_guard_for_people():
    c = _callee().test_client()
    r = _signed(c, "GET", "/internal/v1/stats/last", query="n=3")
    assert r.status_code == 200
    assert r.get_json() == {"n": "3", "by": "file-parser", "session": None}


def test_an_unsigned_call_does_not_exist():
    c = _callee().test_client()
    r = c.get("/internal/v1/stats/last")
    assert r.status_code == 404
    # …and the guard for people never saw it (no redirect to the login).
    assert "location" not in {k.lower() for k in r.headers.keys()}


def test_a_user_session_is_not_a_signature():
    app = _callee()
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = "conter"
    assert c.get("/internal/v1/stats/last").status_code == 404


def test_a_call_from_another_machine_does_not_exist():
    c = _callee().test_client()
    r = _signed(c, "GET", "/internal/v1/stats/last", remote="192.168.1.50")
    assert r.status_code == 404


def test_a_body_travels_and_is_signed():
    c = _callee().test_client()
    r = _signed(c, "POST", "/internal/v1/stats/echo", json={"a": 1})
    assert r.status_code == 200
    assert r.get_json() == {"got": {"a": 1}, "by": "file-parser"}


def test_unknown_routes_and_methods_answer_in_json():
    c = _callee().test_client()
    r = _signed(c, "GET", "/internal/v1/stats/nope")
    assert r.status_code == 404 and r.get_json() == {"error": "not found"}
    r = _signed(c, "GET", "/internal/v1/stats/echo")
    assert r.status_code == 405 and r.get_json() == {"error": "method not allowed"}
    assert "POST" in r.headers["Allow"]


def test_the_rest_of_the_app_is_untouched():
    c = _callee().test_client()
    assert c.get("/anything").status_code == 302


def test_the_index_lists_the_internal_routes():
    c = _callee().test_client()
    r = _signed(c, "GET", "/internal/v1/")
    assert r.status_code == 200
    data = r.get_json()
    assert data["service"] == "conter-stats"
    assert data["apis"] == ["stats"]
    assert {"path": "/stats/echo", "methods": ["POST"]} in data["routes"]
    assert {"path": "/stats/last", "methods": ["GET"]} in data["routes"]


def test_without_a_secret_there_is_no_internal_api():
    app = _callee(secret="")
    assert app.config["internal_on"] is False
    c = app.test_client()
    r = _signed(c, "GET", "/internal/v1/stats/last")
    assert r.status_code == 302  # not a route: the guard for people sends it off
    assert not any(r.rule.startswith(P.PREFIX) for r in app.url_map.iter_rules())


def test_a_blueprint_mounted_by_hand_is_still_closed():
    app = _callee(install=False)
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = "conter"
    assert c.get("/internal/v1/stats/last").status_code == 404


def test_install_takes_only_internal_blueprints():
    from flask import Blueprint
    with pytest.raises(TypeError):
        internal.install_internal_api(Flask(__name__), Blueprint("x", __name__),
                                      secret=SECRET)


# ---- caller, over real HTTP --------------------------------------------------

class _Server:
    def __init__(self, app, port=0):
        self.srv = make_server("127.0.0.1", port, app, threaded=True)
        self.port = self.srv.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        self.t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.t.start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def _central(directory: list[dict]):
    app = Flask(__name__)
    bp = internal.InternalBlueprint("central", __name__)

    @bp.route("/services")
    def services():
        app.config["reads"] = app.config.get("reads", 0) + 1
        return jsonify({"services": directory})

    internal.install_internal_api(app, bp, secret=SECRET,
                                  service_name=P.CENTRAL)
    return app


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def plant():
    stats = _Server(_callee())
    directory = [
        {"name": "conter-stats", "status": "running", "url": stats.url},
        {"name": "copy-paster", "status": "stopped",
         "url": f"http://127.0.0.1:{_free_port()}"},
    ]
    central_app = _central(directory)
    central = _Server(central_app)
    client = internal.InternalClient(central_url=central.url, secret=SECRET,
                                     caller="file-parser")
    yield {"client": client, "stats": stats, "central": central,
           "central_app": central_app, "directory": directory}
    for s in (stats, central):
        try:
            s.stop()
        except Exception:
            pass


def test_the_caller_finds_the_service_through_the_central(plant):
    r = plant["client"].get("conter-stats", "/stats/last", params={"n": 10})
    assert r.ok
    assert r.json() == {"n": "10", "by": "file-parser", "session": None}


def test_a_post_carries_json(plant):
    r = plant["client"].post("conter-stats", "/stats/echo", json={"x": [1, 2]})
    assert r.json() == {"got": {"x": [1, 2]}, "by": "file-parser"}


def test_an_http_error_is_an_answer_not_an_exception(plant):
    r = plant["client"].get("conter-stats", "/stats/boom")
    assert r.status == 400 and not r.ok
    assert r.json() == {"error": "bad"}


def test_the_directory_is_kept_for_a_while(plant):
    c = plant["client"]
    c.get("conter-stats", "/stats/last")
    c.get("conter-stats", "/stats/last")
    assert plant["central_app"].config["reads"] == 1
    assert [s["name"] for s in c.services()] == ["conter-stats", "copy-paster"]


def test_a_stopped_or_unknown_service_fails_fast(plant):
    c = plant["client"]
    with pytest.raises(internal.ServiceUnavailable, match="stopped"):
        c.get("copy-paster", "/x")
    with pytest.raises(internal.ServiceUnavailable, match="no such service"):
        c.get("ini-configurator", "/x")


def test_a_service_that_comes_back_is_seen_without_waiting(plant, monkeypatch):
    from central_server_app_contract.internal import client as C
    c = plant["client"]
    with pytest.raises(internal.ServiceUnavailable, match="stopped"):
        c.get("copy-paster", "/x")
    reads = plant["central_app"].config["reads"]
    # Asked again at once: the cached answer stands, the Central is spared.
    with pytest.raises(internal.ServiceUnavailable, match="stopped"):
        c.get("copy-paster", "/x")
    assert plant["central_app"].config["reads"] == reads
    # Later, it is back: one look at the directory and the call goes.
    plant["directory"][1].update(status="running", url=plant["stats"].url)
    monkeypatch.setattr(C, "DOWN_RECHECK", 0.0)
    assert c.get("copy-paster", "/stats/last").ok


def test_a_service_that_moved_is_found_again(plant):
    c = plant["client"]
    assert c.get("conter-stats", "/stats/last").ok
    plant["stats"].stop()
    moved = _Server(_callee())
    try:
        plant["directory"][0]["url"] = moved.url
        r = c.post("conter-stats", "/stats/echo", json={"a": 1})
        assert r.ok and r.json()["got"] == {"a": 1}
    finally:
        moved.stop()


def test_a_service_that_is_gone_says_so(plant):
    plant["stats"].stop()
    with pytest.raises(internal.ServiceUnavailable, match="no answer"):
        plant["client"].get("conter-stats", "/stats/last")


def test_without_the_central_there_is_no_directory(plant):
    plant["central"].stop()
    with pytest.raises(internal.ServiceUnavailable, match="Central"):
        plant["client"].get("conter-stats", "/stats/last")


def test_the_central_itself_is_a_service(plant):
    r = plant["client"].get(P.CENTRAL, "/central/services")
    assert r.ok and r.json()["services"][0]["name"] == "conter-stats"


def test_the_catalog_of_a_service(plant):
    cat = plant["client"].catalog("conter-stats")
    assert cat["service"] == "conter-stats"
    assert {"path": "/stats/last", "methods": ["GET"]} in cat["routes"]


def test_a_wrong_secret_gets_nothing(plant):
    c = internal.InternalClient(central_url=plant["central"].url,
                                secret="wrong", caller="file-parser")
    with pytest.raises(internal.ServiceUnavailable, match="404"):
        c.services()


def test_from_env_needs_the_three_variables(monkeypatch):
    for v in (P.CENTRAL_URL_ENV, P.SECRET_ENV, P.SERVICE_NAME_ENV):
        monkeypatch.delenv(v, raising=False)
    internal.reset_default_client()
    with pytest.raises(internal.InternalError):
        internal.get("conter-stats", "/x")
    monkeypatch.setenv(P.CENTRAL_URL_ENV, "http://127.0.0.1:1")
    monkeypatch.setenv(P.SECRET_ENV, SECRET)
    monkeypatch.setenv(P.SERVICE_NAME_ENV, "file-parser")
    internal.reset_default_client()
    assert internal.default_client().caller == "file-parser"
    internal.reset_default_client()


def test_the_central_can_bring_its_own_directory():
    """The Central calls its services without asking itself over HTTP."""
    srv = make_server("127.0.0.1", 0, _callee(), threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = internal.InternalClient(
            central_url="http://127.0.0.1:1", secret=SECRET, caller=P.CENTRAL,
            directory=lambda: [{"name": "conter-stats", "status": "running",
                                "url": f"http://127.0.0.1:{srv.server_port}"},
                               {"name": "off", "status": "stopped", "url": None}])
        assert c.catalog("conter-stats")["service"] == "conter-stats"
        with pytest.raises(internal.ServiceUnavailable):
            c.get("off", "/x")
    finally:
        srv.shutdown()
