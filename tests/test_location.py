"""Location name (contract 1.7): validation, env transport, rendering."""

import pytest
from flask import Flask, render_template_string

from central_server_app_contract.location import (
    HEAD_TEMPLATE,
    LOCATION_ENV,
    LOGIN_TEMPLATE,
    install_location,
    is_valid_location,
    location_from_env,
    normalize_location,
)


@pytest.mark.parametrize("value", ["", "Pamplona", "San Sebastián",
                                   "Planta 2", "VW-Navarra", "Línea 3/4",
                                   "a" * 32, "  Pamplona  "])
def test_valid(value):
    assert is_valid_location(value)


@pytest.mark.parametrize("value", [None, 3, "a" * 33, 'Pam"plona',
                                   "Pam'plona", "a\\b", "<b>", "a&b",
                                   "x;}body{display:none", "a\nb"])
def test_invalid(value):
    assert not is_valid_location(value)


def test_normalize_is_uppercase_single_spaced_and_never_raises():
    assert normalize_location("  san   sebastián ") == "SAN SEBASTIÁN"
    assert normalize_location('pam"<plona>') == "PAMPLONA"
    assert normalize_location(None) == ""
    assert normalize_location(["x"]) == ""
    assert len(normalize_location("x" * 100)) == 32


def test_env_transport():
    assert location_from_env({LOCATION_ENV: "pamplona"}) == "PAMPLONA"
    assert location_from_env({}) == ""


def _app(getter=None):
    app = Flask(__name__)
    install_location(app, get_location=getter)
    return app


def _render(app):
    with app.test_request_context("/"):
        return render_template_string(
            "<title>Conter Stats</title>{% include '" + HEAD_TEMPLATE + "' %}")


def test_head_renders_css_variable_and_title_prefix():
    html = _render(_app(lambda: "pamplona"))
    assert '--conter-location: "PAMPLONA";' in html
    assert ".app-header-brand::after" in html
    assert ".login-header::after" in html
    assert 'var loc = "PAMPLONA";' in html


def test_empty_location_renders_nothing():
    assert _render(_app(lambda: "")) == "<title>Conter Stats</title>"


def test_broken_getter_renders_nothing():
    def boom():
        raise RuntimeError("config unavailable")
    assert _render(_app(boom)) == "<title>Conter Stats</title>"


def test_default_getter_reads_the_env(monkeypatch):
    monkeypatch.setenv(LOCATION_ENV, "Tudela")
    assert '"TUDELA"' in _render(_app())


def test_hostile_value_cannot_escape_the_css_string():
    html = _render(_app(lambda: '"; } body { display:none } </style><script>x'))
    assert "</style><script>x" not in html
    import re
    assert re.search(r'--conter-location: "[^"<>\\]*"; }', html)


def test_login_template_is_registered():
    app = _app(lambda: "x")
    assert app.jinja_env.loader.get_source(app.jinja_env, LOGIN_TEMPLATE)
