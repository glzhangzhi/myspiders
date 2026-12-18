"""管理员令牌与 App 令牌：App 令牌只对挂了 require_app_token 的路由有效。"""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core import security
from app.core.settings import settings


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "admin_token", "ADMIN")
    monkeypatch.setattr(settings, "app_token", "APP")
    app = FastAPI()
    app.get("/admin", dependencies=[Depends(security.require_admin_token)])(lambda: "ok")
    app.get("/app", dependencies=[Depends(security.require_app_token)])(lambda: "ok")
    return TestClient(app)


def code(c, path, tok=None):
    return c.get(path, headers={"x-token": tok} if tok else {}).status_code


def test_admin_route_rejects_app_token(client):
    assert code(client, "/admin", "ADMIN") == 200
    assert code(client, "/admin", "APP") == 401
    assert code(client, "/admin") == 401


def test_app_route_accepts_both(client):
    assert code(client, "/app", "ADMIN") == 200
    assert code(client, "/app", "APP") == 200
    assert code(client, "/app", "nope") == 401
    assert code(client, "/app") == 401


def test_empty_app_token_never_matches(client, monkeypatch):
    monkeypatch.setattr(settings, "app_token", "")
    assert code(client, "/app", "") == 401
    assert code(client, "/app", "ADMIN") == 200
