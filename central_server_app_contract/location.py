"""Location name of the plant (contract 1.7).

The Central owns ONE setting —the name of the site where it is installed,
e.g. ``Pamplona``— and every managed app shows it, the same way, so an
operator with ten tabs open knows at a glance which plant each one is.

Transport: the Central passes it to each subapp in the ``CONTER_LOCATION``
environment variable when it spawns it. An env var and not a flag on
purpose: a subapp built before 1.7 would reject an unknown flag with an
argparse error and never start; an unknown env var is simply ignored. The
price is that a subapp picks up a new name on its next start.

Rendering (the standard, identical in the five apps):

- **Header**: after the app name, separated by a thin rule, in the accent
  colour (``--neon-text``), with the header's own uppercase typography.
- **Login**: a larger logo with the app name and, under it, the location
  in the accent colour, both left-aligned against the logo.
- Flat colour, no glow.
- **Tab title**: ``PAMPLONA · <title>``. In front and not behind: a browser
  with many tabs truncates them from the right, which is exactly when the
  name is needed.
- Always **uppercase**; empty name → nothing at all is rendered.

The markup lives in ``location_head.html``, which an app includes in the
``app_styles`` block of its base template, and ``login.html``, which wraps
the chassis login. Both are served from Python (``DictLoader``), not from
package data: a ``.spec`` that forgot ``collect_data_files`` would turn
every page into a ``TemplateNotFound`` 500.

The CSS hooks the chassis' own classes (``.app-header-brand``,
``.login-header``) with pseudo-elements — the brand and not the title,
because the chassis hides the title on a phone and the location has to
stay, because control_foundation has no
slot for a site label next to the brand. If it grows one, this module is
where the switch happens.
"""

from __future__ import annotations

import os
import re
import unicodedata
from typing import Callable

from flask import Blueprint, Flask
from jinja2 import DictLoader

LOCATION_ENV = "CONTER_LOCATION"
MAX_LOCATION_LENGTH = 32

# Letters and digits of any script, plus a few separators a place name
# uses ("SAN SEBASTIÁN", "PLANTA 2", "VW-NAVARRA", "LÍNEA 3/4"). Excluded
# on purpose: quotes, backslash, < > & — the value is written inside a CSS
# string and a <style> element, and with none of those it needs no escaping
# there at all.
_ALLOWED_PUNCT = " -./()#+,_"


def _allowed(ch: str) -> bool:
    return ch in _ALLOWED_PUNCT or unicodedata.category(ch)[0] in ("L", "N")


def is_valid_location(value, _full_config=None) -> bool:
    """Schema validator for the Central's setting (``Parameter.validator``).

    Empty is valid (= no location). Case is not checked: it is displayed
    uppercase whatever was typed.
    """
    if not isinstance(value, str):
        return False
    text = value.strip()
    return len(text) <= MAX_LOCATION_LENGTH and all(_allowed(c) for c in text)


def normalize_location(value) -> str:
    """The name as it is displayed: trimmed, single-spaced, uppercase.

    Never raises: disallowed characters are dropped and the result is cut
    to :data:`MAX_LOCATION_LENGTH`. A label must never break a page.
    """
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split()).upper()
    text = " ".join("".join(c for c in text if _allowed(c)).split())
    return text[:MAX_LOCATION_LENGTH].strip()


def location_from_env(environ=None) -> str:
    """What the Central passed to this process (``""`` if nothing)."""
    env = os.environ if environ is None else environ
    return normalize_location(env.get(LOCATION_ENV, ""))


_HEAD = """\
{%- if conter_location -%}
<style>
:root { --conter-location: "{{ conter_location }}"; }
.app-header-brand::after {
    content: var(--conter-location);
    margin-left: 2px;
    padding-left: 12px;
    border-left: 1px solid var(--border);
    color: var(--neon-text, var(--neon));
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 1.2px;
    line-height: 20px;
    text-transform: uppercase;
    white-space: nowrap;
}
.login-header {
    display: grid;
    grid-template-columns: auto auto;
    justify-content: center;
    align-items: center;
    column-gap: 14px;
    row-gap: 2px;
}
.login-header .app-header-logo {
    grid-row: 1 / span 2;
    width: 52px;
    height: 52px;
    border-radius: 8px;
    font-size: 20px;
}
.login-header .login-title {
    grid-column: 2;
    align-self: end;
}
.login-header::after {
    content: var(--conter-location);
    grid-column: 2;
    align-self: start;
    color: var(--neon-text, var(--neon));
    font-size: 14px;
    font-weight: 700;
    letter-spacing: 2px;
    text-transform: uppercase;
}
</style>
<script>
(function () {
    var loc = {{ conter_location|tojson }};
    var prefix = loc + " \\u00b7 ";
    function apply() {
        if (document.title.indexOf(prefix) !== 0) {
            document.title = prefix + document.title;
        }
    }
    apply();
    // A page that sets its own title later (JS) keeps the location too.
    document.addEventListener("DOMContentLoaded", function () {
        apply();
        var t = document.querySelector("title");
        if (t && window.MutationObserver) {
            new MutationObserver(apply).observe(t, {childList: true});
        }
    });
})();
</script>
{%- endif -%}
"""

_LOGIN = """\
{% extends "control_foundation/auth/login.html" %}
{% block head_extra %}{{ super() }}{% include "conter_contract/location_head.html" %}{% endblock %}
"""

TEMPLATES = {
    "conter_contract/location_head.html": _HEAD,
    "conter_contract/login.html": _LOGIN,
}

#: Pass as ``auth_options=dict(login_template=LOGIN_TEMPLATE)``.
LOGIN_TEMPLATE = "conter_contract/login.html"
HEAD_TEMPLATE = "conter_contract/location_head.html"


class _LocationBlueprint(Blueprint):
    """A blueprint whose templates come from :data:`TEMPLATES`."""

    @property
    def jinja_loader(self):  # type: ignore[override]
        return DictLoader(TEMPLATES)


def install_location(app: Flask, *,
                     get_location: Callable[[], str] | None = None) -> None:
    """Make ``conter_location`` and the two templates available to *app*.

    Subapps call it with no argument (the name comes from
    ``CONTER_LOCATION``). The Central passes ``get_location`` reading its
    own setting, so a change shows up on its next page without a restart.
    """
    getter = get_location or location_from_env

    app.register_blueprint(_LocationBlueprint("conter_location", __name__))

    @app.context_processor
    def _conter_location():
        try:
            return {"conter_location": normalize_location(getter())}
        except Exception:  # noqa: BLE001 - a label never breaks a page
            return {"conter_location": ""}


__all__ = [
    "LOCATION_ENV",
    "MAX_LOCATION_LENGTH",
    "HEAD_TEMPLATE",
    "LOGIN_TEMPLATE",
    "TEMPLATES",
    "install_location",
    "is_valid_location",
    "location_from_env",
    "normalize_location",
]
