"""A guest of the Central travels by SSO (v1.8), and each subapp decides.

The Central issues the cookie for a guest session too, marked `"g": true`;
a subapp lets it in only with `install_sso_gate(allow_guest=True)`, and
then the session says `is_guest` so the app can show what a guest may see.
Everything else about a real user's token stays as it was.
"""
from __future__ import annotations

import pytest
from flask import Flask, session

from central_server_app_contract.sso import (
    SSO_COOKIE_NAME,
    install_sso_central,
    install_sso_gate,
    issue_token,
    validate_token,
)

SECRET = "test-sso-secret"


def _cookie(response):
    for header in response.headers.getlist("Set-Cookie"):
        if header.startswith(f"{SSO_COOKIE_NAME}="):
            return header.split(";")[0].split("=", 1)[1] or None
    return None


# --- token -----------------------------------------------------------------

def test_a_guest_token_says_so_and_is_never_admin():
    token = issue_token(SECRET, username="guest", role="admin", is_admin=True,
                        is_guest=True)
    identity = validate_token(SECRET, token, max_age_seconds=60)
    assert identity["is_guest"] is True
    assert identity["is_admin"] is False
    assert identity["role"] == "guest"


def test_a_user_token_is_unchanged():
    import itsdangerous
    token = issue_token(SECRET, username="paco", role="admin", is_admin=True)
    payload = itsdangerous.URLSafeTimedSerializer(
        SECRET, salt="conter-sso-v1").loads(token)
    assert payload == {"u": "paco", "r": "admin", "a": True}
    assert validate_token(SECRET, token, max_age_seconds=60)["is_guest"] is False


# --- Central ---------------------------------------------------------------

@pytest.fixture()
def central():
    app = Flask(__name__)
    app.config.update(SECRET_KEY="t", TESTING=True)
    install_sso_central(app, secret=SECRET, max_age_seconds=1800,
                        login_endpoint="login")

    @app.route("/login/guest")
    def login_guest():
        session.update(user_id="guest", role="guest", is_admin=False,
                       is_guest=True)
        return "ok"

    @app.route("/login")
    def login():
        session.clear()
        session.update(user_id="paco", role="admin", is_admin=True)
        return "ok"

    @app.route("/me")
    def me():
        return f'{session.get("user_id")}:{bool(session.get("is_guest"))}'

    return app


def test_the_central_issues_the_cookie_for_a_guest(central):
    token = _cookie(central.test_client().get("/login/guest"))
    assert token
    assert validate_token(SECRET, token, max_age_seconds=60)["is_guest"] is True


def test_a_guest_who_then_signs_in_gets_a_user_cookie(central):
    client = central.test_client()
    client.get("/login/guest")
    token = _cookie(client.get("/login"))
    identity = validate_token(SECRET, token, max_age_seconds=60)
    assert identity["username"] == "paco" and identity["is_guest"] is False


def test_a_guest_cookie_hydrates_a_guest_session_in_the_central(central):
    client = central.test_client()
    client.set_cookie(SSO_COOKIE_NAME, issue_token(
        SECRET, username="guest", role="guest", is_admin=False, is_guest=True))
    assert client.get("/me").data == b"guest:True"


# --- subapp gate -----------------------------------------------------------

def _gate(**kwargs):
    app = Flask(__name__)
    app.config.update(SECRET_KEY="t", TESTING=True)
    install_sso_gate(app, secret=SECRET, central_url="http://127.0.0.1:5000",
                     max_age_seconds=1800, public_endpoints={"health"},
                     login_endpoints=("login",), logout_endpoint="logout",
                     **kwargs)

    @app.route("/login")
    def login():
        return "login"

    @app.route("/logout")
    def logout():
        return "bye"

    @app.route("/health")
    def health():
        return "healthy"

    @app.route("/data")
    def data():
        return (f'{session.get("user_id")}:{session.get("role")}:'
                f'{bool(session.get("is_admin"))}:{bool(session.get("is_guest"))}')

    return app


def _guest_client(app):
    client = app.test_client()
    client.set_cookie(SSO_COOKIE_NAME, issue_token(
        SECRET, username="guest", role="guest", is_admin=False, is_guest=True))
    return client


def test_an_app_that_did_not_decide_keeps_guests_out():
    client = _guest_client(_gate())
    response = client.get("/data")
    assert response.status_code == 403
    with client.session_transaction() as s:
        assert "user_id" not in s


def test_an_app_that_keeps_guests_out_still_answers_its_public_routes():
    assert _guest_client(_gate()).get("/health").data == b"healthy"


def test_an_app_can_say_how_it_keeps_guests_out():
    client = _guest_client(_gate(guest_denied=lambda: ("not for guests", 451)))
    response = client.get("/data")
    assert response.status_code == 451 and response.data == b"not for guests"


def test_an_app_that_lets_guests_in_sees_a_guest():
    assert _guest_client(_gate(allow_guest=True)).get("/data").data == \
        b"guest:guest:False:True"


def test_a_user_after_a_guest_is_no_longer_a_guest():
    app = _gate(allow_guest=True)
    client = _guest_client(app)
    client.get("/data")
    client.set_cookie(SSO_COOKIE_NAME, issue_token(
        SECRET, username="paco", role="supervisor", is_admin=False))
    assert client.get("/data").data == b"paco:supervisor:False:False"


# --- the declaration -------------------------------------------------------

def test_version_and_info_declare_guest_access_only_when_told(capsys):
    import argparse
    import json
    from central_server_app_contract.contract import create_health_blueprint
    from central_server_app_contract.contract.cli import handle_preboot_flags

    def version_payload(**kw):
        app = Flask(__name__)
        app.register_blueprint(create_health_blueprint(
            app_name="x", app_display_name="X", app_description="d",
            contract_version="1.8", get_version=lambda: "1",
            get_build_date=lambda: "", get_uptime_seconds=lambda: 0,
            db_probe=lambda: "n/a", icon_path="/nope", **kw))
        return app.test_client().get("/version").get_json()

    def info_payload(**kw):
        with pytest.raises(SystemExit):
            handle_preboot_flags(argparse.Namespace(info=True, version=False),
                                 get_version=lambda: "1", app_name="x",
                                 display_name="X", description="d",
                                 contract_version="1.8", **kw)
        return json.loads(capsys.readouterr().out)

    assert "guest_access" not in version_payload()
    assert "guest_access" not in info_payload()
    assert version_payload(guest_access=True)["guest_access"] is True
    assert info_payload(guest_access=True)["guest_access"] is True
    assert info_payload(guest_access=False)["guest_access"] is False
