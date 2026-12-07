"""视频号下载：检测 / 筛选作品 / 预览 / 下载的编排。

## 两条车道

- **read**：定时检测（每个作者看最新几页）与「筛选作品」（把一个作者翻到底）；
- **dl**：下载。
两条各一把**非阻塞**锁，可以同时跑：一边下着，一边筛下一个作者。执行端 agent 也按同样
两条车道各有 pidfile —— 服务器这层能立刻回「已有任务在跑」，那边那层防服务器重启后
旧 ssh 会话还没断干净时的重入。预览是短命令，不占车道。

## 断了怎么办

- ssh 中途断（关机、睡眠、断网）：在下的作品退回 pending、本次运行记 failed，
  **不推送** —— 恢复手段就是「下次开机再点一下」，推了也只是噪音。
- myspider 自己重启：启动时 `recover_on_startup()` 把 downloading 打回 pending、
  running 的运行记为 interrupted。远端 agent 由断管 / 父进程消失自己收尾。

## 推送（topic `media`，都是 low：路过看见就行，动作是「开电脑去筛」，不急）

- **自动**检测发现已在盯的作者有新作品（新加的作者首次检测不算）；
- 一批下载结束的汇总。
新作品**不会自动进下载队列** —— 下什么永远由机主在「筛选作品」里挑。
"""

from __future__ import annotations

import base64
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.core.logging import get_logger
from app.core.paths import DATA_DIR
from app.core.settings import settings
from app.features.media.repo import get_media_repo
from app.features.media import agent_client as agent
from app.features.media import rules as R

logger = get_logger("media")

LANES = ("read", "dl")
_locks = {lane: threading.Lock() for lane in LANES}
_stop = {lane: threading.Event() for lane in LANES}
_current: dict[str, dict[str, Any]] = {lane: {"run_id": None, "kind": None, "agent": None} for lane in LANES}
KIND_LANE = {"scan": "read", "collect": "read", "download": "dl"}

PREVIEW_DIR = DATA_DIR / "media_preview"
_preview_sem = threading.Semaphore(2)   # 执行端同时最多两个 ffmpeg：预览是悬停触发的，扫一排会连发
MEDIA_URL_TTL = timedelta(hours=40)     # CDN 链接约 48h 有效，留点余量


class Busy(Exception):
    pass


class Offline(Exception):
    pass


OFFLINE_MSG = "执行端离线"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def is_busy(lane: str) -> bool:
    return _locks[lane].locked()


# ─────────────────────────────────────────────────────────────────────────
# 来源
# ─────────────────────────────────────────────────────────────────────────

def add_source(raw: str, pick: Optional[dict] = None) -> dict:
    """添加作者。给了 pick（前端搜索后点选的候选）就直接按 username 建。"""
    repo = get_media_repo()
    platform = "wx"
    if pick and pick.get("username"):
        parsed = R.ParsedSource("wx", pick["username"], pick["username"])
        return repo.add_source(parsed, name=pick.get("nickname") or "",
                               extra={"head_url": pick.get("head_url") or ""})
    parsed = R.parse_source_input(platform, raw)
    if parsed.error:
        raise ValueError(parsed.error)
    return repo.add_source(parsed)


def pick_candidate(sid: str, username: str) -> dict:
    repo = get_media_repo()
    src = repo.get_source(sid)
    if not src:
        raise ValueError("来源不存在")
    cand = next((c for c in src.get("candidates") or [] if c.get("username") == username), None)
    return repo.rekey_source(sid, username, (cand or {}).get("nickname") or src.get("name", ""),
                             (cand or {}).get("head_url") or "")


def search_wx(keyword: str) -> dict:
    agent.push_agent()
    evs = agent.run_once("search_wx", {"keyword": keyword}, timeout=120)
    ev = next((e for e in evs if e.get("ev") == "search"), {})
    end = next((e for e in evs if e.get("ev") == "end"), {})
    return {"candidates": ev.get("candidates") or [], "note": ev.get("note") or "",
            "error": ev.get("error") or end.get("error")}


# ─────────────────────────────────────────────────────────────────────────
# 运行
# ─────────────────────────────────────────────────────────────────────────

