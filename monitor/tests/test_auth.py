import re

import pytest

from app import auth
from app.auth import COOKIE_NAME, LoginLimiter, SessionSigner, check_credentials, hash_password, verify_password

from .conftest import PASSWORD


def test_password_hash_roundtrip():
    h = hash_password("a long enough password", n=2 ** 14)
    assert h.startswith("scrypt$16384$8$1$")
    assert verify_password("a long enough password", h)
    assert not verify_password("wrong", h)
    assert not verify_password("x", "garbage")


def test_login_success_sets_hardened_cookie(client):
    r = client.post("/login", json={"username": "alice", "password": PASSWORD})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(COOKIE_NAME + "=")
    lower = cookie.lower()
    assert "httponly" in lower and "secure" in lower and "samesite=strict" in lower
    assert "max-age=28800" in lower
    assert client.get("/api/me").json() == {"username": "alice"}


def test_login_wrong_password_and_unknown_user_same_error(client):
    a = client.post("/login", json={"username": "alice", "password": "nope-nope-nope"})
    b = client.post("/login", json={"username": "mallory", "password": "nope-nope-nope"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json() == {"error": "invalid_credentials"}


def test_unknown_user_costs_same_scrypt_work(monkeypatch):
    calls = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda p, h: calls.append(h) or real(p, h))
    stored = hash_password("right password here")
    assert not check_credentials(lambda u: None, "ghost", "whatever")
    assert not check_credentials(lambda u: stored, "alice", "whatever")
    assert check_credentials(lambda u: stored, "alice", "right password here")
    assert len(calls) == 3
    assert calls[0].split("$")[1:4] == stored.split("$")[1:4]


def test_lockout_after_five_failures(client, clock):
    for i in range(4):
        r = client.post("/login", json={"username": "alice", "password": f"bad-{i}-xxxxxx"})
        assert r.status_code == 401
    r = client.post("/login", json={"username": "alice", "password": "bad-5-xxxxxx"})
    assert r.status_code == 429
    assert r.json()["error"] == "locked"
    assert r.json()["retry_after"] == 300
    r = client.post("/login", json={"username": "alice", "password": PASSWORD})
    assert r.status_code == 429 and r.json()["error"] == "locked"
    clock.t += 301
    r = client.post("/login", json={"username": "alice", "password": PASSWORD})
    assert r.status_code == 200


def test_spoofed_forwarded_for_does_not_bypass_lockout(client):
    for i in range(5):
        client.post("/login", json={"username": "alice", "password": "bad-password-x"},
                    headers={"X-Forwarded-For": f"10.0.0.{i}"})
    r = client.post("/login", json={"username": "alice", "password": PASSWORD},
                    headers={"X-Forwarded-For": "10.9.9.9"})
    assert r.status_code == 429


def test_limiter_unit():
    t = [0.0]
    lim = LoginLimiter(5, 300, clock=lambda: t[0])
    for _ in range(4):
        assert lim.fail("1.2.3.4") == 0
    assert lim.fail("1.2.3.4") == 300
    assert lim.retry_after("1.2.3.4") == 300
    assert lim.retry_after("5.6.7.8") == 0
    t[0] = 301
    assert lim.retry_after("1.2.3.4") == 0


def test_login_requires_json(client):
    r = client.post("/login", data={"username": "alice", "password": PASSWORD})
    assert r.status_code == 415
    assert r.json() == {"error": "unsupported_media_type"}


def test_logout_clears_session(auth_client):
    assert auth_client.get("/api/me").status_code == 200
    r = auth_client.post("/logout")
    assert r.status_code == 200
    assert 'agri_session=""' in r.headers["set-cookie"] or "max-age=0" in r.headers["set-cookie"].lower()
    assert auth_client.get("/api/me").status_code == 401


def test_password_change_invalidates_sessions(auth_client, app):
    app.state.db.set_user("alice", hash_password("a brand new password!"))
    assert auth_client.get("/api/me").status_code == 401


def test_deleted_user_session_rejected(auth_client, app):
    app.state.db.delete_user("alice")
    assert auth_client.get("/api/me").status_code == 401


def test_session_expires_after_8_hours(auth_client, clock):
    clock.t += 8 * 3600 + 1
    assert auth_client.get("/api/me").status_code == 401


def test_tampered_cookie_rejected():
    s = SessionSigner("k" * 40, 3600)
    tok = s.sign("alice", "fp", now=1000)
    assert s.verify(tok, now=1001)["u"] == "alice"
    payload, sig = tok.split(".")
    assert s.verify(payload + "." + sig[:-2] + "AA", now=1001) is None
    assert s.verify(tok, now=1000 + 3601) is None
    assert SessionSigner("other" * 10, 3600).verify(tok, now=1001) is None


def test_logged_in_user_visiting_login_is_redirected(auth_client):
    r = auth_client.get("/login", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/"


def test_adduser_rejects_short_password(monkeypatch, tmp_path):
    import adduser
    monkeypatch.setenv("DB_PATH", str(tmp_path / "u.db"))
    answers = iter(["short", "short"])
    monkeypatch.setattr(adduser.getpass, "getpass", lambda prompt="": next(answers))
    assert adduser.main(["bob"]) == 2
    answers2 = iter(["long enough password", "long enough password"])
    monkeypatch.setattr(adduser.getpass, "getpass", lambda prompt="": next(answers2))
    assert adduser.main(["bob"]) == 0
    assert adduser.main(["--list"]) == 0


def test_username_pattern():
    assert re.match(auth.USERNAME_PATTERN, "alice")
    assert not re.match(auth.USERNAME_PATTERN, "<script>")
