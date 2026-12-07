"""视频号下载：输入识别 + 「最值得下载」排序 + 「检测不覆盖已有状态」。

    .venv/bin/pytest tests/test_media_rules.py -v
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.features.media import rules as R


# ── 输入识别 ─────────────────────────────────────────────────────────────

def test_wx_username_recognised():
    p = R.parse_source_input("wx", "  v2_060000231003b20faec8c4e48e1dc3ddcd03ec3cb077bb11b3c6c9a42ee3cea8073a64e6e2bd@finder ")
    assert p.key.endswith("@finder") and not p.error


def test_wx_nickname_kept_unresolved():
    p = R.parse_source_input("wx", "我不叫龙虾.")
    assert p.key == "" and p.input == "我不叫龙虾." and not p.error


def test_wx_rejects_links():
    assert R.parse_source_input("wx", "https://weixin.qq.com/sph/AbC").error


def test_non_wx_platform_rejected():
    assert R.parse_source_input("yt", "https://www.youtube.com/playlist?list=PLx").error


# ── 昵称匹配 ─────────────────────────────────────────────────────────────

def test_pick_exact_only_when_unique():
    cands = [{"nickname": "我不叫龙虾.", "username": "a"}, {"nickname": "辣个龙虾", "username": "b"}]
    assert R.pick_exact_candidate("我不叫龙虾.", cands)["username"] == "a"
    assert R.pick_exact_candidate("龙虾", cands) is None, "模糊匹配不能自动选，会静默盯错人"
    dup = cands + [{"nickname": "我不叫龙虾.", "username": "c"}]
    assert R.pick_exact_candidate("我不叫龙虾.", dup) is None


# ── 检测不改已有状态（repo 的 upsert_found 用假集合跑）────────────────────

class _FakeResult:
    def __init__(self, upserted_id):
        self.upserted_id = upserted_id


class _FakeItems:
    """只实现 upsert_found 用到的 update_one(filter, {$set, $setOnInsert}, upsert=True)。"""

    def __init__(self):
        self.docs: dict[str, dict] = {}

    def update_one(self, flt, upd, upsert=False):
        _id = flt["_id"]
        if _id in self.docs:
            self.docs[_id].update(upd.get("$set", {}))
            return _FakeResult(None)
        doc = {"_id": _id, **upd.get("$setOnInsert", {}), **upd.get("$set", {})}
        self.docs[_id] = doc
        return _FakeResult(_id)


def _repo_with_fake():
    from app.features.media.repo import MediaRepo
    repo = MediaRepo.__new__(MediaRepo)
    repo.items = _FakeItems()
    return repo


def test_rescan_never_resets_status():
    """机主下过的、忽略的，再被检测 / 抓取看到也不能打回「待筛」—— 那等于又进排序。"""
    repo = _repo_with_fake()
    src = {"_id": "wx:a", "platform": "wx", "name": "作者"}
    found = [{"key": "v1", "title": "t1", "like_count": 1}, {"key": "v2", "title": "t2"}]
    assert repo.upsert_found(src, found) == 2
    assert repo.items.docs["wx:v1"]["status"] == R.NEW
    repo.items.docs["wx:v1"]["status"] = R.DONE
    repo.items.docs["wx:v2"]["status"] = R.IGNORED
    n = repo.upsert_found(src, [{"key": "v1", "title": "t1-new", "like_count": 9}, {"key": "v2", "title": "t2"},
                                {"key": "v3", "title": "t3"}])
    assert n == 1
    assert repo.items.docs["wx:v1"]["status"] == R.DONE
    assert repo.items.docs["wx:v1"]["title"] == "t1-new" and repo.items.docs["wx:v1"]["like_count"] == 9
    assert repo.items.docs["wx:v2"]["status"] == R.IGNORED
    assert repo.items.docs["wx:v3"]["status"] == R.NEW


def test_missing_stats_do_not_overwrite():
    repo = _repo_with_fake()
    src = {"_id": "wx:a", "platform": "wx"}
    repo.upsert_found(src, [{"key": "v1", "like_count": 50, "fav_count": 7}])
    repo.upsert_found(src, [{"key": "v1", "like_count": None}])
    assert repo.items.docs["wx:v1"]["like_count"] == 50 and repo.items.docs["wx:v1"]["fav_count"] == 7


def test_upsert_ignores_items_without_key():
    repo = _repo_with_fake()
    assert repo.upsert_found({"_id": "wx:a", "platform": "wx"}, [{"key": ""}, {}]) == 0


# ── 「最值得下载」───────────────────────────────────────────────────────────

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _w(key, like=0, fav=0, fwd=0, cmt=0, days=100, status=R.NEW):
    return {"_id": f"wx:{key}", "key": key, "status": status, "like_count": like, "fav_count": fav,
            "forward_count": fwd, "comment_count": cmt, "published_at": NOW - timedelta(days=days)}


def _order(ws):
    return [w["key"] for w in R.rank_works(ws, NOW)]


def test_more_engagement_ranks_higher():
    ws = [_w("low", 10, 10, 10, 10), _w("high", 1000, 1000, 1000, 100), _w("mid", 100, 100, 100, 10)]
    assert _order(ws) == ["high", "mid", "low"]


def test_one_viral_number_does_not_dominate():
    """log 尺度：只有点赞爆、其余平平的，不该压过四项都高一个量级的。"""
    ws = [_w("likes_only", like=100000, fav=10, fwd=10, cmt=10),
          _w("all_round", like=2000, fav=2000, fwd=2000, cmt=200),
          _w("base", 100, 100, 100, 10)]
    assert _order(ws)[0] == "all_round"


def test_recency_breaks_ties():
    ws = [_w("old", 100, 100, 100, 10, days=900), _w("new", 100, 100, 100, 10, days=30)]
    assert _order(ws) == ["new", "old"]


def test_young_video_not_penalised():
    """发布 1 天、互动已有老作品的一半 —— 长满一周会更高，不该排在老作品后面。"""
    ws = [_w("day1", 500, 500, 500, 50, days=1), _w("old", 1000, 1000, 1000, 100, days=200)]
    assert _order(ws)[0] == "day1"


def test_score_is_percentile_within_author():
    ws = [_w(str(i), like=10 * (i + 1), fav=10 * (i + 1), fwd=10 * (i + 1)) for i in range(10)]
    r = R.rank_works(ws, NOW)
    assert r[0]["score"] > 90 and r[-1]["score"] < 10
    assert all(0 <= x["score"] <= 100 for x in r)
    assert r[0]["boost"] > 1 > r[-1]["boost"]


def test_baseline_uses_all_statuses():
    """下载 / 忽略一批后，剩下作品的分数不能漂：基准是作者的全部作品。"""
    ws = [_w(str(i), like=10 * (i + 1), fav=10 * (i + 1)) for i in range(10)]
    before = {w["key"]: w["score"] for w in R.rank_works(ws, NOW)}
    for w in ws[5:]:
        w["status"] = R.DONE
    after = {w["key"]: w["score"] for w in R.rank_works(ws, NOW)}
    assert before == after


def test_works_without_stats_go_last():
    ws = [{"_id": "wx:x", "key": "x", "status": R.NEW, "published_at": NOW}, _w("a", 1, 1, 1, 1)]
    r = R.rank_works(ws, NOW)
    assert [w["key"] for w in r] == ["a", "x"] and r[1]["score"] is None


def test_empty_and_naive_datetimes():
    assert R.rank_works([], NOW) == []
    w = _w("a", 5, 5, 5, 5)
    w["published_at"] = w["published_at"].replace(tzinfo=None)  # Mongo 读出来是 naive UTC
    assert R.rank_works([w], NOW)[0]["score"] == 50


def test_normalize_tags():
    """作者标签：去空白和 #、不分大小写去重、截断、限个数。"""
    assert R.normalize_tags([" 热舞 ", "#AI", "ai", "", None, "热舞", "＃  古风  汉服 "]) == ["热舞", "AI", "古风 汉服"]
    assert R.normalize_tags(None) == []
    assert R.normalize_tags(["x" * 50]) == ["x" * R.TAG_MAX_LEN]
    assert len(R.normalize_tags([str(i) for i in range(30)])) == R.TAGS_MAX
