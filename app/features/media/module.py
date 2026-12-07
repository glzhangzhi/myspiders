"""视频号下载：盯作者、按互动排序筛作品、下载到执行端（开着电脑微信的 Linux 桌面）。见 docs/media.md。"""

from apscheduler.triggers.interval import IntervalTrigger

from app.core.module import Job, LegacyPage, Module, NavItem
from app.core.paths import DASHBOARD_DIR
from app.core.settings import settings
from app.features.media.router import router
from app.features.media.service import recover_on_startup, scheduled_scan


def _jobs():
    # 只**检测**不下载（下载永远只在面板点按钮之后发生）。执行端关机是常态 —— 离线静默跳过。
    m = settings.media_scan_interval_minutes
    return [Job(
        spider_id="media_scan",
        name="视频号新作品检测",
        func=scheduled_scan,
        trigger=IntervalTrigger(minutes=m),
        description=(
            f"每 {m} 分钟经 ssh 让执行端看一眼每个作者的最新几页，新作品记为「待筛」"
            "（不自动下载；已检测过的作者有新作品才推 low）。\n"
            "执行端关着就跳过；还需要电脑微信里打开着视频号页面。"
        ),
        category="media",
        schedule=f"每 {m} 分钟（仅执行端开机时）",
    )]



def _load():
    # 一次性数据迁移 + 上次进程退出时还在跑的下载：条目退回待下载、运行记为中断
    recover_on_startup()


MODULE = Module(
    id="media", title="下载",
    routers=[router], jobs=_jobs, on_load=_load,
    nav=[NavItem("media", "下载", "📥", group="collect", order=40, legacy_url="/legacy/media")],
    legacy_pages=[LegacyPage("/legacy/media", DASHBOARD_DIR / "media.html", "媒体下载页面")],
)
