"""设备钥匙：输过一次管理员令牌的设备，之后不用再输就能临时解锁隐私模式。

流程：在某台设备上用管理员令牌解锁时，前端顺手要一把设备钥匙存进 localStorage；以后在这台设备上
连点侧边栏 Logo 10 下，前端把钥匙放进 sessionStorage，走的就是原来那套临时解锁（30 分钟无操作上锁、
关标签页即失效）。钥匙权限等同管理员令牌，只有「再发一把钥匙」必须用真正的管理员令牌。

真正的门是 Cloudflare Access（只放行机主邮箱）；隐私模式防的是「有人在看 / 借用我的设备」，
所以手势是公开的也无妨。钥匙按设备分开发、可在工具箱逐个吊销，管理员令牌原文不落在设备上。

库里只存 sha256（`privacy_config` 的 `_id: "devices"`），原文只在签发那一次的响应里出现。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from datetime import datetime, timezone
from typing import Optional

from app.core.logging import get_logger

logger = get_logger("PRIVACY")

PREFIX = "dk_"
CACHE_TTL = 30.0
TOUCH_EVERY = 3600  # last_used 最多每小时写一次库

_cache: dict = {"at": 0.0, "devices": None}


def _coll():
    from app.clients.mongo import get_collection
    return get_collection("privacy_config")


def _load() -> list[dict]:
    doc = _coll().find_one({"_id": "devices"}) or {}
    return list(doc.get("devices", []))


def _save(devices: list[dict]) -> None:
    _coll().update_one({"_id": "devices"}, {"$set": {"devices": devices}}, upsert=True)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def devices() -> list[dict]:
    now = time.monotonic()
    if _cache["devices"] is not None and now - _cache["at"] < CACHE_TTL:
        return _cache["devices"]
    try:
        d = _load()
    except Exception as e:  # noqa: BLE001
        logger.warning("读设备钥匙失败：%s", e)
        # 读不到时宁可不认：沿用上次的缓存，没有就当一把都没有（还能输管理员令牌）
        return _cache["devices"] or []
    _cache.update(at=now, devices=d)
    return d


def _set(d: list[dict]) -> None:
    _save(d)
    _cache.update(at=time.monotonic(), devices=d)


def find(key: Optional[str]) -> Optional[dict]:
    if not key or not key.startswith(PREFIX):
        return None
    h = _hash(key)
    for d in devices():
        if hmac.compare_digest(d.get("hash", ""), h):
            return d
    return None


def issue(label: str) -> tuple[str, dict]:
    """签发一把新钥匙，返回（原文, 记录）。原文只在这里出现一次。"""
    key = PREFIX + secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc).isoformat()
    rec = {"id": secrets.token_hex(6), "hash": _hash(key), "label": (label or "未命名设备").strip()[:60],
           "created_at": now, "last_used_at": now}
    _set([*_load(), rec])
    return key, rec


def revoke(device_id: str) -> bool:
    d = _load()
    keep = [x for x in d if x.get("id") != device_id]
    if len(keep) == len(d):
        return False
    _set(keep)
    return True


def touch(key: Optional[str]) -> None:
    """记一下「最近用过」（解锁 cookie 续期时调；节流，免得每 4 分钟写一次库）。"""
    rec = find(key)
    if not rec:
        return
    try:
        last = datetime.fromisoformat(rec.get("last_used_at", ""))
    except ValueError:
        last = None
    now = datetime.now(timezone.utc)
    if last and (now - last).total_seconds() < TOUCH_EVERY:
        return
    try:
        _set([{**x, "last_used_at": now.isoformat()} if x.get("id") == rec["id"] else x for x in _load()])
    except Exception as e:  # noqa: BLE001
        logger.warning("更新设备钥匙使用时间失败：%s", e)


def public_view(rec: dict) -> dict:
    return {k: rec.get(k) for k in ("id", "label", "created_at", "last_used_at")}
