import hmac

from fastapi import HTTPException, Security
from fastapi.security import APIKeyHeader

from app.core.settings import settings


api_key_scheme = APIKeyHeader(name="x-token", auto_error=False, description="管理员令牌")


def _same(a: str | None, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def is_admin_token(tok: str | None) -> bool:
    """管理员令牌原文本身（签发设备钥匙只认它）。"""
    return _same(tok, settings.admin_token)


def is_full_token(tok: str | None) -> bool:
    """完整权限（不受隐私模式限制）：管理员令牌，或一把没吊销的设备钥匙（见 app.core.device_keys）。"""
    if is_admin_token(tok):
        return True
    if not (tok and settings.admin_token and settings.guest_token):  # 隐私模式没开时设备钥匙不生效
        return False
    from app.core import device_keys
    return device_keys.find(tok) is not None


def is_guest_token(tok: str | None) -> bool:
    """访客令牌：权限同管理员，但隐私模式里隐藏的模块对它 404（由 app.core.privacy 的网关拦）。"""
    return _same(tok, settings.guest_token)


def require_admin_token(api_key: str | None = Security(api_key_scheme)) -> str:
    """简单的 Header 校验，保护后台接口。访客令牌也算 —— 隐藏模块在更外层的网关就被拦掉了。"""

    if not settings.admin_token:
        raise HTTPException(status_code=500, detail="管理员令牌未配置")
    if not (is_full_token(api_key) or is_guest_token(api_key)):
        raise HTTPException(status_code=401, detail="invalid admin token")
    return api_key


def require_full_token(api_key: str | None = Security(api_key_scheme)) -> str:
    """只认完整权限（管理员令牌或设备钥匙）：隐私模式的配置、解锁。"""

    if not settings.admin_token:
        raise HTTPException(status_code=500, detail="管理员令牌未配置")
    if not is_full_token(api_key):
        raise HTTPException(status_code=401, detail="需要管理员令牌")
    return api_key


def require_app_token(api_key: str | None = Security(api_key_scheme)) -> str:
    """手机 App 也能调的接口：管理员令牌（含访客令牌）或 App 令牌（`app_token`）都行。

    App 令牌只开给挂了这个依赖的路由，丢了手机换一个就行，不用动管理员令牌。
    这些路由经一个不挂 Cloudflare Access 的子域名暴露给 App（cloudflared 按路径放行），
    所以令牌是唯一的门：要足够长、随机。
    """

    if not settings.admin_token:
        raise HTTPException(status_code=500, detail="管理员令牌未配置")
    if not (is_full_token(api_key) or is_guest_token(api_key) or _same(api_key, settings.app_token)):
        raise HTTPException(status_code=401, detail="invalid token")
    return api_key


def require_admin_only(api_key: str | None = Security(api_key_scheme)) -> str:
    """只认管理员令牌原文：签发设备钥匙。用设备钥匙再签一把，丢一台设备就等于丢了全部。"""

    if not settings.admin_token:
        raise HTTPException(status_code=500, detail="管理员令牌未配置")
    if not is_admin_token(api_key):
        raise HTTPException(status_code=401, detail="需要管理员令牌")
    return api_key
