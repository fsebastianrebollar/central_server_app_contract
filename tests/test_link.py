"""Station link, station side: against a small Central that speaks the
protocol, over real HTTP.

What has to be true, because it is what the plant relies on:

- pairing replaces every user, ``conter`` included, there and then;
- an unchanged list costs a 304 and changes nothing;
- a change in the Central arrives with the next sync;
- without the Central the station keeps its copy, and catches up later;
- a list the Central did not sign is never applied — nor an old one;
- unlinking gives the users back to the station.
"""

from __future__ import annotations

import json
import threading
import time

import pytest
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

from central_server_app_contract.link import (
    LinkError,
    LinkSync,
    load_state,
    pair,
    sync,
    unlink,
)
from central_server_app_contract.link import protocol as P

ROLES = ("operator", "supervisor", "admin")


class FakeStore:
    """The three members of control_foundation's UserStore that the link
    uses, with its rules: all or nothing, roles checked."""

    def __init__(self):
        self.users = {"conter": ("h-conter-local", "admin"),
                      "local": ("h-local", "operator")}
        self.managed_by = None

    def replace_users(self, users, *, source):
        for u in users:
            if u["role"] not in ROLES:
                raise ValueError(f"unknown role {u['role']}")
        self.users = {u["username"]: (u["password_hash"], u["role"])
                      for u in users}
        self.managed_by = source
        return len(self.users)

    def set_managed(self, source):
        self.managed_by = source


class Central:
    """The Central's half, as small as the protocol allows."""

    def __init__(self):
        self.code = P.new_pairing_code()
        self.clients: dict[str, str] = {}
        self.users = [
            {"username": "conter", "password_hash": "scrypt:1:1$a$central",
             "role": "admin"},
            {"username": "marta", "password_hash": "scrypt:1:1$b$m",
             "role": "supervisor"},
        ]
        self.seen: set[str] = set()
        self.clock = 0      # seconds the Central's clock is ahead
        self.tamper = None  # callable(body) -> body, after signing
        self.replay = None  # a recorded (status, headers, body) to send
        self.app = self._make_app()
        self.hits: list[int] = []

    def _make_app(self):
        app = Flask(__name__)

        @app.post(P.PAIR_PATH)
        def pair_():
            data = request.get_json()
            if P.normalize_code(data["code"]) != self.code:
                return jsonify({"error": "Unknown or expired code."}), 400
            self.code = None
            cid, key = P.new_client_id(), P.new_key()
            self.clients[cid] = key
            return jsonify({"ok": True, "client_id": cid, "key": key,
                            "central": "PAMPLONA"})

        @app.get(P.USERS_PATH)
        def users_():
            now = int(time.time()) + self.clock
            cid = request.headers.get(P.H_CLIENT, "")
            key = self.clients.get(cid)
            if key is None:
                return jsonify({"error": "unknown station"}), 401
            ts = int(request.headers.get(P.H_TIME, "0"))
            if abs(now - ts) > P.CLOCK_SKEW_SECONDS:
                return jsonify({"error": "clock", "server_time": now}), 401
            nonce = request.headers.get(P.H_NONCE, "")
            inm = request.headers.get("If-None-Match", "")
            if not P.same(request.headers.get(P.H_SIGNATURE, ""),
                          P.sign_request(key, "GET", P.USERS_PATH, ts, nonce, inm)):
                return jsonify({"error": "bad signature"}), 401
            if nonce in self.seen:
                return jsonify({"error": "replayed"}), 401
            self.seen.add(nonce)
            if self.replay is not None:
                st, hd, bd = self.replay
                return bd, st, hd
            version = P.users_version(self.users)
            tag = P.etag(version)
            if inm == tag:
                self.hits.append(304)
                return "", 304, {"ETag": tag, P.H_SIGNATURE:
                                 P.sign_response(key, nonce, 304, tag, b"")}
            body = json.dumps({"version": version, "central": "PAMPLONA",
                               "users": P.canonical_users(self.users)}).encode()
            sig = P.sign_response(key, nonce, 200, tag, body)
            if self.tamper:
                body = self.tamper(body)
            self.hits.append(200)
            return body, 200, {"ETag": tag, P.H_SIGNATURE: sig,
                               "Content-Type": "application/json"}

        @app.post(P.API_PREFIX + "/unlink")
        def unlink_():
            cid = request.headers.get(P.H_CLIENT, "")
            self.clients.pop(cid, None)
            return jsonify({"ok": True})

        return app


