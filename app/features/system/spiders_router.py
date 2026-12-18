"""Dashboard API 路由 — 爬虫管理 + SSE 实时状态 + 前端页面。"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from app.core.privacy import hidden_for, hidden_job_ids
from app.core.security import require_admin_token
from app.core.spider_models import SpiderToggleRequest

router = APIRouter(tags=["Dashboard"])



def _get_scheduler():
    from app.core.scheduler import spider_scheduler
    return spider_scheduler


def _hidden_jobs(request: Request) -> set[str]:
    """隐私模式：访客看不到隐藏模块的任务（列表、SSE、单条操作都当它不存在）。"""
    return hidden_job_ids(hidden_for(request))


def _check_visible(request: Request, spider_id: str) -> None:
    if spider_id in _hidden_jobs(request):
        raise HTTPException(status_code=404, detail="爬虫不存在")


# ── 爬虫管理 API ──


@router.get("/api/spiders", summary="列出所有爬虫及状态")
def list_spiders(request: Request):
    scheduler = _get_scheduler()
    skip = _hidden_jobs(request)
    spiders = [s for s in scheduler.list_spiders() if s.spider_id not in skip]
    return {"spiders": [s.model_dump(mode="json") for s in spiders]}


# SSE 必须在 {spider_id} 之前注册，否则 "events" 会被当作 spider_id
@router.get("/api/spiders/events", summary="SSE 实时状态推送")
async def spider_events(request: Request):
    scheduler = _get_scheduler()
    # EventSource 带不了 x-token：是否解锁看 cookie，连接建立时定一次（前端解锁/上锁后会重连）
    skip = _hidden_jobs(request)
    q = scheduler.subscribe()

    async def event_generator():
        try:
            # 先推送当前所有爬虫状态
            for spider in scheduler.list_spiders():
                if spider.spider_id in skip:
                    continue
                yield {
                    "event": "status",
                    "data": json.dumps(spider.model_dump(mode="json"), ensure_ascii=False),
                }

            while True:
                data = await q.get()
                if data.get("spider_id") in skip:
                    continue
                yield {
                    "event": "status",
                    "data": json.dumps(data, ensure_ascii=False),
                }
        except asyncio.CancelledError:
            pass
        finally:
            scheduler.unsubscribe(q)

    return EventSourceResponse(event_generator(), ping=15)


@router.get("/api/spiders/{spider_id}", summary="获取单个爬虫状态")
def get_spider(spider_id: str, request: Request):
    _check_visible(request, spider_id)
    scheduler = _get_scheduler()
    info = scheduler.get_spider(spider_id)
    if not info:
        raise HTTPException(status_code=404, detail="爬虫不存在")
    return info.model_dump(mode="json")


@router.post(
    "/api/spiders/{spider_id}/toggle",
    summary="启用/禁用爬虫",
    dependencies=[Depends(require_admin_token)],
)
def toggle_spider(spider_id: str, payload: SpiderToggleRequest, request: Request):
    _check_visible(request, spider_id)
    scheduler = _get_scheduler()
    info = scheduler.toggle_spider(spider_id, payload.enabled)
    if not info:
        raise HTTPException(status_code=404, detail="爬虫不存在")
    return info.model_dump(mode="json")


@router.post(
    "/api/spiders/{spider_id}/trigger",
    summary="手动触发爬虫",
    dependencies=[Depends(require_admin_token)],
)
async def trigger_spider(spider_id: str, request: Request):
    _check_visible(request, spider_id)
    scheduler = _get_scheduler()
    info = await scheduler.trigger_spider(spider_id)
    if not info:
        raise HTTPException(status_code=404, detail="爬虫不存在")
    return {
        "message": f"已触发 {spider_id}",
        "spider": info.model_dump(mode="json"),
    }


@router.get(
    "/api/verify-token",
    summary="验证管理员令牌",
    dependencies=[Depends(require_admin_token)],
)
def verify_token():
    return {"ok": True}
