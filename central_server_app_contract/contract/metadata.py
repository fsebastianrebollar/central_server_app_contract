"""Optional localized metadata shared by the CLI and HTTP discovery paths.

The contract's `description` is a single language-independent string: the
supervisor shows it next to the app in the portal and has no idea which
locale the operator is reading in. `descriptions` is the additive answer
— a `{language tag: text}` map an app may publish alongside it, so the
Central can pick a translation and fall back to `description` when the
operator's locale isn't in the map.

Normalization lives here, and *only* here, because the same map travels
through two very different doors (`--info` on stdout and `GET /version`
over HTTP) and the two payloads must agree byte for byte — the
supervisor compares what it discovered cheaply at registration with what
the running process reports.
"""
from __future__ import annotations

import re

# BCP-47-ish: a 2–3 letter primary tag plus optional subtags. Deliberately
# lax — we only police the *shape* so a typo can't turn into a key the
# Central will never match; we don't validate against a language registry.
_LANGUAGE_TAG_RE = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*")


def normalize_descriptions(value: object) -> dict[str, str]:
    """Return the sanitized `{tag: text}` map, dropping anything malformed.

    Lenient on purpose: this metadata is decorative next to the rest of
    the contract, so a hand-edited app constant with one bad entry must
    not break service registration or `/version`. Bad entries vanish
    instead of raising, and a non-dict becomes `{}`.

    Tags are lowercased with `_` folded to `-` (`es_ES` → `es-es`) so
    apps can hand over whatever their i18n layer calls a locale and the
    Central still finds it. Text is plain content — callers rendering it
    in HTML must escape it themselves.
    """
    if not isinstance(value, dict):
        return {}
    result: dict[str, str] = {}
    for language, text in value.items():
        if not isinstance(language, str) or not isinstance(text, str):
            continue
        tag = language.strip().replace("_", "-").lower()
        if _LANGUAGE_TAG_RE.fullmatch(tag) and text.strip():
            result[tag] = text.strip()
    return result