@pytest.fixture
def central():
    c = Central()
    srv = make_server("127.0.0.1", 0, c.app, threaded=True)
    c.url = f"http://127.0.0.1:{srv.server_port}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield c
    srv.shutdown()


@pytest.fixture
def state(tmp_path):
    return tmp_path / "central_link.json"


@pytest.fixture
def linked(central, state):
    store = FakeStore()
    res = pair(central.url, central.code.lower().replace("-", " "),
               "Bench 3", state_path=state, store=store)
    assert res is not None and res.ok, res
    return store


class TestPairing:
    def test_replaces_every_user_conter_included(self, linked):
        assert set(linked.users) == {"conter", "marta"}
        assert linked.users["conter"] == ("scrypt:1:1$a$central", "admin")
        assert linked.managed_by == "Central PAMPLONA"

    def test_the_key_stays_on_disk_and_out_of_the_status(self, linked, state):
        s = load_state(state)
        assert s.key and "key" not in s.public()
        assert s.users == 2 and s.last_ok and not s.last_error

    def test_a_used_code_does_not_pair_twice(self, central, state, tmp_path):
        pair(central.url, central.code, "a", state_path=state)
        with pytest.raises(LinkError, match="Unknown or expired"):
            pair(central.url, "AAAA-BBBB", "b",
                 state_path=tmp_path / "other.json")
        assert not (tmp_path / "other.json").exists()

    def test_no_central_no_pairing_and_nothing_saved(self, state):
        with pytest.raises(LinkError, match="no answer"):
            pair("http://127.0.0.1:9", "AAAA-BBBB", "x", state_path=state,
                 timeout=1)
        assert not state.exists()


class TestSync:
    def test_unchanged_is_a_304_and_touches_nothing(self, central, linked, state):
        before = dict(linked.users)
        res = sync(state, linked)
        assert res.ok and not res.changed
        assert central.hits[-1] == 304 and linked.users == before

    def test_a_change_in_the_central_arrives(self, central, linked, state):
        central.users.append({"username": "luis",
                              "password_hash": "scrypt:1:1$c$l",
                              "role": "operator"})
        central.users = [u for u in central.users if u["username"] != "marta"]
        res = sync(state, linked)
        assert res.ok and res.changed and set(linked.users) == {"conter", "luis"}

    def test_without_the_central_the_copy_stays(self, central, linked, state):
        before = dict(linked.users)
        s = load_state(state)
        s.central_url = "http://127.0.0.1:9"
        from central_server_app_contract.link.client import save_state
        save_state(state, s)
        res = sync(state, linked, timeout=1)
        assert not res.ok and "no answer" in res.error
        assert linked.users == before and linked.managed_by
        assert load_state(state).last_error

    def test_a_wrong_clock_is_corrected_once(self, central, linked, state):
        central.clock = 3600
        res = sync(state, linked)
        assert res.ok
        assert abs(load_state(state).time_offset - 3600) <= 2

    def test_a_list_that_does_not_fit_is_not_applied(self, central, linked, state):
        central.users.append({"username": "x", "password_hash": "scrypt:1:1$d$x",
                              "role": "jefe"})
        before = dict(linked.users)
        res = sync(state, linked)
        assert not res.ok and "do not fit" in res.error
        assert linked.users == before

    def test_a_store_that_lost_its_copy_gets_it_all(self, central, linked, state):
        linked.managed_by = None   # database replaced, or unlinked by hand
        res = sync(state, linked)
        assert res.ok and res.changed and central.hits[-1] == 200


