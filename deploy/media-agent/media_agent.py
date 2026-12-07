#!/usr/bin/env python3
"""视频号下载 agent —— 跑在执行端（一台开着电脑版微信的 Linux 桌面）的普通用户下，
由服务器的 myspider 经 ssh 调用。

## 定位

服务器管「有哪些作者、哪些作品、下没下、忽略没忽略」，本脚本只管「在这台电脑上
执行一次」：检测 / 抓全量 / 生成预览 / 下载一批 / 停止。它**不存任何状态**（除了运行中的
pidfile），服务器每次长任务前把这份文件推过来覆盖（`cat > agent.py.tmp && mv`）——
仓库里只有一份。

## 协议

    ssh <执行端> python3 ~/.local/share/media-agent/agent.py <cmd>

- stdin：一个 JSON 对象（`config` + 命令参数）
- stdout：**一行一个 JSON 事件**（`{"ev": "...", ...}`），最后一行一定是 `end`
- 退出码不承载语义，以 `end.status` 为准

## 后端

同机的 ltaoo/wx_channels_download（本地 API `127.0.0.1:2022`）。它借电脑微信里
**已打开的视频号页面**的登录态调 finderUserPage，并负责解密与下载。页面没开 =
`/api/channels/status` 的 `available=false`。预览用本机 ffmpeg 读 ltaoo 的 `/play`
（边下边解密的流，支持 Range），所以只取几秒、不下整片。

## 两条车道

`scan`/`collect`（读作者主页）与 `download`（下载）各有一个 pidfile，可以同时跑：
机主一边下着这个作者，一边筛下一个作者。同一车道内一次只跑一个。

## 约束

**只用标准库**（`tests/test_media_agent.py` 用 ast 钉着）：执行端只有系统 python，
多一个三方依赖就多一种「那边忘了装」的静默失败。
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# agent 文件所在目录就是它的家（服务器推到哪儿就在哪儿），pidfile 也放这里
AGENT_HOME = os.path.dirname(os.path.abspath(__file__))
LANES = {"scan": "read", "collect": "read", "download": "dl"}


def pidfile(lane: str) -> str:
    return os.path.join(AGENT_HOME, f"run-{lane}.pid")


DEFAULT_CONFIG = {
    "ltaoo_url": "http://127.0.0.1:2022",
    # 下载根目录，**按 ltaoo 那一侧的写法**：ltaoo 是 Linux 版就写 Linux 路径（可用 ~）；
    # ltaoo 是 Windows 版、agent 跑在同机 WSL 里，就写 Windows 路径（D:\Videos）——
    # 原样交给 ltaoo，agent 自己查文件 / 磁盘时换成 /mnt/d/Videos（见 local_path）。
    "wx_root": "~/Videos/视频号",
    "wx_pages_per_scan": 3,     # 定时检测：只看最新几页，碰到大多已知就停
    "wx_pages_full": 200,       # 抓全量：最多翻多少页（每页约 15 条 → 3000 条）
    "wx_task_timeout": 1800,
    "wx_parallel": 2,
    "preview_width": 240,
}

WX_DOWN_MSG = "视频号下载器没在运行（执行端上的 wx_video_download 没开？）"
WX_PAGE_MSG = "视频号页面未连接 —— 在执行端的电脑微信里打开视频号后再试"

# ltaoo 下载任务状态（docs/public/openapi/download_task/list.json）
TASK_WAITING, TASK_PREPARING, TASK_DOWNLOADING, TASK_PAUSED = 0, 1, 2, 3
TASK_MERGING, TASK_DONE, TASK_FAILED, TASK_CANCELLED = 4, 5, 6, 7

# ─────────────────────────────────────────────────────────────────────────
# 事件输出
# ─────────────────────────────────────────────────────────────────────────

_emit_lock = threading.Lock()
# 全局停止信号：信号处理、父进程消失、stdout 断管都置它。Ctx.stop 就是它。
STOP = threading.Event()


def emit(ev: str, **kw) -> None:
    kw["ev"] = ev
    line = json.dumps(kw, ensure_ascii=False)
    with _emit_lock:
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, ValueError):
            # 服务器那头的 ssh 没了：没人听了，赶紧收工，别让 ffmpeg / ltaoo 任务在后台继续跑
            STOP.set()


def log(msg: str) -> None:
    emit("log", msg=msg)



# ─────────────────────────────────────────────────────────────────────────
# 纯函数（有测试）
# ─────────────────────────────────────────────────────────────────────────

_WIN_ABS = re.compile(r"^([A-Za-z]):(?:[\\/]|$)")


def is_windows_path(p: str) -> bool:
    return bool(_WIN_ABS.match(p or ""))


def local_path(p: str, mount_root: str = "/mnt", native_windows: bool = os.name == "nt") -> str:
    """ltaoo 那一侧的路径 → agent 这一侧能 os.path.exists 的路径。

    Windows 版 ltaoo + WSL 里的 agent：`D:\\Videos\\a.mp4` → `/mnt/d/Videos/a.mp4`。
    其余（同一系统）只展开 `~`。
    """
    if not p:
        return p
    m = _WIN_ABS.match(p)
    if not m or native_windows:
        return os.path.expanduser(p)
    rest = p[2:].replace("\\", "/").strip("/")
    return f"{mount_root}/{m.group(1).lower()}" + (f"/{rest}" if rest else "")


def join_dir(root: str, name: str) -> str:
    """在 ltaoo 那一侧的根目录下拼一级子目录（Windows 路径用反斜杠，ltaoo 不认 `~` 所以先展开）。"""
    if is_windows_path(root):
        return root.rstrip("\\/") + "\\" + name
    return os.path.join(os.path.expanduser(root), name)


def safe_name(name: str, max_len: int = 80, fallback: str = "untitled") -> str:
    """把任意字符串变成合法的单级文件/目录名（Linux 下只有 `/` 和 NUL 非法；
    其余几个 Windows 非法字符也换成全角 —— 文件可能被拷到 U 盘 / Windows 上看）。

    - 换行、制表符压成空格，连续空白合一；结尾的点和空格去掉
    - 按**字符**截断（中文标题按字节截会切出半个字）
    """
    table = {
        "\\": "＼", "/": "／", ":": "：", "*": "＊", "?": "？",
        '"': "＂", "<": "＜", ">": "＞", "|": "｜",
    }
    s = "".join(table.get(c, c) for c in (name or ""))
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = s[:max_len].rstrip(" .")
    if not s or s in (".", ".."):
        s = fallback
    return s


def preview_offsets(duration, clips: int = 4, clip_len: float = 1.0) -> list:
    """动图预览从哪几处各取 `clip_len` 秒。短片（不够切 clips 段）只取开头一段。"""
    try:
        d = float(duration or 0)
    except (TypeError, ValueError):
        d = 0.0
    if d < clips * clip_len * 2:
        return [0.0]
    return [round(d * f, 2) for f in (0.1, 0.35, 0.6, 0.85)[:clips]]


def pick_preview_spec(specs: list) -> str:
    """选最小的转码规格做预览（xWT113 约 576 宽）。spec 列表是 [{fileFormat, width}, …]
    或已经抽好的 fileFormat 字符串列表（服务器存的那份，已按宽度升序）。"""
    best, best_w = "", None
    for s in specs or []:
        if isinstance(s, str):
            return s
        fmt, w = s.get("fileFormat"), s.get("width") or 0
        if fmt and (best_w is None or w < best_w):
            best, best_w = fmt, w
    return best

def _media0(obj) -> dict:
    m = ((obj or {}).get("objectDesc") or {}).get("media") or []
    return m[0] if m and isinstance(m[0], dict) else {}


def pick_download_spec(specs: list) -> str:
    """下载用最宽的转码规格（同宽取列表里靠前的，码率更高）。没有规格表才退回 "original"。

    2026-12 在 Linux 版 ltaoo 上实测：spec="original" 等于请求时不带 X-snsvideoflag，
    CDN 常常给最小的那档（720 的作品拿到 576）；1080 原片的作品，各档也都只到 720，
    不带 flag 也拿不到 1080。所以显式要最宽的一档，才稳定拿到能拿的最高画质。
    """
    best, best_w = "", -1
    for s in specs or []:
        if not isinstance(s, dict):
            continue
        fmt, w = s.get("fileFormat"), s.get("width") or 0
        if fmt and w > best_w:
            best, best_w = fmt, w
    return best or "original"


def ltaoo_payload(resp: dict):
    """剥掉 ltaoo 的外层信封，返回 (ok, inner, error)。

    视频号接口是两层：`{code, msg, data: {errCode, errMsg, data: {...}}}`；
    下载任务接口是一层：`{code, msg, data: {...}}`。两种都在这里处理。
    """
    if not isinstance(resp, dict):
        return False, None, "响应不是 JSON 对象"
    if resp.get("code") not in (0, None):
        return False, None, str(resp.get("msg") or f"code={resp.get('code')}")
    data = resp.get("data")
    if isinstance(data, dict) and "errCode" in data:
        if data.get("errCode") not in (0, None):
            return False, None, str(data.get("errMsg") or f"errCode={data.get('errCode')}")
        return True, data.get("data"), None
    return True, data, None


def parse_feed_list(inner: dict):
    """作者主页一页 → (视频列表, lastBuffer, has_more, 本页原始条数)。

    只收 `mediaType == 4`（视频）：图文（2）没有可下载的视频流，直播（9）没有 media。
    has_more 的判据抄自 wechat-mp-tools 的 profile.js：有 lastBuffer 且本页满 15 条。
    """
    inner = inner or {}
    objects = inner.get("object") or []
    last_buffer = inner.get("lastBuffer") or ""
    items = []
    for obj in objects:
        it = feed_to_item(obj)
        if it:
            items.append(it)
    if "continueFlag" in inner:
        has_more = bool(last_buffer) and bool(inner.get("continueFlag"))
    else:
        has_more = bool(last_buffer) and len(objects) >= 15
    return items, last_buffer, has_more, len(objects)


def feed_to_item(obj: dict):
    if not isinstance(obj, dict) or obj.get("liveInfo"):
        return None
    desc = obj.get("objectDesc") or {}
    media = (desc.get("media") or [None])[0] or {}
    media_type = media.get("mediaType", desc.get("mediaType"))
    if media_type != 4:
        return None
    contact = obj.get("contact") or {}
    title = (desc.get("description") or "").strip()
    return {
        "key": str(obj.get("id") or ""),
        "nonce_id": obj.get("objectNonceId") or "",
        "title": title,
        "author": contact.get("nickname") or "",
        "author_id": contact.get("username") or "",
        "published_at": int(obj.get("createtime") or 0) or None,
        "duration": media.get("videoPlayLen"),
        "size": media.get("fileSize"),
        "cover_url": media.get("thumbUrl") or media.get("coverUrl") or "",
        # 互动数（排序用）。favCount 是 ❤「爱心/推荐」，likeCount 是 👍「赞」。
        "like_count": _int(obj.get("likeCount")),
        "fav_count": _int(obj.get("favCount")),
        "forward_count": _int(obj.get("forwardCount")),
        "comment_count": _int(obj.get("commentCount")),
        # 预览素材：带 token 的 CDN 地址约 48 小时有效（urlValidDuration=172800），
        # 服务器存起来，预览时在有效期内直接用，省一次 feed/profile 调用。
        "media_url": (media.get("url") or "") + (media.get("urlToken") or ""),
        "decode_key": str(media.get("decodeKey") or ""),
        "preview_spec": pick_preview_spec(media.get("spec")),
    }


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def parse_contacts(inner: dict):
    out = []
    for info in (inner or {}).get("infoList") or []:
        c = info.get("contact") or {}
        if c.get("username"):
            out.append({
                "username": c["username"],
                "nickname": c.get("nickname") or "",
                "head_url": c.get("headUrl") or "",
                "signature": c.get("signature") or "",
            })
    return out


def parse_follow_list(inner: dict):
    """关注列表一页 → (contacts, lastBuffer, has_more)。"""
    inner = inner or {}
    out = []
    for c in inner.get("contactList") or []:
        if c.get("username"):
            out.append({
                "username": c["username"],
                "nickname": c.get("nickname") or "",
                "head_url": c.get("headUrl") or "",
                "signature": c.get("signature") or "",
            })
    lb = inner.get("lastBuffer") or ""
    return out, lb, bool(lb) and bool(inner.get("continueFlag"))


def match_contacts(keyword: str, contacts: list) -> list:
    """在本地联系人里按昵称找：完全一致排最前，其次包含，大小写不敏感。"""
    kw = (keyword or "").strip().lower()
    if not kw:
        return list(contacts)
    exact = [c for c in contacts if c["nickname"].strip().lower() == kw]
    part = [c for c in contacts if kw in c["nickname"].lower() and c not in exact]
    return exact + part


def should_continue_paging(page_keys, known: set, slack: int = 3) -> bool:
    """这一页看完后还要不要翻下一页。

    **不能「遇到第一个已知就停」**：作者置顶的老视频会排在第一页最前面，
    一碰到它就停等于永远看不到新作品。判据：本页里已知的条目不超过 `slack` 个
    （留给置顶位）才继续。
    """
    n_known = sum(1 for k in page_keys if k in known)
    return n_known <= slack and len(page_keys) > 0


def parse_task_status(task: dict):
    """ltaoo 下载任务记录 → 归一化状态。"""
    task = task or {}
    st = task.get("status")
    files = task.get("files") or task.get("resources") or []
    path = ""
    # 实测 kind 是 MIME（"video/mp4"），文档示例里是 "video"/"file" —— 两种都认，
    # 实在认不出就取第一个有路径的文件。
    for f in files:
        kind = str(f.get("kind") or "")
        if f.get("file_path") and (kind.startswith("video") or kind in ("", "file")):
            path = f["file_path"]
            break
    if not path:
        path = next((f["file_path"] for f in files if f.get("file_path")), "")
    total = task.get("size") or 0
    done = task.get("downloaded") or 0
    # 用字节数自己算：实测下载中 progress 字段的口径不稳（出现过 0.1 而字节数早已过半）
    pct = done / total * 100 if total else task.get("progress")
    return {
        "status": st,
        "finished": st in (TASK_DONE, TASK_FAILED, TASK_CANCELLED),
        "ok": st == TASK_DONE,
        "pct": round(float(pct), 1) if pct is not None else None,
        "speed": task.get("speed"),
        "downloaded": done,
        "total": total,
        "error": task.get("error") or "",
        "path": path,
    }


def wx_filename(obj: dict) -> str:
    """视频号文件名：`YYYYMMDD_描述前 50 字`。描述里常带一串 #话题，去掉；
    描述为空就用 feed id（至少唯一）。"""
    desc = ((obj or {}).get("objectDesc") or {}).get("description") or ""
    desc = re.sub(r"#\S+", " ", desc)
    ts = (obj or {}).get("createtime")
    try:
        day = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone().strftime("%Y%m%d") if ts else ""
    except (TypeError, ValueError, OSError):
        day = ""
    title = safe_name(desc, 50, fallback=str((obj or {}).get("id") or "video"))
    return f"{day}_{title}" if day else title


# ─────────────────────────────────────────────────────────────────────────
# 运行时
# ─────────────────────────────────────────────────────────────────────────

class Stopped(Exception):
    pass


class Ctx:
    def __init__(self, config: dict):
        self.cfg = {**DEFAULT_CONFIG, **(config or {})}
        self.stop = STOP
        self.children: list[subprocess.Popen] = []
        self.wx_tasks: set[int] = set()
        self.lock = threading.Lock()

    def check(self):
        if self.stop.is_set():
            raise Stopped()


def http_json(ctx: Ctx, method: str, path: str, params=None, body=None, timeout=30):
    url = ctx.cfg["ltaoo_url"].rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    # 显式不走任何代理：桌面会话的代理设置 / 环境变量偶尔会带进 ssh 会话，
    # 访问 localhost 绕一圈只会失败。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return {"code": -1, "msg": "非 JSON 响应: " + raw[:200].decode("utf-8", "replace")}


def wx_status(ctx: Ctx):
    """(ltaoo 在跑吗, 视频号页面连着吗)"""
    try:
        resp = http_json(ctx, "GET", "/api/channels/status", timeout=4)
    except Exception:
        return False, False
    ok, inner, _ = ltaoo_payload(resp)
    return True, bool(ok and isinstance(inner, dict) and inner.get("available"))


def wx_call(ctx: Ctx, path: str, params: dict, timeout=40):
    resp = http_json(ctx, "GET", path, params=params, timeout=timeout)
    ok, inner, err = ltaoo_payload(resp)
    if not ok:
        raise RuntimeError(err)
    return inner or {}


def wx_root(ctx: Ctx) -> str:
    """下载根目录，ltaoo 那一侧的写法（交给 ltaoo 用）。agent 自己查文件用 local_path(...)。"""
    r = ctx.cfg["wx_root"]
    return r if is_windows_path(r) else os.path.expanduser(r)


def _sleep(ctx: Ctx, seconds: float):
    if ctx.stop.wait(seconds):
        raise Stopped()


def _clean_env() -> dict:
    env = dict(os.environ)
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        env.pop(k, None)
    env["no_proxy"] = env["NO_PROXY"] = "*"
    return env


def run_capture(ctx: Ctx, args, timeout=120):
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=_clean_env(), start_new_session=True)
    with ctx.lock:
        ctx.children.append(p)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _killpg(p)
        out, err = p.communicate()
        err = (err or b"") + b"\nERROR: timeout"
    finally:
        with ctx.lock:
            if p in ctx.children:
                ctx.children.remove(p)
    ctx.check()
    return p.returncode, out, err.decode("utf-8", "replace")


def _killpg(p: subprocess.Popen):
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


# ─────────────────────────────────────────────────────────────────────────
# 命令
# ─────────────────────────────────────────────────────────────────────────

def cmd_ping(ctx: Ctx, _payload):
    ltaoo_up, wx_ok = wx_status(ctx)
    free_gb = None
    probe = local_path(wx_root(ctx))
    while probe and not os.path.exists(probe):
        probe = os.path.dirname(probe.rstrip("/"))
    try:
        free_gb = round(shutil.disk_usage(probe or "/").free / 1e9, 1)
    except Exception:
        pass
    emit("ping", ltaoo=ltaoo_up, wx_available=wx_ok,
         ffmpeg=bool(shutil.which("ffmpeg")), free_gb=free_gb,
         running={lane: _running_pid(lane) for lane in ("read", "dl")})
    return "ok"

def followed_contacts(ctx: Ctx, max_pages: int = 40) -> list:
    """当前微信号关注的全部视频号作者（每页 20 个，按 lastBuffer 翻）。"""
    out, marker, seen = [], "", set()
    for page in range(max_pages):
        ctx.check()
        if page:
            _sleep(ctx, 0.8)
        inner = wx_call(ctx, "/api/channels/follow/list", {"next_marker": marker})
        cs, marker, more = parse_follow_list(inner)
        for c in cs:
            if c["username"] not in seen:
                seen.add(c["username"])
                out.append(c)
        if not more:
            break
    return out


def search_contacts(ctx: Ctx, kw: str):
    """(候选, 说明)。先走微信搜索；它失败时（实测 2026-11 一直回
    JSAPI_JSONPARSE_FAILED / H5ExtTransfer:fail，是微信那边的接口问题）
    退回到「在我关注的作者里按昵称找」—— 要下载的作者基本都是关注了的。"""
    try:
        inner = wx_call(ctx, "/api/channels/contact/search", {"keyword": kw, "next_marker": ""})
        cands = parse_contacts(inner)
        if cands:
            return cands, ""
        note = "微信搜索没结果，已改在你关注的作者里找"
    except Stopped:
        raise
    except Exception as e:  # noqa: BLE001
        note = f"微信搜索不可用（{str(e)[:60]}），已改在你关注的作者里找"
    return match_contacts(kw, followed_contacts(ctx)), note


def cmd_search_wx(ctx: Ctx, payload):
    kw = (payload.get("keyword") or "").strip()
    _, avail = wx_status(ctx)
    if not avail:
        emit("search", candidates=[], error="视频号页面未连接：在电脑微信里打开视频号")
        return "ok"
    if not kw:
        emit("search", candidates=followed_contacts(ctx), note="你关注的全部作者")
        return "ok"
    cands, note = search_contacts(ctx, kw)
    emit("search", candidates=cands[:30], note=note)
    return "ok"




def _require_wx(ctx: Ctx, sources: list) -> bool:
    up, avail = wx_status(ctx)
    emit("wx_status", available=avail)
    if not avail:
        for s in sources:
            emit("source_error", source_id=s["id"], error=WX_PAGE_MSG if up else WX_DOWN_MSG, transient=True)
    return avail


def resolve_source(ctx: Ctx, s: dict):
    """未绑定的作者：昵称**完全一致且唯一**才自动绑定，否则交给人挑。返回绑定后的 s 或 None。"""
    if s.get("key"):
        return s
    kw = (s.get("input") or "").strip()
    cands, _ = search_contacts(ctx, kw)
    exact = [c for c in cands if c["nickname"] == kw]
    if len(exact) == 1:
        c = exact[0]
        emit("resolved", source_id=s["id"], username=c["username"],
             nickname=c["nickname"], head_url=c["head_url"])
        return {**s, "key": c["username"], "name": c["nickname"]}
    emit("needs_pick", source_id=s["id"], candidates=cands[:8])
    return None


def page_author(ctx: Ctx, s: dict, max_pages: int, known=None, per_page=None):
    """翻作者主页。known 给了 = 增量模式（本页大多已知就停）；否则翻到底。

    返回 (本次看到的全部作品, 是否翻到了最后一页, 翻了几页, 作者作品总数)。
    per_page(items, page, feeds_count) 每页回调一次（抓全量时用来边翻边落库）。
    """
    marker, seen, out = "", set(), []
    exhausted, feeds_count, page = False, None, 0
    for page in range(max_pages):
        ctx.check()
        if page:
            # 同一个微信号连翻主页是最像机器人的形态：每页之间停一下，带点抖动
            _sleep(ctx, 1.2 + (page % 5) * 0.15)
        inner = wx_call(ctx, "/api/channels/contact/feed/list",
                        {"username": s["key"], "next_marker": marker})
        if feeds_count is None and inner.get("feedsCount") is not None:
            feeds_count = int(inner.get("feedsCount") or 0)
        items, marker, has_more, _ = parse_feed_list(inner)
        fresh = [it for it in items if it["key"] not in seen]
        seen.update(it["key"] for it in fresh)
        out.extend(fresh)
        if per_page:
            per_page(fresh, page + 1, feeds_count)
        if not has_more:
            exhausted = True
            break
        if known is not None and not should_continue_paging([it["key"] for it in items], known):
            break
    return out, exhausted, page + 1, feeds_count


def cmd_scan(ctx: Ctx, payload):
    """定时检测：每个作者只看最新几页，找新作品（顺带刷新这几页作品的互动数）。"""
    sources = payload.get("sources") or []
    if not sources or not _require_wx(ctx, sources):
        return "ok"
    for i, s in enumerate(sources):
        ctx.check()
        if i:
            _sleep(ctx, 2 + (hash(s["id"]) % 20) / 10)
        try:
            s2 = resolve_source(ctx, s)
            if not s2:
                continue
            known = set(s.get("known_ids") or [])
            items, exhausted, pages, total = page_author(ctx, s2, int(ctx.cfg["wx_pages_per_scan"]), known=known)
            name = s2.get("name") or (items[0]["author"] if items else "")
            emit("found", source_id=s["id"], name=name, items=items, exhausted=exhausted,
                 pages=pages, feeds_count=total)
        except Stopped:
            raise
        except Exception as e:  # noqa: BLE001
            # 实测：扫到一半机主关了视频号窗口，后面的作者全报 Connection refused。
            # 断了就别一个个撞墙，剩下的统一说清楚原因。
            up, avail = wx_status(ctx)
            if not (up and avail):
                why = WX_DOWN_MSG if not up else WX_PAGE_MSG
                for rest in sources[i:]:
                    emit("source_error", source_id=rest["id"], error=why, transient=True)
                log(f"视频号下载器中途断开，剩下 {len(sources) - i} 个作者这次没检测")
                break
            emit("source_error", source_id=s["id"], error=str(e)[:400])
    return "ok"


def cmd_collect(ctx: Ctx, payload):
    """「筛选作品」：把一个作者的全部作品翻到底，带上互动数。每页一个 found 事件，
    服务器边收边落库 —— 中途停止 / 断线，已翻到的也不白翻。"""
    s = payload.get("source") or {}
    if not s or not _require_wx(ctx, [s]):
        return "ok"
    s2 = resolve_source(ctx, s)
    if not s2:
        return "ok"

    def per_page(items, page, total):
        emit("found", source_id=s["id"], name=s2.get("name") or (items[0]["author"] if items else ""),
             items=items, page=page, feeds_count=total)

    items, exhausted, pages, total = page_author(ctx, s2, int(ctx.cfg["wx_pages_full"]), per_page=per_page)
    emit("collected", source_id=s["id"], n=len(items), pages=pages, exhausted=exhausted, feeds_count=total)
    return "ok"


def _play_url(ctx: Ctx, media_url: str, decode_key: str, spec: str) -> str:
    u = media_url + (f"&X-snsvideoflag={spec}" if spec else "")
    return ctx.cfg["ltaoo_url"].rstrip("/") + "/play?" + urllib.parse.urlencode({"url": u, "key": decode_key})


def render_preview(ctx: Ctx, play: str, duration, out_path: str) -> str:
    """几段各 1 秒拼成一张循环动图（animated WebP：同样内容约 GIF 的 1/10 大小）。返回错误或 ""。"""
    offs = preview_offsets(duration)
    w = int(ctx.cfg["preview_width"])
    args = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    clip = "1" if len(offs) > 1 else "4"
    for o in offs:
        args += ["-ss", str(o), "-t", clip, "-i", play]
    chains = "".join(f"[{i}:v]fps=8,scale={w}:-2,setsar=1[v{i}];" for i in range(len(offs)))
    concat = "".join(f"[v{i}]" for i in range(len(offs))) + f"concat=n={len(offs)}:v=1:a=0[out]"
    args += ["-filter_complex", chains + concat, "-map", "[out]", "-loop", "0", "-q:v", "55",
             "-an", out_path]
    rc, _, err = run_capture(ctx, args, timeout=90)
    if rc != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 200:
        return (err.strip().splitlines() or ["ffmpeg 失败"])[-1][:300]
    return ""


def cmd_preview(ctx: Ctx, payload):
    """生成一个作品的动图预览，base64 回给服务器（服务器落盘缓存）。

    先用服务器存着的带 token 链接（约 48 小时有效）；不行再取一次 feed/profile 换新的，
    并把新链接一起回去让服务器更新。"""
    it = payload.get("item") or {}
    if not shutil.which("ffmpeg"):
        emit("preview", id=it.get("id"), error="执行端没装 ffmpeg")
        return "ok"
    tmpd = tempfile.mkdtemp(prefix="media-preview-")
    out = os.path.join(tmpd, "p.webp")
    try:
        err, fresh = "", None
        url, key, spec = it.get("media_url") or "", it.get("decode_key") or "", it.get("preview_spec") or ""
        if url and key:
            err = render_preview(ctx, _play_url(ctx, url, key, spec), it.get("duration"), out)
        if not (url and key) or err:
            params = {"oid": it.get("key")}
            if it.get("nonce_id"):
                params["nid"] = it["nonce_id"]
            inner = wx_call(ctx, "/api/channels/feed/profile", params)
            obj = (inner or {}).get("object") or inner
            fresh = feed_to_item(obj) if isinstance(obj, dict) else None
            if not fresh or not fresh.get("media_url"):
                emit("preview", id=it.get("id"), error="取不到视频地址（作品可能已删除或设为私密）")
                return "ok"
            err = render_preview(ctx, _play_url(ctx, fresh["media_url"], fresh["decode_key"],
                                                fresh["preview_spec"]), fresh.get("duration"), out)
        if err:
            emit("preview", id=it.get("id"), error=err, fresh=fresh)
            return "ok"
        with open(out, "rb") as f:
            data = base64.b64encode(f.read()).decode("ascii")
        emit("preview", id=it.get("id"), webp=data, fresh=fresh)
        return "ok"
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


def cmd_download(ctx: Ctx, payload):
    items = payload.get("items") or []
    if not items:
        return "ok"
    _, avail = wx_status(ctx)
    emit("wx_status", available=avail)
    if not avail:
        for it in items:
            emit("item_failed", id=it["id"], retryable=True, error=WX_PAGE_MSG)
        return "ok"
    download_wx_batch(ctx, items)
    return "ok"


def download_wx_batch(ctx: Ctx, items: list):
    """最多 `wx_parallel` 个任务同时交给 ltaoo；它自己有并发控制，这里只是别一次塞满。"""
    queue = list(items)
    active: dict[int, dict] = {}
    started: dict[int, float] = {}
    last_change: dict[int, tuple] = {}
    par = max(1, int(ctx.cfg["wx_parallel"]))
    while queue or active:
        ctx.check()
        while queue and len(active) < par:
            it = queue.pop(0)
            tid = wx_create_task(ctx, it)
            if tid:
                active[tid] = it
                started[tid] = time.monotonic()
                with ctx.lock:
                    ctx.wx_tasks.add(tid)
        if not active:
            continue
        _sleep(ctx, 2)
        for tid, it in list(active.items()):
            resp = http_json(ctx, "GET", "/api/v1/download_task/list", params={"task_id": tid}, timeout=15)
            ok, task, err = ltaoo_payload(resp)
            if not ok or not isinstance(task, dict):
                continue
            st = parse_task_status(task)
            sig = (st["status"], st["downloaded"])
            if last_change.get(tid, (None,))[0:2] != sig:
                last_change[tid] = (*sig, time.monotonic())
            if st["finished"]:
                if st["ok"] and st["path"] and not os.path.exists(local_path(st["path"])):
                    # ltaoo 说完成了但文件不在（去重回了旧任务、文件又被删过）：别记成「已下载」
                    emit("item_failed", id=it["id"], error="下载器报告完成，但文件不存在：" + st["path"],
                         retryable=True)
                elif st["ok"]:
                    emit("item_done", id=it["id"], path=st["path"], size=st["total"] or None)
                else:
                    emit("item_failed", id=it["id"], error=st["error"] or f"ltaoo 任务状态 {st['status']}",
                         retryable=True)
                del active[tid]
                with ctx.lock:
                    ctx.wx_tasks.discard(tid)
                continue
            emit("progress", id=it["id"], pct=st["pct"], speed=st["speed"],
                 downloaded=st["downloaded"], total=st["total"] or None, eta=None)
            idle = time.monotonic() - last_change[tid][2]
            if idle > float(ctx.cfg["wx_task_timeout"]) or (
                    st["status"] == TASK_PAUSED and idle > 120):
                emit("item_failed", id=it["id"], retryable=True,
                     error=f"ltaoo 任务 {tid} 超过 {int(idle)} 秒没有进展（状态 {st['status']}）")
                del active[tid]
                with ctx.lock:
                    ctx.wx_tasks.discard(tid)


def _stale_finished_task(ctx: Ctx, resp):
    """create 被去重（「Skipped existing download task」）且那条旧任务已完成、文件却不在了 → 返回它的 id。

    ltaoo 按「feed id_规格」去重：同一作品同一规格下过一次，以后 create 只回旧任务 id，
    不会重下 —— 文件被删了或想重下时会静默「成功」却没有文件。
    """
    ok, data, _ = ltaoo_payload(resp)
    if not ok:
        return None
    tasks = (data or {}).get("tasks") or []
    t0 = tasks[0] if tasks else {}
    tid = (t0.get("data") or {}).get("id")
    if not tid or "existing" not in str(t0.get("msg") or "").lower():
        return None
    try:
        r = http_json(ctx, "GET", "/api/v1/download_task/list", params={"task_id": tid}, timeout=15)
        ok2, d2, _ = ltaoo_payload(r)
        # 带 task_id 时 data 就是那条任务本身；保险起见也认列表形态
        rows = [d2] if isinstance(d2, dict) and d2.get("id") == tid else \
            [t for t in ((d2 or {}).get("list") or []) if t.get("id") == tid]
    except Exception:
        return None
    if not rows or rows[0].get("status") != TASK_DONE:
        return None   # 还在下 / 暂停中：交给后面的进度轮询
    paths = [f.get("file_path") for f in rows[0].get("files") or [] if f.get("file_path")]
    if paths and all(os.path.exists(local_path(p)) for p in paths):
        return None
    return int(tid)


def wx_create_task(ctx: Ctx, it: dict):
    """先取最新的 feed（检测时拿到的 CDN 链接带 token，会过期），再建 ltaoo 任务。"""
    emit("item_start", id=it["id"])
    try:
        params = {"oid": it["key"]}
        if it.get("nonce_id"):
            params["nid"] = it["nonce_id"]
        inner = wx_call(ctx, "/api/channels/feed/profile", params)
        obj = (inner or {}).get("object") or inner
        if not isinstance(obj, dict) or not obj.get("id"):
            raise RuntimeError("feed/profile 没有返回视频对象（可能已被删除或设为私密）")
        body = {"objects": [{
            "platform": "wxchannels",
            "content": obj,
            # 每个作者一个子目录，ltaoo 那一侧的绝对路径（见 join_dir）。
            "download_dir": join_dir(wx_root(ctx),
                                     safe_name(it.get("source_name") or it.get("author") or "未分类", 60)),
            # 不传的话文件名是「feed id_规格.mp4」，一堆数字没法认。ltaoo 会在后面补 `_<规格>`。
            "filename": wx_filename(obj),
            "auto_start": True,
            # 显式要最宽的一档（见 pick_download_spec：original 在这版 ltaoo 上常常给最小档）
            "config": {"existing_action": "skip", "spec": pick_download_spec(_media0(obj).get("spec"))},
        }]}
        resp = http_json(ctx, "POST", "/api/v1/download_task/create", body=body, timeout=40)
        stale = _stale_finished_task(ctx, resp)
        if stale:
            # ltaoo 按「feed id_规格」去重：以前下过（文件已删 / 换了目录）时 create 只回旧任务，
            # 不会重下。删掉旧任务再建一次。
            http_json(ctx, "POST", "/api/v1/download_task/delete", body={"task_ids": [stale]}, timeout=20)
            resp = http_json(ctx, "POST", "/api/v1/download_task/create", body=body, timeout=40)
        ok, data, err = ltaoo_payload(resp)
        if not ok:
            raise RuntimeError(err)
        tasks = (data or {}).get("tasks") or []
        t0 = tasks[0] if tasks else {}
        if t0.get("code") not in (0, None):
            raise RuntimeError(str(t0.get("msg") or "创建任务失败"))
        tid = (t0.get("data") or {}).get("id") or ((data or {}).get("ids") or [None])[0]
        if not tid:
            raise RuntimeError("ltaoo 没返回任务 id：" + json.dumps(data, ensure_ascii=False)[:300])
        return int(tid)
    except Stopped:
        raise
    except Exception as e:
        emit("item_failed", id=it["id"], error=str(e)[:400], retryable=True)
        return None


def _running_pid(lane: str):
    try:
        with open(pidfile(lane)) as f:
            pid = int(f.read().strip() or 0)
    except (OSError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    return pid


def cmd_stop(ctx: Ctx, payload):
    """停一条车道（payload.lane），不给就两条都停。"""
    lanes = [payload["lane"]] if payload.get("lane") in ("read", "dl") else ["read", "dl"]
    any_ = False
    for lane in lanes:
        pid = _running_pid(lane)
        if not pid:
            continue
        any_ = True
        os.kill(pid, signal.SIGTERM)
        for _ in range(40):
            time.sleep(0.25)
            if not _running_pid(lane):
                emit("log", msg=f"已停止 {lane}（pid {pid}）")
                break
        else:
            os.kill(pid, signal.SIGKILL)
            emit("log", msg=f"强制结束 {lane}（pid {pid}）")
    if not any_:
        emit("log", msg="没有正在运行的任务")
    return "ok"


COMMANDS = {
    "ping": cmd_ping,
    "search_wx": cmd_search_wx,
    "scan": cmd_scan,
    "collect": cmd_collect,
    "preview": cmd_preview,
    "download": cmd_download,
    "stop": cmd_stop,
}



def _cleanup(ctx: Ctx):
    with ctx.lock:
        kids = list(ctx.children)
        tids = list(ctx.wx_tasks)
    for p in kids:
        _killpg(p)
    for tid in tids:
        try:
            http_json(ctx, "POST", "/api/v1/download_task/pause", body={"task_ids": [tid]}, timeout=5)
        except Exception:
            pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else ""
    if cmd not in COMMANDS:
        emit("end", status="failed", error=f"未知命令 {cmd!r}")
        return 2
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError as e:
        emit("end", status="failed", error=f"stdin 不是 JSON: {e}")
        return 2
    ctx = Ctx(payload.get("config") or {})

    lane = LANES.get(cmd)
    if lane:
        other = _running_pid(lane)
        if other and other != os.getpid():
            emit("end", status="failed", error=f"已有任务在跑（pid {other}）")
            return 1
        os.makedirs(AGENT_HOME, exist_ok=True)
        with open(pidfile(lane), "w") as f:
            f.write(str(os.getpid()))

        def _on_signal(signum, _frame):
            # SIGTERM = 面板点了「停止」；SIGHUP = ssh 断了（服务器重启 / 断网）。
            # 两种都要把 ffmpeg 进程组和 ltaoo 任务收掉，不能留孤儿在后台继续写盘。
            ctx.stop.set()

        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGHUP, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
        watcher = threading.Thread(target=lambda: (ctx.stop.wait(), _cleanup(ctx)), daemon=True)
        watcher.start()

        # 不带 tty 的 ssh 会话断开时，远端进程**不一定**收到 SIGHUP（sshd 只是关掉管道），
        # 而 agent 在等 ltaoo 任务时可能很久都不写 stdout、发现不了断管。
        # 所以再加一道：父进程（sshd 会话）没了 → 被 init 收养 → ppid 变了 → 停。
        ppid0 = os.getppid()

        def _orphan_watch():
            while not ctx.stop.wait(2):
                if os.getppid() != ppid0:
                    ctx.stop.set()

        threading.Thread(target=_orphan_watch, daemon=True).start()

    status, error = "ok", None
    try:
        status = COMMANDS[cmd](ctx, payload) or "ok"
    except Stopped:
        status = "stopped"
    except BrokenPipeError:
        ctx.stop.set()
        _cleanup(ctx)
        return 1
    except Exception as e:  # noqa: BLE001 —— 任何异常都要变成 end 事件，服务器才有话可说
        status, error = "failed", f"{type(e).__name__}: {e}"[:500]
    finally:
        if lane:
            if ctx.stop.is_set():
                _cleanup(ctx)
            try:
                if _running_pid(lane) == os.getpid():
                    os.unlink(pidfile(lane))
            except OSError:
                pass
    try:
        emit("end", status=status, error=error, at=datetime.now(timezone.utc).isoformat())
    except BrokenPipeError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())