class _RunLog:
    """把事件里的日志攒起来，最多每 2 秒落一次库（下载进度事件很密）。"""

    def __init__(self, run_id: str):
        self.run_id = run_id
        self.buf: list[str] = []
        self.current: Optional[dict] = None
        self.dirty = False
        self.last = 0.0

    def line(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.buf.append(f"{stamp} {msg}")
        self.dirty = True

    def set_current(self, cur: Optional[dict]) -> None:
        self.current = cur
        self.dirty = True

    def flush(self, force: bool = False) -> None:
        now = time.monotonic()
        if not self.dirty or (not force and now - self.last < 2):
            return
        get_media_repo().update_run(self.run_id, {"current": self.current}, self.buf)
        self.buf = []
        self.dirty = False
        self.last = now


def _start(kind: str, trigger: str) -> str:
    lane = KIND_LANE[kind]
    if not _locks[lane].acquire(blocking=False):
        raise Busy("已有下载在跑" if lane == "dl" else "已有检测 / 筛选在跑")
    _stop[lane].clear()
    try:
        run_id = get_media_repo().start_run(kind, trigger)
    except Exception:
        _locks[lane].release()
        raise
    _current[lane].update(run_id=run_id, kind=kind, agent=None)
    return run_id


def _end(kind: str) -> None:
    lane = KIND_LANE[kind]
    _current[lane].update(run_id=None, kind=None, agent=None)
    agent.invalidate_ping()
    _locks[lane].release()


def _label(src: dict) -> str:
    return src.get("name") or src.get("input") or src["_id"]


class _SourceEvents:
    """scan / collect 共用的作者事件处理：绑定、待选、落库。"""

    def __init__(self, repo, sources: list[dict], rl: _RunLog):
        self.repo = repo
        self.by_id = {s["_id"]: s for s in sources}
        self.rl = rl

    def handle(self, ev: dict) -> Optional[dict]:
        """处理通用事件；found 返回 (src, 新增条数) 供调用方统计。"""
        kind, sid = ev.get("ev"), ev.get("source_id")
        repo, rl = self.repo, self.rl
        if kind == "log":
            rl.line(ev.get("msg", ""))
        elif kind == "wx_status" and not ev.get("available"):
            rl.line("⚠ 视频号页面未连接（执行端的电脑微信里打开视频号）")
        elif kind == "resolved" and sid in self.by_id:
            new = repo.rekey_source(sid, ev["username"], ev.get("nickname", ""), ev.get("head_url", ""))
            self.by_id[new["_id"]] = new
            self.by_id[sid] = new
            rl.line(f"已绑定作者 {ev.get('nickname')}")
        elif kind == "needs_pick" and sid in self.by_id:
            repo.patch_source(sid, {"status": "needs_pick", "candidates": ev.get("candidates") or [],
                                    "last_scan_at": _now(),
                                    "last_scan_error": "昵称匹配到多个或零个作者，请在面板里选一个"})
            rl.line(f"「{self.by_id[sid].get('input')}」需要手动选作者")
        elif kind == "found" and sid in self.by_id:
            src = self.by_id[sid]
            fields: dict[str, Any] = {"last_scan_error": None, "status": "active"}
            if ev.get("name") and ev["name"] != src.get("name"):
                fields["name"] = ev["name"]
            if ev.get("feeds_count") is not None:
                fields["feeds_count"] = ev["feeds_count"]
            n = repo.upsert_found(src, ev.get("items") or [], R.NEW)
            src = repo.patch_source(src["_id"], fields) or {**src, **fields}
            self.by_id[sid] = src
            return {"src": src, "n": n, "ev": ev}
        elif kind == "source_error" and sid in self.by_id:
            src = self.by_id[sid]
            fields = {"last_scan_error": ev.get("error")}
            if not ev.get("transient"):
                fields["last_scan_at"] = _now()
            repo.patch_source(src["_id"], fields)
            rl.line(f"✗ {_label(src)}：{ev.get('error')}")
            return {"error": True}
        return None


def scan(trigger: str = "manual", source_ids: Optional[list[str]] = None) -> dict:
    """检测一次：每个作者看最新几页，新作品记为「待筛」。同步执行（调用方放线程里跑）。"""
    repo = get_media_repo()
    sources = [s for s in repo.list_sources() if not source_ids or s["_id"] in source_ids]
    if not sources:
        return {"status": "ok", "new": 0, "note": "没有作者"}

    st = agent.ping(force=True)
    if not st.get("online"):
        if trigger == "auto":
            logger.info("媒体检测：执行端离线，跳过")
        raise Offline(OFFLINE_MSG)

    run_id = _start("scan", trigger)
    rl = _RunLog(run_id)
    counts = {"sources": len(sources), "new": 0, "errors": 0}
    notify: dict[str, int] = {}     # 作者名 → 新作品数（只算之前检测过的作者）
    # 首次检测的作者：她的「新作品」其实是全部历史，不算新、不推送
    scanned_before = {s["_id"] for s in sources if s.get("last_scan_at")}
    status, error = "ok", None
    try:
        h = _SourceEvents(repo, sources, rl)
        payload_sources = [{
            "id": s["_id"], "key": s.get("key") or "", "input": s.get("input") or "",
            "name": s.get("name") or "", "known_ids": repo.known_keys(s["_id"]),
        } for s in sources]
        run = agent.AgentRun("scan", {"sources": payload_sources}, idle_timeout=900)
        _current["read"]["agent"] = run
        rl.line(f"开始检测 {len(sources)} 个作者")
        for ev in run.events(should_stop=_stop["read"].is_set):
            r = h.handle(ev)
            if r and r.get("error"):
                counts["errors"] += 1
            elif r and "src" in r:
                src, n = r["src"], r["n"]
                first = ev.get("source_id") not in scanned_before
                repo.patch_source(src["_id"], {"last_scan_at": _now(), "last_new_count": n})
                counts["new"] += n
                if n and not first:
                    notify[_label(src)] = notify.get(_label(src), 0) + n
                rl.line(f"{_label(src)}：新作品 {n}" + ("（首次检测）" if first and n else ""))
            elif ev.get("ev") == "end":
                status, error = ev.get("status") or "ok", ev.get("error")
            rl.flush()
        if _stop["read"].is_set():
            status = "stopped"
    except agent.AgentOffline:
        status, error = "failed", OFFLINE_MSG
    except Exception as e:  # noqa: BLE001
        logger.exception("媒体检测失败")
        status, error = "failed", str(e)[:400]
    finally:
        rl.line(f"结束：{status}" + (f"（{error}）" if error else ""))
        rl.flush(force=True)
        repo.finish_run(run_id, status, counts, error)
        _end("scan")

    if trigger == "auto" and notify:
        top = sorted(notify.items(), key=lambda kv: -kv[1])
        body = "、".join(f"{k} {v}" for k, v in top[:5]) + (f" 等 {len(top)} 位" if len(top) > 5 else "")
        _push("视频号有新作品", body + "。到面板「筛选作品」里挑")
    return {"status": status, "error": error, **counts}


def collect(sid: str, trigger: str = "manual") -> dict:
    """「筛选作品」的数据准备：把一个作者的全部作品翻一遍，刷新互动数。"""
    repo = get_media_repo()
    src = repo.get_source(sid)
    if not src:
        raise ValueError("作者不存在")
    st = agent.ping(force=True)
    if not st.get("online"):
        raise Offline(OFFLINE_MSG)
    run_id = _start("collect", trigger)
    rl = _RunLog(run_id)
    counts = {"seen": 0, "new": 0, "pages": 0, "total": src.get("feeds_count")}
    status, error = "ok", None
    seen_keys: set[str] = set()
    try:
        h = _SourceEvents(repo, [src], rl)
        repo.patch_source(sid, {"collect_run_id": run_id})
        run = agent.AgentRun("collect", {"source": {
            "id": src["_id"], "key": src.get("key") or "", "input": src.get("input") or "",
            "name": src.get("name") or ""}}, idle_timeout=300)
        _current["read"]["agent"] = run
        rl.line(f"开始抓取「{_label(src)}」的全部作品")
        rl.set_current({"source_id": sid, "title": _label(src), "pct": 0})
        for ev in run.events(should_stop=_stop["read"].is_set):
            r = h.handle(ev)
            if r and "src" in r:
                seen_keys.update(str(it.get("key")) for it in ev.get("items") or [] if it.get("key"))
                counts["seen"] += len(ev.get("items") or [])
                counts["new"] += r["n"]
                counts["pages"] = ev.get("page") or counts["pages"]
                total = ev.get("feeds_count") or counts["total"]
                counts["total"] = total
                pct = min(99, round(100 * counts["seen"] / total)) if total else None
                rl.set_current({"source_id": sid, "title": _label(r["src"]), "pct": pct,
                                "downloaded": counts["seen"], "total": total})
            elif r and r.get("error"):
                status = "failed"
            elif ev.get("ev") == "collected":
                rl.line(f"共 {ev.get('n')} 个作品，翻了 {ev.get('pages')} 页"
                        + ("" if ev.get("exhausted") else "（没翻到底，达到页数上限）"))
                cur_sid = h.by_id[sid]["_id"]
                fields = {"collected_at": _now(), "last_scan_at": _now(),
                          "collected_complete": bool(ev.get("exhausted"))}
                # 一个都没返回时不标：可能只是这次接口抽风，别把整个作者的待筛清空
                if ev.get("exhausted") and ev.get("n"):
                    # 翻到底了：这次没出现的作品就是作者删了 / 设成不可见的，别再当待筛
                    gone = repo.mark_missing(cur_sid, seen_keys)
                    if gone:
                        rl.line(f"{gone} 个作品已不在作者主页上（删了或设成不可见），不再列入待筛")
                total = ev.get("feeds_count") or 0
                if not ev.get("n") and total:
                    status = "failed"
                    error = (f"作者主页显示 {total} 个作品，但一个都没返回 —— "
                             "作者可能把作品设成了仅粉丝 / 仅自己可见，或刚删光")
                    fields["last_scan_error"] = error
                repo.patch_source(cur_sid, fields)
            elif ev.get("ev") == "end":
                status = ev.get("status") if status == "ok" else status
                error = ev.get("error") or error
            rl.flush()
        if _stop["read"].is_set():
            status = "stopped"
    except agent.AgentOffline:
        status, error = "failed", OFFLINE_MSG
    except Exception as e:  # noqa: BLE001
        logger.exception("媒体抓取失败")
        status, error = "failed", str(e)[:400]
    finally:
        rl.line(f"结束：{status}" + (f"（{error}）" if error else ""))
        rl.flush(force=True)
        repo.finish_run(run_id, status, counts, error)
        _end("collect")
    return {"status": status, "error": error, **counts}


_HIDE = ("media_url", "decode_key", "preview_spec", "media_url_at")


def ranked(sid: str, page: int = 1, size: int = 30) -> dict:
    """一个作者**待筛**的作品，按「最值得下载」排序分页。

    排序以该作者全部作品为基准（rules.rank_works），再只留状态是 new 的 ——
    下过的、排队的、忽略的不再出现，但仍参与「这个作者典型作品什么水平」的基准。
    """
    repo = get_media_repo()
    src = repo.get_source(sid)
    if not src:
        raise ValueError("作者不存在")
    works = repo.source_items(sid)
    ranked_all = R.rank_works(works)
    # 已从作者主页消失的（mark_missing）仍算基准，但不再待筛
    todo = [w for w in ranked_all if w.get("status") == R.NEW and not w.get("missing_at")]
    by_status: dict[str, int] = {}
    for w in works:
        st = "missing" if w.get("status") == R.NEW and w.get("missing_at") else w.get("status")
        by_status[st] = by_status.get(st, 0) + 1
    size = max(5, min(size, 100))
    page = max(1, page)
    rows = todo[(page - 1) * size: page * size]
    for i, w in enumerate(rows):
        w["rank"] = (page - 1) * size + i + 1
        w["_id"] = str(w["_id"])
        w["id"] = w["_id"]
        w["has_preview"] = (PREVIEW_DIR / f"{w['key']}.webp").exists()
        for k in _HIDE:
            w.pop(k, None)
    return {
        "source": {k: src.get(k) for k in ("_id", "name", "input", "head_url", "feeds_count",
                                           "collected_at", "collected_complete", "status", "last_scan_error")},
        "items": rows, "total": len(todo), "page": page, "size": size,
        "counts": by_status, "unscored": sum(1 for w in todo if w.get("score") is None),
    }


def preview(iid: str) -> bytes:
    """作品的动图预览（animated WebP）。落盘缓存：同一个作品只让执行端跑一次 ffmpeg。"""
    repo = get_media_repo()
    it = repo.get_item(iid)
    if not it:
        raise ValueError("作品不存在")
    path = PREVIEW_DIR / f"{it['key']}.webp"
    if path.exists():
        return path.read_bytes()
    fresh_url = it.get("media_url_at") and _aware(it["media_url_at"]) > _now() - MEDIA_URL_TTL
    payload = {"id": iid, "key": it["key"], "nonce_id": it.get("nonce_id") or "",
               "duration": it.get("duration")}
    if fresh_url:
        payload.update(media_url=it.get("media_url"), decode_key=it.get("decode_key"),
                       preview_spec=it.get("preview_spec") or "")
    with _preview_sem:
        if path.exists():      # 等锁期间别的请求已经生成了
            return path.read_bytes()
        evs = agent.run_once("preview", {"item": payload}, timeout=150)
    ev = next((e for e in evs if e.get("ev") == "preview"), None)
    end = next((e for e in evs if e.get("ev") == "end"), {})
    if ev and ev.get("fresh"):
        f = ev["fresh"]
        repo.upsert_found({"_id": it["source_id"], "platform": it["platform"],
                           "name": it.get("source_name")}, [f])
    if not ev or not ev.get("webp"):
        raise RuntimeError((ev or {}).get("error") or end.get("error") or "预览生成失败")
    data = base64.b64decode(ev["webp"])
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    _prune_previews()
    return data


def _prune_previews(keep_days: int = 60) -> None:
    cutoff = time.time() - keep_days * 86400
    for f in PREVIEW_DIR.glob("*.webp"):
        try:
            if f.stat().st_atime < cutoff and f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def download(ids: Optional[list[str]] = None, trigger: str = "manual") -> dict:
    """下载待下载队列。ids=None 时跑完一批再看队列 —— 下载中途机主又挑了几个，接着下。"""
    repo = get_media_repo()
    items = repo.pending_items(ids)
    if not items:
        return {"status": "ok", "done": 0, "failed": 0, "note": "待下载列表是空的"}
    st = agent.ping(force=True)
    if not st.get("online"):
        raise Offline(OFFLINE_MSG)
    free = st.get("free_gb")
    if free is not None and free < settings.media_min_free_gb:
        raise ValueError(f"执行端磁盘只剩 {free} GB（下限 {settings.media_min_free_gb:.0f} GB），先腾点地方")

    run_id = _start("download", trigger)
    rl = _RunLog(run_id)
    counts = {"total": 0, "done": 0, "failed": 0}
    status, error = "ok", None
    try:
        for _round in range(50):
            if _round:
                items = repo.pending_items(None)
                if not items:
                    break
            status = _download_batch(repo, rl, run_id, items, counts)
            if status != "ok" or ids or _stop["dl"].is_set():
                break
        if _stop["dl"].is_set():
            status = "stopped"
    except agent.AgentOffline:
        status, error = "failed", OFFLINE_MSG
    except Exception as e:  # noqa: BLE001
        logger.exception("媒体下载失败")
        status, error = "failed", str(e)[:400]
    finally:
        # 没跑完的（停止 / 断线 / 还没轮到）一律退回待下载
        n_back = repo.reset_downloading("上次下载被中断" if status != "ok" else None)
        if n_back:
            rl.line(f"{n_back} 个未完成的退回待下载")
        rl.line(f"结束：{status}，完成 {counts['done']}，失败 {counts['failed']}"
                + (f"（{error}）" if error else ""))
        rl.flush(force=True)
        repo.finish_run(run_id, status, counts, error)
        _end("download")

    if counts["done"] or counts["failed"]:
        body = f"完成 {counts['done']} 个"
        if counts["failed"]:
            body += f"，失败 {counts['failed']} 个（面板里可一键重试）"
        if status != "ok":
            body += "；本批" + {"stopped": "已手动停止", "failed": "中途出错"}.get(status, status)
        _push("下载结束", body)
    return {"status": status, "error": error, **counts}


def _download_batch(repo, rl: _RunLog, run_id: str, items: list[dict], counts: dict) -> str:
    by_id = {it["_id"]: it for it in items}
    counts["total"] += len(items)
    repo.set_status(list(by_id), R.DOWNLOADING, only_from=[R.PENDING])
    payload = [{
        "id": it["_id"], "key": it["key"], "nonce_id": it.get("nonce_id") or "",
        "title": it.get("title") or "", "author": it.get("author") or "",
        "source_name": it.get("source_name") or "",
    } for it in items]
    run = agent.AgentRun("download", {"items": payload}, idle_timeout=1800)
    _current["dl"]["agent"] = run
    rl.line(f"开始下载 {len(items)} 个")
    status = "ok"
    for ev in run.events(should_stop=_stop["dl"].is_set):
        kind = ev.get("ev")
        iid = ev.get("id")
        it = by_id.get(iid) if iid else None
        if kind == "log":
            rl.line(ev.get("msg", ""))
        elif kind == "item_start" and it:
            repo.set_item(iid, {"run_id": run_id, "started_at": _now()}, inc={"attempts": 1})
            rl.set_current({"id": iid, "title": it.get("title"), "pct": 0})
            rl.line(f"↓ {it.get('title', '')[:60]}")
        elif kind == "progress" and it:
            prog = {k: ev.get(k) for k in ("pct", "speed", "eta", "downloaded", "total")}
            rl.set_current({"id": iid, "title": it.get("title"), **prog})
        elif kind == "item_done" and it:
            counts["done"] += 1
            repo.set_item(iid, {"status": R.DONE, "done_at": _now(), "error": None,
                                "file_path": ev.get("path") or "", "file_size": ev.get("size")})
            rl.line(f"✓ {it.get('title', '')[:60]}")
        elif kind == "item_failed" and it:
            counts["failed"] += 1
            repo.set_item(iid, {"status": R.FAILED, "error": ev.get("error")})
            rl.line(f"✗ {it.get('title', '')[:60]}：{ev.get('error')}")
        elif kind == "end":
            status = ev.get("status") or "ok"
            if ev.get("error"):
                rl.line(f"agent：{ev['error']}")
        rl.flush()
    return status


def stop(lane: Optional[str] = None) -> dict:
    """停止：本地断 ssh + 远端 stop 双保险。lane 为空 = 两条都停。"""
    lanes = [lane] if lane in LANES else list(LANES)
    for ln in lanes:
        _stop[ln].set()
    msgs = []
    try:
        evs = agent.stop_remote(lane if lane in LANES else None)
        msgs = [e.get("msg") for e in evs if e.get("ev") == "log"]
    except agent.AgentOffline:
        msgs = [OFFLINE_MSG]
    except Exception as e:  # noqa: BLE001
        msgs = [f"远端停止失败：{e}"]
    for ln in lanes:
        run = _current[ln].get("agent")
        if run is not None:
            run.kill()
    return {"ok": True, "busy": {ln: is_busy(ln) for ln in LANES}, "messages": msgs}


def run_in_background(kind: str, fn, *args, **kwargs) -> None:
    """路由里用：车道忙就立刻报 Busy（不必等 ssh），否则交给后台线程。"""
    if is_busy(KIND_LANE[kind]):
        raise Busy("已有下载在跑" if KIND_LANE[kind] == "dl" else "已有检测 / 筛选在跑")

    def _target():
        try:
            fn(*args, **kwargs)
        except (Busy, Offline) as e:
            logger.info("媒体任务未执行：%s", e)
        except Exception:  # noqa: BLE001
            logger.exception("媒体后台任务异常")

    threading.Thread(target=_target, name=f"media-{fn.__name__}", daemon=True).start()


def recover_on_startup() -> None:
    repo = get_media_repo()
    mig = repo.migrate()
    if any(mig.values()):
        logger.info("媒体下载数据迁移：%s", mig)
    n_runs = repo.interrupt_running("myspider 重启，运行被中断")
    n_items = repo.reset_downloading("myspider 重启，下载被中断")
    if n_runs or n_items:
        logger.info("媒体下载启动恢复：%d 个运行记为中断，%d 个条目退回待下载", n_runs, n_items)


async def scheduled_scan() -> None:
    """定时任务入口：离线/忙都静默跳过（离线是常态，不是故障）。"""
    import asyncio
    try:
        await asyncio.to_thread(scan, "auto")
    except Offline:
        return
    except Busy:
        logger.info("媒体检测：已有检测 / 筛选在跑，本轮跳过")


def status() -> dict:
    repo = get_media_repo()
    runs = repo.running_runs()
    by_lane = {ln: None for ln in LANES}
    for r in runs:
        by_lane[KIND_LANE.get(r.get("kind"), "read")] = _jsonable(r)
    return {
        "agent": agent.ping(),
        "busy": {ln: is_busy(ln) for ln in LANES},
        "runs": by_lane,
        "counts": repo.count_by_status(),
        "scan_interval_minutes": settings.media_scan_interval_minutes,
    }


def _push(title: str, body: str) -> None:
    from app.core.push import PushServiceError, send_note
    try:
        # low：路过看见就行。动作是「开电脑去筛 / 去看」，不急，也不值得响
        send_note(title, body, topic=settings.media_ntfy_topic, priority="low",
                  tags=["arrow_down"], click_url=settings.public_url("/dashboard/media"))
    except PushServiceError as e:
        logger.warning("媒体推送失败：%s", e)


def _jsonable(doc: dict) -> dict:
    out = dict(doc)
    if "_id" in out:
        out["_id"] = str(out["_id"])
    return out
