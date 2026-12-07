"""视频号下载接口。整组需要 admin token。

全部写成同步 `def`：几乎每个接口都可能 ssh 到执行端（最长几十秒），
FastAPI 会把同步路由放进线程池；写成 async 再直接调就会卡住整个事件循环。

长任务（检测 / 筛选抓取 / 下载）立即返回，后台线程执行；前端轮询 `/status` 看进度。
同一车道已有任务 → 409；执行端离线 → 409 + `offline: true`（前端据此显示灰色而非报红）。
"""

from __future__ import annotations

import base64
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.security import require_admin_token
from app.core.settings import settings
from app.features.media.repo import get_media_repo
from app.features.media import agent_client as agent
from app.features.media import rules as R
from app.features.media import service as svc

router = APIRouter(prefix="/api/media", tags=["media"], dependencies=[Depends(require_admin_token)])

OFFLINE = {"offline": True, "msg": "执行端离线：开机并打开电脑微信的视频号后再试"}


def _doc(d: dict) -> dict:
    d = dict(d)
    d["_id"] = str(d["_id"])
    d["id"] = d["_id"]
    for k in ("media_url", "decode_key"):
        d.pop(k, None)
    return d


def _guard_online() -> None:
    if not agent.ping().get("online"):
        raise HTTPException(409, detail=OFFLINE)


@router.get("/status", summary="执行端在线状态 + 两条车道的当前运行 + 计数")
def status():
    return svc.status()


@router.post("/ping", summary="立刻重新探测执行端（不读缓存）")
def ping():
    return agent.ping(True)


# ── 作者 ─────────────────────────────────────────────────────────────────

class SourceIn(BaseModel):
    input: str = ""
    pick: Optional[dict] = None


class SourcePatch(BaseModel):
    pick_username: Optional[str] = None
    name: Optional[str] = None
    tags: Optional[List[str]] = None   # 整组替换


@router.get("/sources")
def list_sources():
    repo = get_media_repo()
    counts = repo.count_by_source()
    return {"items": [{**_doc(s), "counts": counts.get(s["_id"], {})} for s in repo.list_sources()]}


@router.post("/sources")
def add_source(body: SourceIn):
    try:
        return _doc(svc.add_source(body.input, body.pick))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.patch("/sources/{sid}")
def patch_source(sid: str, body: SourcePatch):
    repo = get_media_repo()
    src = repo.get_source(sid)
    if not src:
        raise HTTPException(404, "作者不存在")
    if body.pick_username:
        return _doc(svc.pick_candidate(sid, body.pick_username))
    fields: dict = {}
    if body.name is not None:
        fields["name"] = body.name.strip()
    if body.tags is not None:
        fields["tags"] = R.normalize_tags(body.tags)
    return _doc(repo.patch_source(sid, fields) or src)


@router.delete("/sources/{sid}", summary="删作者：待筛 / 待下载 / 失败的作品一起删，已下载和已忽略的记录保留")
def delete_source(sid: str):
    return get_media_repo().delete_source(sid)


@router.get("/wx/search", summary="搜视频号作者；keyword 为空 = 列出我关注的全部作者（需要视频号页面已连接）")
def wx_search(keyword: str = ""):
    _guard_online()
    try:
        return svc.search_wx(keyword)
    except agent.AgentOffline:
        raise HTTPException(409, detail=OFFLINE)


# ── 筛选作品 ──────────────────────────────────────────────────────────────

@router.post("/sources/{sid}/collect", summary="把这个作者的全部作品翻一遍，刷新互动数（后台跑）")
def collect(sid: str):
    if not get_media_repo().get_source(sid):
        raise HTTPException(404, "作者不存在")
    return _launch("collect", svc.collect, sid)


