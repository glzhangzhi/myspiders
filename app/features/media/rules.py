"""媒体下载的纯规则（无 IO，有测试）。

1. **来源输入怎么认** —— 用户往框里粘 `v2_…@finder` 或昵称。
2. **作品状态** —— 一个作品一条记录，状态只由机主的动作改变（检测/抓取只补元数据）。
3. **「最值得下载」怎么排** —— `rank_works`。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

WX_USERNAME_RE = re.compile(r"^v2_[0-9a-z]+@finder$", re.I)


@dataclass
class ParsedSource:
    platform: str          # 只有 "wx"
    key: str               # finder username（未解析时为 ""）
    input: str             # 规整后的输入：昵称或 username
    error: Optional[str] = None


def parse_source_input(platform: str, raw: str) -> ParsedSource:
    raw = (raw or "").strip()
    if platform != "wx":
        return ParsedSource(platform, "", raw, f"未知平台 {platform!r}")
    if not raw:
        return ParsedSource("wx", "", "", "请输入视频号昵称或 v2_…@finder")
    if WX_USERNAME_RE.match(raw):
        return ParsedSource("wx", raw, raw)
    if raw.startswith("http"):
        return ParsedSource("wx", "", raw, "视频号请填作者昵称（或 v2_…@finder），不要填视频链接")
    return ParsedSource("wx", "", raw)


def source_id(platform: str, key: str) -> str:
    return f"{platform}:{key}"


def item_id(platform: str, key: str) -> str:
    return f"{platform}:{key}"


def pick_exact_candidate(keyword: str, candidates: list[dict]) -> Optional[dict]:
    """昵称**完全一致且只有一个**才自动绑定；否则交给人挑。

    搜「龙虾」会返回「我不叫龙虾.」「辣个龙虾…」—— 模糊匹配自动选第一个，
    就会静默地盯错人，而检测结果看起来一切正常。
    """
    kw = (keyword or "").strip()
    exact = [c for c in candidates or [] if (c.get("nickname") or "").strip() == kw]
    return exact[0] if len(exact) == 1 else None


# ── 作品状态 ─────────────────────────────────────────────────────────────
#
#   new ──「下载所选」──▶ pending ──▶ downloading ──▶ done / failed
#    │                                  失败可重试 ↺
#    └──「忽略所选」──▶ ignored ──「恢复」──▶ new
#
# **只有 new 进「筛选作品」的排序**。机主下过的、排着队的、忽略的都不再参与计算 ——
# 下次筛同一个作者，看到的只剩还没表过态的作品。
NEW, IGNORED = "new", "ignored"
PENDING, DOWNLOADING, DONE, FAILED = "pending", "downloading", "done", "failed"
ITEM_STATUSES = (NEW, PENDING, DOWNLOADING, DONE, FAILED, IGNORED)


# ── 「最值得下载」───────────────────────────────────────────────────────────
#
# 只在**同一个作者内部**比：不同作者的粉丝量差几个数量级，绝对数没有可比性。
#
# 1. 每项互动取 log1p，减去该作者全部作品在这一项上的中位数 → 「比这个作者的典型作品
#    高多少」（log 尺度：+0.69 ≈ 2 倍）。log 是因为互动数长尾，一条爆款的绝对数会把
#    其余全压成 0。
# 2. 四项加权：转发、❤（公开的「推荐」，会出现在好友的视频号里）最能说明「值得留」，
#    👍 次之，评论受话题性影响大、权重最低。
# 3. 发布不满 7 天的作品互动还没长完，按 √(天数/7) 折算回「长满」的量再比，
#    不然新作品永远垫底。
# 4. 新近加分：exp(-年龄/1 年) × 0.3，最多 +0.3（≈ 互动高 35%）—— 同样受欢迎时偏新的。
#
# 展示用的「分」是综合值在该作者全部作品中的百分位（0–100），「×2.3」是互动部分换回倍数。
RANK_WEIGHTS = {"forward_count": 0.3, "fav_count": 0.3, "like_count": 0.25, "comment_count": 0.15}
RECENCY_WEIGHT = 0.3
RECENCY_DAYS = 365.0
MATURE_DAYS = 7.0


def _median(vals: list[float]) -> float:
    v = sorted(vals)
    n = len(v)
    if not n:
        return 0.0
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _age_days(published, now: datetime) -> Optional[float]:
    if not isinstance(published, datetime):
        return None
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    return max(0.0, (now - published).total_seconds() / 86400)


def has_stats(w: dict) -> bool:
    return any(w.get(k) is not None for k in RANK_WEIGHTS)


def rank_works(works: list[dict], now: Optional[datetime] = None) -> list[dict]:
    """给一个作者的作品打分，返回 [{**work, score, boost, eng, recency}]，按综合值降序。

    works 传这个作者的**全部**作品（含已下载、已忽略的）：中位数和百分位以全集为基准，
    分数才不会因为机主筛掉了一批而漂移。要展示哪些由调用方再按状态过滤。
    没有互动数据的（还没抓过）排在最后，score=None。
    """
    now = now or datetime.now(timezone.utc)
    stat = [w for w in works if has_stats(w)]
    adj: dict[int, dict[str, float]] = {}
    for w in stat:
        age = _age_days(w.get("published_at"), now)
        mature = math.sqrt(min(1.0, max(age if age is not None else MATURE_DAYS, 0.25) / MATURE_DAYS))
        adj[id(w)] = {k: math.log1p(max(0, int(w.get(k) or 0)) / mature) for k in RANK_WEIGHTS}
    med = {k: _median([a[k] for a in adj.values()]) for k in RANK_WEIGHTS}

    scored = []
    for w in stat:
        eng = sum(wt * (adj[id(w)][k] - med[k]) for k, wt in RANK_WEIGHTS.items())
        age = _age_days(w.get("published_at"), now)
        rec = math.exp(-age / RECENCY_DAYS) if age is not None else 0.0
        scored.append((eng + RECENCY_WEIGHT * rec, eng, rec, w))
    combos = sorted(c[0] for c in scored)
    n = len(combos)

    def pct(x: float) -> int:
        lo = sum(1 for c in combos if c < x)
        eq = sum(1 for c in combos if c == x)
        return round(100 * (lo + 0.5 * eq) / n) if n else 0

    out = [{**w, "score": pct(c), "boost": round(math.exp(e), 2), "eng": round(e, 3), "recency": round(r, 3),
            "_combo": c} for c, e, r, w in scored]
    out.sort(key=lambda x: (-x["_combo"], -(_ts(x.get("published_at")))))
    for x in out:
        x.pop("_combo", None)
    rest = [{**w, "score": None, "boost": None, "eng": None, "recency": None} for w in works if not has_stats(w)]
    rest.sort(key=lambda x: -(_ts(x.get("published_at"))))
    return out + rest


def _ts(v) -> float:
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).timestamp()
    return 0.0


# ── 作者标签（机主自己打，如「热舞」「AI」）─────────────────────────────

TAG_MAX_LEN = 20
TAGS_MAX = 12


def normalize_tags(tags) -> list[str]:
    """去首尾空白和 #、合并内部空白、截断，按首次出现去重（不分大小写），最多 TAGS_MAX 个。"""
    out: list[str] = []
    seen: set[str] = set()
    for t in tags or []:
        t = re.sub(r"\s+", " ", str(t or "")).strip().lstrip("#＃").strip()[:TAG_MAX_LEN]
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
        if len(out) >= TAGS_MAX:
            break
    return out

