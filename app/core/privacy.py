"""隐私模式：在访客令牌面前，选定的模块整个不存在。

为什么是「访客令牌常驻、管理员令牌临时」而不是反过来：设备上常驻的那把钥匙决定了
「忘了切换」时的后果。常驻的是访客令牌，忘了锁也只是看不到；临时解锁的完整令牌存在
sessionStorage（关标签页即失效），前端 30 分钟无操作自动上锁。
不想每次输令牌：设备上另存一把设备钥匙，连点 Logo 10 下就拿它临时解锁，规则同上。

判定（`role()`）：
  - x-token / Bearer 是管理员令牌或设备钥匙（`app.core.device_keys`）→ full；
  - x-token 是 App 令牌 → app（只对 require_app_token 路由有效，不受隐私模式影响）；
  - 带了别的 x-token / Bearer（访客令牌、乱填的）→ guest；
  - 什么凭据都没带：有有效的解锁 cookie → full，否则 guest。
    <img>、<audio>、iframe 里的旧页面、EventSource 带不了请求头，靠这个 cookie。
    cookie 只是 HMAC 过的过期时间，不含令牌；前端锁定时删掉它。

对 guest，隐藏模块的路由前缀（API、旧页面）一律 404 —— GET 也是，连「有这个东西」都不承认；
`/docs`、`/openapi.json` 列着所有路由，有隐藏模块时也 404。需要按条过滤的列表
（导航、爬虫列表、健康页的存储）读 `hidden_for(request)` 自己过滤。

隐藏清单只存在 Mongo（`privacy_config`），只有完整令牌能读写：公开仓库里只有机制。
没配 `guest_token` 时整个机制关闭，行为与以前一致。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from typing import Iterable, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Security
from pydantic import BaseModel

from app.core.logging import get_logger
from app.core.module import Module
from app.core import device_keys
from app.core.security import (_same, api_key_scheme, is_full_token, is_guest_token, require_admin_only,
                               require_full_token)
from app.core.settings import settings

logger = get_logger("PRIVACY")

COOKIE = "msp_unlock"
COOKIE_TTL = 10 * 60          # 前端每 4 分钟续一次；关了标签页（来不及删）最多残留这么久
ALWAYS_VISIBLE = {"system"}   # 核心：令牌、爬虫管理、健康页都在这里，不许隐藏
CACHE_TTL = 30.0
DOC_PATHS = ("/docs", "/redoc", "/openapi.json")

# ── 隐藏清单（Mongo + 进程内缓存）──

_cache: dict = {"at": 0.0, "hidden": None}


def _coll():
    from app.clients.mongo import get_collection
    return get_collection("privacy_config")


def _load_hidden() -> frozenset[str]:
    doc = _coll().find_one({"_id": "hidden"}) or {}
    return frozenset(str(x) for x in doc.get("modules", []))


def _fail_closed(mods: Iterable[Module]) -> frozenset[str]:
    """读不到清单时宁可多藏：除核心外全藏。"""
    return frozenset(m.id for m in mods if m.id not in ALWAYS_VISIBLE)


def hidden_modules(mods: Optional[Iterable[Module]] = None) -> frozenset[str]:
    now = time.monotonic()
    if _cache["hidden"] is not None and now - _cache["at"] < CACHE_TTL:
        return _cache["hidden"]
    try:
        h = _load_hidden()
    except Exception as e:  # noqa: BLE001
        logger.warning("读隐私清单失败：%s", e)
        if _cache["hidden"] is not None:
            return _cache["hidden"]
        if mods is None:
            from app.core.registry import modules
            mods = modules()
        return _fail_closed(mods)
    _cache.update(at=now, hidden=h)
    return h


def set_hidden(ids: Iterable[str]) -> frozenset[str]:
    h = frozenset(ids) - ALWAYS_VISIBLE
    _coll().update_one({"_id": "hidden"}, {"$set": {"modules": sorted(h)}}, upsert=True)
    _cache.update(at=time.monotonic(), hidden=h)
    return h


def enabled() -> bool:
    return bool(settings.guest_token and settings.admin_token)


# ── 解锁 cookie ──


def _sig(exp: int) -> str:
    return hmac.new(settings.admin_token.encode(), f"unlock:{exp}".encode(), hashlib.sha256).hexdigest()


def make_cookie(now: Optional[float] = None) -> str:
    exp = int((now or time.time()) + COOKIE_TTL)
    return f"{exp}.{_sig(exp)}"


def cookie_ok(value: str | None, now: Optional[float] = None) -> bool:
    if not value or not settings.admin_token:
        return False
    exp_s, _, sig = value.partition(".")
    if not exp_s.isdigit() or int(exp_s) < (now or time.time()):
        return False
    return hmac.compare_digest(sig, _sig(int(exp_s)))


def _cookies(raw: str) -> dict[str, str]:
    out = {}
    for part in raw.split(";"):
        k, _, v = part.strip().partition("=")
        if k:
            out[k] = v
    return out


def role(headers: dict[str, str]) -> str:
    """headers：小写键。返回 full / app / guest。"""
    xt = headers.get("x-token")
    auth = headers.get("authorization", "")
    bearer = auth[7:].strip() if auth.startswith("Bearer ") else None
    if is_full_token(xt) or is_full_token(bearer):
        return "full"
    if xt and _same(xt, settings.app_token):
        return "app"
    if xt or bearer:
        return "guest"
    return "full" if cookie_ok(_cookies(headers.get("cookie", "")).get(COOKIE)) else "guest"


# ── 路由前缀 → 模块 ──


def _prefix(path: str) -> str:
    parts = path.split("/")
    # /api/av/list → /api/av；/legacy/av → /legacy/av；/hook/personio/x → /hook/personio
    return "/".join(parts[:3])


def build_prefix_map(mods: Iterable[Module]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for m in mods:
        for r in m.routers:
            for rt in r.routes:
                p = getattr(rt, "path", "")
                if p:
                    out.setdefault(_prefix(p), set()).add(m.id)
        for lp in m.legacy_pages:
            out.setdefault(lp.url, set()).add(m.id)
    return out


def hidden_for(request: Request) -> frozenset[str]:
    """本次请求看不到的模块（完整令牌 / 未启用 → 空集）。由 PrivacyGate 写进 scope。"""
    return request.scope.get("state", {}).get("privacy_hidden", frozenset())


class PrivacyGate:
    """纯 ASGI 中间件（不用 BaseHTTPMiddleware：它会缓冲 SSE、搅乱后台任务）。"""

    def __init__(self, app, mods: list[Module]):
        self.app = app
        self.mods = mods
        self.prefixes = build_prefix_map(mods)
        self.exempt = tuple(p for m in mods for p in m.privacy_exempt)

    def blocked(self, path: str, hidden: frozenset[str]) -> bool:
        if path.startswith(self.exempt) if self.exempt else False:
            return False
        if path in DOC_PATHS or path.startswith("/docs/"):
            return True
        owners = self.prefixes.get(_prefix(path))
        return bool(owners and owners & hidden)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not enabled():
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        hidden: frozenset[str] = frozenset()
        # 设备钥匙要查库（有缓存）：缓存过期那次别卡住事件循环
        if device_keys.PREFIX in headers.get("x-token", "") + headers.get("authorization", ""):
            r = await asyncio.to_thread(role, headers)
        else:
            r = role(headers)
        if r == "guest":
            hidden = await asyncio.to_thread(hidden_modules, self.mods)
            if hidden and self.blocked(scope.get("path", ""), hidden):
                body = json.dumps({"detail": "Not Found"}).encode()
                await send({"type": "http.response.start", "status": 404,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode()),
                                        (b"cache-control", b"no-store")]})
                await send({"type": "http.response.body", "body": body})
                return
        scope.setdefault("state", {})["privacy_hidden"] = hidden
        return await self.app(scope, receive, send)


# ── 过滤助手（给系统页 / 爬虫列表用）──


def hidden_job_ids(hidden: frozenset[str]) -> set[str]:
    if not hidden:
        return set()
    from app.core.registry import modules
    return {j.spider_id for m in modules() if m.id in hidden for j in (m.jobs() if m.jobs else ())}


def hidden_backup_names(hidden: frozenset[str]) -> set[str]:
    if not hidden:
        return set()
    from app.core.registry import modules
    return {name for m in modules() if m.id in hidden for name in m.backup_dirs}


# ── 接口 ──

router = APIRouter(prefix="/api/privacy", tags=["system"])


class HiddenIn(BaseModel):
    hidden: list[str]


def _secure(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


@router.get("/whoami", summary="这个令牌是哪一种（前端令牌对话框据此决定存哪儿）")
def whoami(api_key: str | None = Security(api_key_scheme)):
    full = is_full_token(api_key)
    # 访客拿到的答案与「隐私模式没开」一模一样：不暴露有没有东西藏着
    return {"valid": full or is_guest_token(api_key), "full": full, "privacy": enabled() if full else False}


@router.get("", summary="隐私模式配置（只认管理员令牌）", dependencies=[Depends(require_full_token)])
def get_config():
    from app.core.registry import modules
    h = hidden_modules()
    return {
        "enabled": enabled(),
        "hidden": sorted(h),
        "modules": [{"id": m.id, "title": m.title, "private": m.private, "locked": m.id in ALWAYS_VISIBLE}
                    for m in sorted(modules(), key=lambda m: (not m.private, m.title))],
    }


@router.put("", summary="保存隐藏模块清单（只认管理员令牌）", dependencies=[Depends(require_full_token)])
def put_config(body: HiddenIn):
    from app.core.registry import modules
    known = {m.id for m in modules()}
    unknown = set(body.hidden) - known
    if unknown:
        raise HTTPException(422, f"没有这些模块：{', '.join(sorted(unknown))}")
    return {"hidden": sorted(set_hidden(body.hidden))}


@router.get("/guest-token", summary="取访客令牌（迁移旧设备用；只认管理员令牌）",
            dependencies=[Depends(require_full_token)])
def guest_token():
    # 例外地回显令牌：完整令牌的持有者本来就有全部权限，访客令牌是它的真子集。
    # 前端拿它替换掉 localStorage 里的完整令牌，老设备不用再手输一遍。
    if not enabled():
        raise HTTPException(404, "没配置访客令牌")
    return {"token": settings.guest_token}


@router.post("/unlock", summary="发解锁 cookie（<img>/<audio>/iframe 带不了请求头）",
             dependencies=[Depends(require_full_token)])
def unlock(request: Request, response: Response, api_key: str | None = Security(api_key_scheme)):
    device_keys.touch(api_key)
    response.set_cookie(COOKIE, make_cookie(), max_age=COOKIE_TTL, httponly=True, samesite="strict",
                        secure=_secure(request), path="/")
    return {"ok": True, "ttl": COOKIE_TTL}


@router.post("/lock", summary="删解锁 cookie（关页面时 sendBeacon，不要求令牌）")
def lock(request: Request, response: Response):
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict", secure=_secure(request))
    return {"ok": True}


# ── 设备钥匙 ──


class DeviceIn(BaseModel):
    label: str = ""


@router.post("/devices", summary="给这台设备发一把钥匙（之后连点 Logo 解锁；只认管理员令牌原文）",
             dependencies=[Depends(require_admin_only)])
def issue_device(body: DeviceIn):
    # 例外地回显：钥匙是新生成的，原文只在这一次出现，库里只存哈希
    if not enabled():
        raise HTTPException(404, "没配置访客令牌")
    key, rec = device_keys.issue(body.label)
    return {"key": key, "device": device_keys.public_view(rec)}


@router.get("/devices", summary="已记住的设备", dependencies=[Depends(require_full_token)])
def list_devices(request: Request, api_key: str | None = Security(api_key_scheme)):
    # 用管理员令牌解锁时 x-token 不是钥匙：前端另用 x-device-key 头告诉我本设备是哪把
    cur = device_keys.find(api_key) or device_keys.find(request.headers.get("x-device-key"))
    return {"devices": [device_keys.public_view(d) for d in device_keys.devices()],
            "current": cur["id"] if cur else None}


@router.delete("/devices/{device_id}", summary="吊销一台设备的钥匙", dependencies=[Depends(require_full_token)])
def revoke_device(device_id: str):
    if not device_keys.revoke(device_id):
        raise HTTPException(404, "没有这台设备")
    return {"ok": True}