@router.get("/sources/{sid}/ranked", summary="这个作者还没表过态的作品，按「最值得下载」排序")
def ranked(sid: str, page: int = 1, size: int = 30):
    try:
        return svc.ranked(sid, page, size)
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get("/items/{iid}/preview", summary="作品的动图预览（base64 WebP；首次需执行端在线）")
def preview(iid: str):
    # 旧页面的 api() 靠 x-token 头鉴权，<img src> 带不上头 —— 所以回 base64 让前端拼 data: URL
    try:
        data = svc.preview(iid)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except agent.AgentOffline:
        raise HTTPException(409, detail=OFFLINE)
    except RuntimeError as e:
        raise HTTPException(502, str(e))
    return {"webp": base64.b64encode(data).decode("ascii")}


# ── 作品状态 ──────────────────────────────────────────────────────────────

class IdsIn(BaseModel):
    ids: List[str] = []


@router.get("/items")
def list_items(status: Optional[str] = None, source_id: Optional[str] = None,
               limit: int = 200, skip: int = 0):
    repo = get_media_repo()
    limit = max(1, min(limit, 1000))
    return {"items": [_doc(d) for d in repo.list_items(status, None, source_id, limit, skip)],
            "counts": repo.count_by_status()}


@router.post("/items/queue", summary="下载所选：待筛 / 已忽略 / 失败 / 已下载 → 待下载")
def queue_items(body: IdsIn):
    return {"n": get_media_repo().set_status(body.ids, R.PENDING,
                                             only_from=[R.NEW, R.IGNORED, R.FAILED, R.DONE])}


@router.post("/items/ignore", summary="忽略所选：以后的筛选里不再出现")
def ignore_items(body: IdsIn):
    return {"n": get_media_repo().set_status(body.ids, R.IGNORED, only_from=[R.NEW, R.PENDING, R.FAILED])}


@router.post("/items/unqueue", summary="移出队列 / 取消忽略：回到待筛")
def unqueue_items(body: IdsIn):
    return {"n": get_media_repo().set_status(body.ids, R.NEW, only_from=[R.PENDING, R.FAILED, R.IGNORED])}


@router.post("/items/clear", summary="清空待下载：全部回到待筛")
def clear_items():
    return {"n": get_media_repo().unqueue_all()}


@router.post("/items/requeue-failed")
def requeue_failed():
    return {"n": get_media_repo().requeue_failed()}


# ── 运行 ─────────────────────────────────────────────────────────────────

class ScanIn(BaseModel):
    source_ids: Optional[List[str]] = None


def _launch(kind: str, fn, *args):
    _guard_online()
    try:
        svc.run_in_background(kind, fn, *args)
    except svc.Busy as e:
        raise HTTPException(409, detail={"busy": True, "msg": str(e)})
    return {"ok": True}


@router.post("/scan", summary="立刻检测一次（每个作者看最新几页）")
def scan(body: ScanIn = ScanIn()):
    return _launch("scan", svc.scan, "manual", body.source_ids)


@router.post("/download", summary="开始下载待下载队列（ids 为空 = 全部，下完会接着下途中新加的）")
def download(body: IdsIn = IdsIn()):
    st = agent.ping()
    free = st.get("free_gb")
    if free is not None and free < settings.media_min_free_gb:
        raise HTTPException(409, detail={"msg": f"执行端磁盘只剩 {free} GB，先腾点地方"})
    if not get_media_repo().pending_items(body.ids or None):
        raise HTTPException(400, "待下载列表是空的")
    return _launch("download", svc.download, body.ids or None, "manual")


class StopIn(BaseModel):
    lane: Optional[str] = None      # read | dl | 空 = 都停


@router.post("/stop")
def stop(body: StopIn = StopIn()):
    return svc.stop(body.lane)


@router.get("/runs")
def runs(limit: int = 15):
    return {"items": [_doc(r) for r in get_media_repo().recent_runs(max(1, min(limit, 50)))]}


@router.delete("/runs", summary="清空运行记录（进行中的保留）")
def clear_runs():
    return {"n": get_media_repo().clear_runs()}