class TestWhatIsNeverApplied:
    def test_a_tampered_list(self, central, linked, state):
        central.users.append({"username": "intruso",
                              "password_hash": "scrypt:1:1$e$i",
                              "role": "operator"})
        central.tamper = lambda b: b.replace(b'"operator"', b'"admin"')
        res = sync(state, linked)
        assert not res.ok and "not signed" in res.error
        assert "intruso" not in linked.users

    def test_an_old_answer_replayed(self, central, linked, state):
        """Recorded while marta existed, sent after she was removed: the
        signature covers the request's nonce, so it no longer fits."""
        s = load_state(state)
        nonce = "0" * 32
        old_users = P.canonical_users(central.users)
        version = P.users_version(old_users)
        body = json.dumps({"version": version, "central": "PAMPLONA",
                           "users": old_users}).encode()
        old = (200, {"ETag": P.etag(version),
                     P.H_SIGNATURE: P.sign_response(s.key, nonce, 200,
                                                    P.etag(version), body)},
               body)
        central.users = [u for u in central.users if u["username"] != "marta"]
        linked.managed_by = None
        central.replay = old
        res = sync(state, linked)
        assert not res.ok and "not signed" in res.error

    def test_a_station_the_central_forgot(self, central, linked, state):
        central.clients.clear()
        res = sync(state, linked)
        assert not res.ok and "refuses this station" in res.error
        assert linked.managed_by  # still the last copy


class TestUnlink:
    def test_the_copy_becomes_local_and_the_central_hears(self, central, linked, state):
        assert unlink(state, linked) is True
        assert linked.managed_by is None and set(linked.users) == {"conter", "marta"}
        assert not state.exists() and not central.clients

    def test_works_without_the_central(self, linked, state):
        s = load_state(state)
        s.central_url = "http://127.0.0.1:9"
        from central_server_app_contract.link.client import save_state
        save_state(state, s)
        assert unlink(state, linked, timeout=1) is False
        assert linked.managed_by is None and not state.exists()


class TestLinkSync:
    def test_retries_soon_after_a_failure_then_settles(self, central, linked, state):
        results = []
        s = load_state(state)
        good = s.central_url
        s.central_url = "http://127.0.0.1:9"
        from central_server_app_contract.link.client import save_state
        save_state(state, s)
        syncer = LinkSync(state, linked, interval=3600, retry=0.3,
                          on_result=results.append)
        syncer.retry = 0.3
        syncer.start()
        try:
            deadline = time.time() + 5
            while len(results) < 2 and time.time() < deadline:
                time.sleep(0.05)
            assert len(results) >= 2 and not results[0].ok
            s = load_state(state)
            s.central_url = good
            save_state(state, s)
            deadline = time.time() + 5
            while not (results and results[-1].ok) and time.time() < deadline:
                time.sleep(0.05)
            assert results[-1].ok
        finally:
            syncer.stop()

    def test_does_nothing_while_unlinked(self, state):
        results = []
        syncer = LinkSync(state, FakeStore(), interval=3600,
                          on_result=results.append).start()
        time.sleep(0.3)
        syncer.stop()
        assert results == []


class TestBlueprint:
    @pytest.fixture
    def app(self, central, state):
        from central_server_app_contract.link import install_central_link

        store = FakeStore()
        app = Flask(__name__)
        app.secret_key = "t"
        syncer = install_central_link(app, store, state, start=False)
        app.store, app.syncer = store, syncer
        return app

    def _admin(self, app):
        c = app.test_client()
        with c.session_transaction() as s:
            s["is_admin"] = True
        return c

    def test_admins_only(self, app):
        c = app.test_client()
        assert c.get("/api/central-link/").status_code == 403
        with c.session_transaction() as s:
            s["is_admin"] = True
            s["is_guest"] = True
        assert c.get("/api/central-link/").status_code == 403

    def test_pair_status_sync_unlink(self, app, central):
        c = self._admin(app)
        assert c.get("/api/central-link/").get_json()["linked"] is False
        r = c.post("/api/central-link/pair",
                   json={"url": central.url, "code": central.code, "name": "B"})
        body = r.get_json()
        assert r.status_code == 200 and body["sync"]["ok"], body
        assert body["linked"] and "key" not in body
        assert body["managed_by"] == "Central PAMPLONA"
        assert c.post("/api/central-link/pair", json={}).status_code == 409
        assert c.post("/api/central-link/sync").get_json()["sync"]["ok"]
        body = c.post("/api/central-link/unlink").get_json()
        assert body["linked"] is False and body["central_told"] is True
        assert app.store.managed_by is None

    def test_a_bad_code_is_a_400_with_the_reason(self, app, central):
        c = self._admin(app)
        r = c.post("/api/central-link/pair",
                   json={"url": central.url, "code": "ZZZZ-ZZZZ", "name": "B"})
        assert r.status_code == 400 and "expired" in r.get_json()["error"]
