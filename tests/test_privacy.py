"""隐私模式：访客令牌面前，隐藏模块的接口、旧页面、导航条目、任务都不存在。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import privacy
from app.core.settings import settings


@pytest.fixture
def client(monkeypatch):
    from app.main import app

    monkeypatch.setattr(settings, "admin_token", "ADMIN")
    monkeypatch.setattr(settings, "guest_token", "GUEST")
    monkeypatch.setattr(settings, "app_token", "APP")
    monkeypatch.setattr(privacy, "_load_hidden", lambda: frozenset({"recipe"}))
    monkeypatch.setattr(privacy, "_cache", {"at": 0.0, "hidden": None})
    return TestClient(app)


def nav_ids(c, **kw):
    r = c.get("/api/modules", **kw)
    assert r.status_code == 200
    return {m["id"] for m in r.json()["modules"]}


def test_guest_does_not_see_hidden_module(client):
    assert "recipe" in nav_ids(client, headers={"x-token": "ADMIN"})
    assert "recipe" not in nav_ids(client, headers={"x-token": "GUEST"})
    assert "recipe" not in nav_ids(client)  # 没带令牌也按访客算
    assert "system" in nav_ids(client, headers={"x-token": "GUEST"})


def test_hidden_api_and_legacy_page_404_even_for_get(client):
    for path in ("/api/recipes", "/api/recipes/anything", "/legacy/recipe"):
        assert client.get(path, headers={"x-token": "GUEST"}).status_code == 404, path
        assert client.get(path).status_code == 404, path
        assert client.post(path, headers={"x-token": "GUEST"}).status_code == 404, path
    assert client.get("/legacy/recipe", headers={"x-token": "ADMIN"}).status_code == 200


def test_docs_hidden_from_guest_when_something_is_hidden(client):
    assert client.get("/openapi.json", headers={"x-token": "GUEST"}).status_code == 404
    assert client.get("/openapi.json", headers={"x-token": "ADMIN"}).status_code == 200


def test_guest_token_has_admin_power_elsewhere(client):
    assert client.get("/api/verify-token", headers={"x-token": "GUEST"}).status_code == 200
    assert client.get("/api/privacy", headers={"x-token": "GUEST"}).status_code == 401
    assert client.get("/api/privacy/guest-token", headers={"x-token": "GUEST"}).status_code == 401
    # dsh 等于服务器 shell：访客令牌拿到它就绕过了隐私模式
    assert client.get("/api/system/dsh-url", headers={"x-token": "GUEST"}).status_code == 401


def test_whoami(client):
    w = lambda t: client.get("/api/privacy/whoami", headers={"x-token": t}).json()  # noqa: E731
    assert w("ADMIN") == {"valid": True, "full": True, "privacy": True}
    assert w("GUEST") == {"valid": True, "full": False, "privacy": False}
    assert w("nope") == {"valid": False, "full": False, "privacy": False}


def test_unlock_cookie_makes_header_less_requests_full(client):
    r = client.post("/api/privacy/unlock", headers={"x-token": "ADMIN"})
    assert r.status_code == 200 and privacy.COOKIE in r.cookies
    assert client.get("/legacy/recipe").status_code == 200       # iframe / <img> 场景
    # 显式带了访客令牌时以令牌为准，cookie 不提权
    assert client.get("/legacy/recipe", headers={"x-token": "GUEST"}).status_code == 404
    client.post("/api/privacy/lock")
    assert client.get("/legacy/recipe").status_code == 404


def test_cookie_signature_and_expiry(monkeypatch):
    monkeypatch.setattr(settings, "admin_token", "ADMIN")
    v = privacy.make_cookie(now=1000)
    assert privacy.cookie_ok(v, now=1001)
    assert not privacy.cookie_ok(v, now=1000 + privacy.COOKIE_TTL + 1)
    exp, _, sig = v.partition(".")
    assert not privacy.cookie_ok(f"{int(exp) + 9999}.{sig}", now=1001)  # 改过期时间 → 签名不对
    monkeypatch.setattr(settings, "admin_token", "OTHER")
    assert not privacy.cookie_ok(v, now=1001)  # 换了管理员令牌，旧 cookie 全失效


def test_disabled_without_guest_token(client, monkeypatch):
    monkeypatch.setattr(settings, "guest_token", "")
    assert client.get("/legacy/recipe").status_code == 200
    assert "recipe" in nav_ids(client)


def test_app_token_unaffected(client, monkeypatch):
    monkeypatch.setattr(privacy, "_load_hidden", lambda: frozenset({"todo"}))
    monkeypatch.setattr(privacy, "_cache", {"at": 0.0, "hidden": None})
    # App 令牌不是访客：隐私模式不拦它（手机 App 照常用）
    assert privacy.role({"x-token": "APP"}) == "app"
    gate_404 = client.get("/api/todo/whatever", headers={"x-token": "GUEST"})
    assert gate_404.status_code == 404 and gate_404.json() == {"detail": "Not Found"}
    assert client.get("/api/todo/whatever", headers={"x-token": "APP", "cache-control": "x"}).headers.get(
        "cache-control") != "no-store"  # 网关没拦（拦的话带 no-store）


def test_load_failure_fails_closed(client, monkeypatch):
    def boom():
        raise RuntimeError("mongo down")
    monkeypatch.setattr(privacy, "_load_hidden", boom)
    monkeypatch.setattr(privacy, "_cache", {"at": 0.0, "hidden": None})
    ids = {i for i in nav_ids(client, headers={"x-token": "GUEST"})}
    assert ids == {"system"}  # 读不到清单 → 除核心外全藏


def test_exempt_paths_pass(monkeypatch):
    from app.core.module import Module
    from fastapi import APIRouter

    r = APIRouter(prefix="/api/x")
    r.get("/agent/pull")(lambda: "ok")
    r.get("/list")(lambda: "ok")
    mod = Module(id="x", title="X", routers=[r], privacy_exempt=["/api/x/agent"])
    gate = privacy.PrivacyGate(None, [mod])
    assert not gate.blocked("/api/x/agent/pull", frozenset({"x"}))
    assert gate.blocked("/api/x/list", frozenset({"x"}))
    assert not gate.blocked("/api/x/list", frozenset({"y"}))
    assert not gate.blocked("/api/other", frozenset({"x"}))


def test_role():
    settings_backup = (settings.admin_token, settings.guest_token, settings.app_token)
    try:
        settings.admin_token, settings.guest_token, settings.app_token = "ADMIN", "GUEST", "APP"
        assert privacy.role({"x-token": "ADMIN"}) == "full"
        assert privacy.role({"authorization": "Bearer ADMIN"}) == "full"
        assert privacy.role({"x-token": "APP"}) == "app"
        assert privacy.role({"x-token": "GUEST"}) == "guest"
        assert privacy.role({"x-token": "junk"}) == "guest"
        assert privacy.role({}) == "guest"
        assert privacy.role({"cookie": f"a=b; {privacy.COOKIE}={privacy.make_cookie()}"}) == "full"
    finally:
        settings.admin_token, settings.guest_token, settings.app_token = settings_backup


# ── 设备钥匙（连点 Logo 解锁）──


@pytest.fixture
def devices(monkeypatch):
    """把设备钥匙的存储换成内存列表。"""
    from app.core import device_keys

    store: list[dict] = []
    monkeypatch.setattr(device_keys, "_load", lambda: list(store))
    monkeypatch.setattr(device_keys, "_save", lambda d: store.__setitem__(slice(None), d))
    monkeypatch.setattr(device_keys, "_cache", {"at": 0.0, "devices": None})
    return store


def test_device_key_unlocks_like_admin(client, devices):
    r = client.post("/api/privacy/devices", headers={"x-token": "ADMIN"}, json={"label": "iPhone · Safari"})
    assert r.status_code == 200
    key = r.json()["key"]
    assert key.startswith("dk_") and devices[0]["hash"] != key  # 库里只存哈希
    assert "hash" not in r.json()["device"]
    h = {"x-token": key}
    assert client.get("/legacy/recipe", headers=h).status_code == 200
    assert "recipe" in nav_ids(client, headers=h)
    assert client.get("/api/privacy/whoami", headers=h).json() == {"valid": True, "full": True, "privacy": True}
    assert client.post("/api/privacy/unlock", headers=h).status_code == 200
    lst = client.get("/api/privacy/devices", headers=h).json()
    assert lst["current"] == devices[0]["id"] and "hash" not in lst["devices"][0]


def test_device_key_cannot_issue_more_keys(client, devices):
    key = client.post("/api/privacy/devices", headers={"x-token": "ADMIN"}, json={}).json()["key"]
    assert client.post("/api/privacy/devices", headers={"x-token": key}, json={}).status_code == 401
    assert client.post("/api/privacy/devices", headers={"x-token": "GUEST"}, json={}).status_code == 401


def test_revoked_device_key_is_guest(client, devices):
    key = client.post("/api/privacy/devices", headers={"x-token": "ADMIN"}, json={}).json()["key"]
    did = devices[0]["id"]
    assert client.delete(f"/api/privacy/devices/{did}", headers={"x-token": "GUEST"}).status_code == 401
    assert client.delete(f"/api/privacy/devices/{did}", headers={"x-token": "ADMIN"}).status_code == 200
    assert client.get("/legacy/recipe", headers={"x-token": key}).status_code == 404
    assert client.post("/api/privacy/unlock", headers={"x-token": key}).status_code == 401
    assert client.delete(f"/api/privacy/devices/{did}", headers={"x-token": "ADMIN"}).status_code == 404


def test_device_key_inert_when_privacy_off(client, devices, monkeypatch):
    key = client.post("/api/privacy/devices", headers={"x-token": "ADMIN"}, json={}).json()["key"]
    monkeypatch.setattr(settings, "guest_token", "")
    assert client.get("/api/verify-token", headers={"x-token": key}).status_code == 401


def test_bogus_device_keys_rejected(client, devices):
    client.post("/api/privacy/devices", headers={"x-token": "ADMIN"}, json={})
    for k in ("dk_", "dk_nope", devices[0]["hash"]):
        assert client.get("/legacy/recipe", headers={"x-token": k}).status_code == 404, k


def test_device_list_marks_current_via_header(client, devices):
    key = client.post("/api/privacy/devices", headers={"x-token": "ADMIN"}, json={}).json()["key"]
    r = client.get("/api/privacy/devices", headers={"x-token": "ADMIN", "x-device-key": key}).json()
    assert r["current"] == devices[0]["id"]
    assert client.get("/api/privacy/devices", headers={"x-token": "ADMIN"}).json()["current"] is None
