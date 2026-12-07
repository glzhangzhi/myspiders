"""执行端上跑的 media agent 的纯函数。

agent 在 `deploy/media-agent/`（不是 app 包），用 importlib 按路径加载。
fixtures 里的 ltaoo 响应取自其 OpenAPI 文档的示例（docs/public/openapi/），
真机校准后有出入就以真机为准更新 fixture。

    .venv/bin/pytest tests/test_media_agent.py -v
"""

from __future__ import annotations

import ast
import importlib.util
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
AGENT = ROOT / "deploy" / "media-agent" / "media_agent.py"
FIX = ROOT / "tests" / "fixtures" / "media"


def _load():
    spec = importlib.util.spec_from_file_location("media_agent_under_test", AGENT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


A = _load()


def fx(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ── 只用标准库 ───────────────────────────────────────────────────────────

def test_agent_imports_only_stdlib():
    """它跑在执行端的系统 python 里。多一个三方依赖 = 那边多一步部署，
    忘了装就是一次「agent 意外退出」的静默故障。"""
    tree = ast.parse(AGENT.read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    std = set(sys.stdlib_module_names) | {"__future__"}
    assert mods <= std, f"非标准库依赖：{sorted(mods - std)}"


# ── 文件名 ───────────────────────────────────────────────────────────────

def test_safe_name_replaces_illegal_chars():
    s = A.safe_name('a/b\\c:d*e?f"g<h>i|j')
    assert not any(c in s for c in '/\\:*?"<>|')
    assert s.startswith("a")


def test_safe_name_strips_trailing_dot_and_space():
    assert A.safe_name("abc. . ") == "abc"


def test_safe_name_empty():
    assert A.safe_name("   ") == "untitled"
    assert A.safe_name("\n\t") == "untitled"
    assert A.safe_name("..") == "untitled"


def test_safe_name_truncates_by_chars_not_bytes():
    s = A.safe_name("中" * 200, max_len=80)
    assert s == "中" * 80


def test_safe_name_collapses_whitespace():
    assert A.safe_name("a\n\nb\tc") == "a b c"


# ── 预览 ─────────────────────────────────────────────────────────────────

def test_preview_offsets_spread_over_video():
    assert A.preview_offsets(100) == [10.0, 35.0, 60.0, 85.0]


def test_preview_offsets_short_or_unknown():
    """短片切 4 段会重叠甚至越界（ffmpeg 读到 EOF 只得到空帧），只取开头。"""
    assert A.preview_offsets(5) == [0.0]
    assert A.preview_offsets(None) == [0.0]
    assert A.preview_offsets("x") == [0.0]


def test_pick_preview_spec_smallest():
    specs = [{"fileFormat": "xWT111", "width": 1080}, {"fileFormat": "xWT113", "width": 576},
             {"fileFormat": "xWT112", "width": 720}]
    assert A.pick_preview_spec(specs) == "xWT113"
    assert A.pick_preview_spec([]) == ""
    assert A.pick_preview_spec(None) == ""


def test_pick_download_spec_widest():
    """original 在 Linux 版 ltaoo 上常拿到最小档（2026-12 实测 720 的作品下成 576）。"""
    specs = [{"fileFormat": "xWT113", "width": 576}, {"fileFormat": "xWT111", "width": 720},
             {"fileFormat": "xWT112", "width": 720}]
    assert A.pick_download_spec(specs) == "xWT111"
    assert A.pick_download_spec([]) == "original"
    assert A.pick_download_spec(None) == "original"


def test_stale_finished_task(tmp_path, monkeypatch):
    """ltaoo 按 feed id_规格去重：「Skipped existing」+ 旧任务已完成但文件不在 → 删掉重建；其余不动。"""
    gone, here = tmp_path / "gone.mp4", tmp_path / "here.mp4"
    here.write_bytes(b"x")
    rows = {}
    monkeypatch.setattr(A, "http_json", lambda ctx, m, path, params=None, timeout=0, body=None:
                        {"code": 0, "data": {"list": rows.get(params["task_id"], [])}})

    def created(msg, tid=7):
        return {"code": 0, "data": {"ids": [], "tasks": [{"code": 0, "msg": msg, "data": {"id": tid}}]}}
    skipped = "Skipped existing download task"
    rows[7] = [{"id": 7, "status": A.TASK_DONE, "files": [{"file_path": str(gone)}]}]
    assert A._stale_finished_task(None, created(skipped)) == 7
    rows[7] = [{"id": 7, "status": A.TASK_DONE, "files": [{"file_path": str(here)}]}]
    assert A._stale_finished_task(None, created(skipped)) is None          # 文件还在：真的下过了
    rows[7] = [{"id": 7, "status": A.TASK_DOWNLOADING, "files": []}]
    assert A._stale_finished_task(None, created(skipped)) is None          # 还在下
    assert A._stale_finished_task(None, created("成功")) is None           # 新建的任务
    assert A._stale_finished_task(None, {"code": 1, "msg": "x"}) is None
    # 真机形态：带 task_id 时 data 直接是那条任务
    monkeypatch.setattr(A, "http_json", lambda *a, **k: {"code": 0, "data": {
        "id": 7, "status": A.TASK_DONE, "files": [{"file_path": str(gone)}]}})
    assert A._stale_finished_task(None, created(skipped)) == 7


def test_feed_item_carries_stats_and_media():
    obj = {"id": "9", "objectNonceId": "n", "createtime": 1793543924,
           "likeCount": 365, "favCount": 2355, "forwardCount": 3063, "commentCount": 262,
           "objectDesc": {"description": "x", "media": [{
               "mediaType": 4, "url": "https://cdn/x?a=1", "urlToken": "&token=t", "decodeKey": 123,
               "thumbUrl": "https://cdn/c?token=1", "videoPlayLen": 30,
               "spec": [{"fileFormat": "xWT111", "width": 1080}, {"fileFormat": "xWT113", "width": 576}]}]},
           "contact": {"nickname": "a"}}
    it = A.feed_to_item(obj)
    assert (it["like_count"], it["fav_count"], it["forward_count"], it["comment_count"]) == (365, 2355, 3063, 262)
    assert it["media_url"] == "https://cdn/x?a=1&token=t"
    assert it["decode_key"] == "123" and it["preview_spec"] == "xWT113"
    assert it["cover_url"] == "https://cdn/c?token=1"


def test_feed_item_missing_stats_are_none():
    """没给互动数 ≠ 0：服务器据此不覆盖旧值（不然一次缺数据就把排名打到底）。"""
    it = A.feed_to_item({"id": "9", "objectDesc": {"media": [{"mediaType": 4}]}})
    assert it["like_count"] is None and it["fav_count"] is None


# ── ltaoo 响应 ───────────────────────────────────────────────────────────

def test_feed_list_parsed():
    ok, inner, err = A.ltaoo_payload(fx("ltaoo_feed_list_success.json"))
    assert ok and err is None
    items, last_buffer, has_more, n_raw = A.parse_feed_list(inner)
    assert n_raw == 1 and len(items) == 1
    it = items[0]
    assert it["key"] == "14545102784038246591"
    assert it["nonce_id"]
    assert it["author"] == "我不叫螃蟹."
    assert it["author_id"].endswith("@finder")
    assert it["published_at"] == 1733911369
    assert it["duration"] == 7
    assert has_more is False  # 不满 15 条


def test_feed_list_skips_non_video():
    inner = {"object": [
        {"id": "1", "objectDesc": {"media": [{"mediaType": 2}]}},       # 图文
        {"id": "2", "liveInfo": {"streamUrl": "x"}, "objectDesc": {}},  # 直播
        {"id": "3", "objectDesc": {"mediaType": 9, "media": []}},       # 直播无 media
        {"id": "4", "objectDesc": {"description": "v", "media": [{"mediaType": 4}]}, "contact": {}},
    ], "lastBuffer": "abc"}
    items, lb, has_more, n_raw = A.parse_feed_list(inner)
    assert [i["key"] for i in items] == ["4"]
    assert lb == "abc" and n_raw == 4 and has_more is False


def test_feed_list_has_more_when_full_page():
    obj = {"id": "1", "objectDesc": {"media": [{"mediaType": 4}]}}
    _, _, has_more, _ = A.parse_feed_list({"object": [dict(obj, id=str(i)) for i in range(15)],
                                           "lastBuffer": "x"})
    assert has_more is True


def test_ltaoo_error_envelopes():
    assert A.ltaoo_payload({"code": 400, "msg": "视频号页面未连接"}) == (False, None, "视频号页面未连接")
    ok, _, err = A.ltaoo_payload({"code": 0, "data": {"errCode": -1, "errMsg": "busy"}})
    assert not ok and err == "busy"
    ok, inner, _ = A.ltaoo_payload(fx("ltaoo_task_list_single.json"))
    assert ok and inner["id"] == 44


def test_contacts_parsed():
    ok, inner, _ = A.ltaoo_payload(fx("ltaoo_contact_search_success.json"))
    cs = A.parse_contacts(inner)
    assert [c["nickname"] for c in cs] == ["我不叫螃蟹.", "辣个螃蟹.海鲜店"]
    assert all(c["username"].endswith("@finder") for c in cs)


def test_task_status():
    _, task, _ = A.ltaoo_payload(fx("ltaoo_task_list_single.json"))
    st = A.parse_task_status(task)
    assert st["status"] == 0 and not st["finished"]
    assert st["path"].endswith("example.json")
    done = A.parse_task_status({"status": 5, "size": 100, "downloaded": 100,
                                "files": [{"kind": "video", "file_path": "D:\\x.mp4"}]})
    assert done["finished"] and done["ok"] and done["path"] == "D:\\x.mp4" and done["pct"] == 100.0
    failed = A.parse_task_status({"status": 6, "error": "403"})
    assert failed["finished"] and not failed["ok"] and failed["error"] == "403"


def test_task_create_response_shape():
    """create 的返回里任务 id 在 tasks[0].data.id；部分失败时 tasks[0].code != 0。"""
    ok, data, _ = A.ltaoo_payload(fx("ltaoo_task_create_success.json"))
    assert ok and data["tasks"][0]["data"]["id"] == 42
    ok, data, _ = A.ltaoo_payload(fx("ltaoo_task_create_partial_failure.json"))
    assert ok and data["tasks"][0]["code"] == 400


# ── 翻页判据 ─────────────────────────────────────────────────────────────

def test_paging_does_not_stop_on_pinned_old_video():
    """作者置顶的老视频排在第一页最前面。「遇到已知就停」会让新作品永远检测不到。"""
    known = {"old_pinned"}
    page = ["old_pinned", "new1", "new2"] + [f"n{i}" for i in range(12)]
    assert A.should_continue_paging(page, known) is True


def test_paging_stops_when_page_mostly_known():
    known = {f"k{i}" for i in range(15)}
    assert A.should_continue_paging([f"k{i}" for i in range(15)], known) is False


# ── 真机样本（2026-11-01，ltaoo v260907 的 Windows 版）───────────────────────

def test_real_feed_list_page():
    ok, inner, _ = A.ltaoo_payload(fx("real_feed_list_page.json"))
    items, lb, has_more, n_raw = A.parse_feed_list(inner)
    assert ok and n_raw == 1 and len(items) == 1
    assert items[0]["key"] and items[0]["published_at"]
    assert has_more is True, "真实接口带 continueFlag，应该以它为准而不是数条数"


def test_real_search_failure_is_an_error():
    """微信搜索实测一直回 -70003 JSAPI_JSONPARSE_FAILED。必须被当成错误
    （好让 agent 退回到关注列表），而不是当成「搜到 0 个」。"""
    ok, _, err = A.ltaoo_payload(fx("real_search_failed.json"))
    assert not ok and err == "JSAPI_JSONPARSE_FAILED"


def test_follow_list_and_local_match():
    ok, inner, _ = A.ltaoo_payload(fx("real_follow_list.json"))
    cs, lb, more = A.parse_follow_list(inner)
    assert ok and len(cs) == 3 and lb and more is True
    assert [c["nickname"] for c in A.match_contacts("烤肉小王", cs)] == ["烤肉小王"]
    assert [c["nickname"] for c in A.match_contacts("肉", cs)] == ["烤肉小王", "肉肉先生"]
    assert len(A.match_contacts("", cs)) == 3
    assert A.match_contacts("不存在", cs) == []


def test_real_task_record_mime_kind():
    """真机 files[].kind 是 "video/mp4"，第一版只认 "video" 导致完成后路径为空。"""
    st = A.parse_task_status({"status": 5, "size": 10, "downloaded": 10, "progress": 100, "files": [
        {"kind": "video/mp4", "file_path": "D:\\Downloads\\视频号\\x\\a_.mp4"}]})
    assert st["ok"] and st["path"].endswith("a_.mp4") and st["pct"] == 100.0


def test_progress_from_bytes_not_progress_field():
    st = A.parse_task_status({"status": 2, "size": 2000, "downloaded": 1000, "progress": 0.1})
    assert st["pct"] == 50.0


def test_wx_filename():
    obj = {"id": "123", "createtime": 1793543924,
           "objectDesc": {"description": "今天去爬山了 #户外 #登山\n好累"}}
    name = A.wx_filename(obj)
    assert name.startswith("2026") and "今天去爬山了" in name and "#" not in name and "\n" not in name
    assert A.wx_filename({"id": "123", "objectDesc": {"description": "#只有话题"}}) == "123"


# ── 翻页（2026-11-02：74 个作者全卡在首次检测的 15 条）──────────────────

class _FakeCtx:
    def __init__(self):
        self.cfg = dict(A.DEFAULT_CONFIG)
        self.calls = 0

    def check(self):
        pass


def _fake_pages(monkeypatch, pages):
    """pages: 每页的 feed id 列表；最后一页 continueFlag=0。"""
    ctx = _FakeCtx()
    events = []
    monkeypatch.setattr(A, "emit", lambda ev, **kw: events.append((ev, kw)))
    monkeypatch.setattr(A, "_sleep", lambda c, s: None)
    monkeypatch.setattr(A, "wx_status", lambda c: (True, True))

    def fake_call(c, path, params):
        i = int(params["next_marker"] or 0)
        c.calls += 1
        objs = [{"id": k, "objectDesc": {"media": [{"mediaType": 4}]}, "likeCount": 1} for k in pages[i]]
        last = i == len(pages) - 1
        return {"object": objs, "lastBuffer": "" if last else str(i + 1), "continueFlag": 0 if last else 1,
                "feedsCount": sum(len(p) for p in pages)}

    monkeypatch.setattr(A, "wx_call", fake_call)
    return ctx, events


PAGES = [[f"p{p}_{i}" for i in range(15)] for p in range(5)]


def test_collect_pages_to_the_end_past_known(monkeypatch):
    """「筛选作品」要全集：已知的作品也照翻（它们的互动数要刷新）。每页一个 found。"""
    ctx, events = _fake_pages(monkeypatch, PAGES)
    A.cmd_collect(ctx, {"source": {"id": "wx:a", "key": "a", "known_ids": PAGES[0]}})
    found = [kw for ev, kw in events if ev == "found"]
    assert ctx.calls == 5 and len(found) == 5
    assert sum(len(f["items"]) for f in found) == 75
    assert found[0]["feeds_count"] == 75 and found[-1]["page"] == 5
    done = [kw for ev, kw in events if ev == "collected"][0]
    assert done["exhausted"] is True and done["n"] == 75


def test_scan_stops_on_known(monkeypatch):
    ctx, events = _fake_pages(monkeypatch, PAGES)
    A.cmd_scan(ctx, {"sources": [{"id": "wx:a", "key": "a", "known_ids": PAGES[0] + PAGES[1]}]})
    found = [kw for ev, kw in events if ev == "found"][0]
    assert ctx.calls == 1 and len(found["items"]) == 15


def test_scan_new_author_bounded(monkeypatch):
    """首次检测的作者只看 wx_pages_per_scan 页，全量留给「筛选作品」。"""
    ctx, events = _fake_pages(monkeypatch, PAGES)
    A.cmd_scan(ctx, {"sources": [{"id": "wx:a", "key": "a", "known_ids": []}]})
    found = [kw for ev, kw in events if ev == "found"][0]
    assert ctx.calls == A.DEFAULT_CONFIG["wx_pages_per_scan"] and found["exhausted"] is False


def test_scan_unavailable_reports_every_source(monkeypatch):
    ctx, events = _fake_pages(monkeypatch, PAGES)
    monkeypatch.setattr(A, "wx_status", lambda c: (True, False))
    A.cmd_scan(ctx, {"sources": [{"id": "wx:a", "key": "a"}, {"id": "wx:b", "key": "b"}]})
    errs = [kw for ev, kw in events if ev == "source_error"]
    assert [e["source_id"] for e in errs] == ["wx:a", "wx:b"] and all(e["transient"] for e in errs)
    assert ctx.calls == 0


def test_lanes_cover_long_commands():
    """检测和下载能并行，但同一车道互斥：漏登记的长命令会和自己并发跑两份。"""
    assert set(A.LANES) == {"scan", "collect", "download"}
    assert A.LANES["scan"] == A.LANES["collect"] != A.LANES["download"]
    assert set(A.COMMANDS) == {"ping", "search_wx", "scan", "collect", "preview", "download", "stop"}


def test_local_path_maps_windows_paths_into_wsl():
    a = _load()
    assert a.local_path("D:\\Videos\\作者\\x_xWT111.mp4", native_windows=False) == "/mnt/d/Videos/作者/x_xWT111.mp4"
    assert a.local_path("d:/Videos", native_windows=False) == "/mnt/d/Videos"
    assert a.local_path("D:\\", native_windows=False) == "/mnt/d"
    assert a.local_path("D:\\Videos", native_windows=True) == "D:\\Videos"
    assert a.local_path("/home/u/Videos/a.mp4", native_windows=False) == "/home/u/Videos/a.mp4"
    assert a.local_path("", native_windows=False) == ""


def test_join_dir_keeps_the_ltaoo_side_style():
    a = _load()
    assert a.join_dir("D:\\Videos", "作者") == "D:\\Videos\\作者"
    assert a.join_dir("D:\\Videos\\", "作者") == "D:\\Videos\\作者"
    assert a.join_dir("/srv/v", "作者") == "/srv/v/作者"
    assert not a.is_windows_path("/srv/v") and a.is_windows_path("C:\\x")
