"""媒体下载的配置项（环境变量名与字段名相同，大小写不敏感）。

由 app.core.settings 自动合并进全局 `settings`，读取方式不变：`settings.<字段>`。
"""

from pydantic import BaseModel


class MediaSettings(BaseModel):
    # ── 视频号下载 ──────────────────────────────────────────────────────
    # 执行端是一台开着电脑版微信的 Linux 桌面（普通用户、无需 sudo）：服务器经 ssh 把
    # deploy/media-agent/media_agent.py 推过去再跑。视频号没有对外接口，作者主页只能借
    # 电脑微信的登录态拿（ltaoo/wx_channels_download 的本地 API），所以**检测只在执行端
    # 开着、微信里开着视频号时发生**，否则静默跳过。详见 docs/media.md。
    media_agent_host: str = ""                      # ssh 目标（别名或 user@host）；空 = 未配置（静默跳过）
    media_agent_python: str = "python3"             # 执行端的系统 python（agent 只用标准库）
    # 远端路径里的 `~` 由远端 shell 展开（push_agent / run_once 都不加引号），别写成带空格的路径
    media_agent_path: str = "~/.local/share/media-agent/agent.py"
    media_ltaoo_url: str = "http://127.0.0.1:2022"  # ltaoo 与 agent 在同一台机器
    # 下载目录，按 ltaoo 那一侧写：Linux 版写 Linux 路径（可用 ~）；Windows 版 ltaoo + WSL 里的 agent
    # 写 Windows 路径（如 D:\Videos），agent 查文件时自己换成 /mnt/d/...
    media_wx_root: str = "~/Videos/视频号"
    media_scan_interval_minutes: int = 30
    media_min_free_gb: float = 20.0                 # 执行端磁盘低于此值拒绝开始下载
    media_ntfy_topic: str = "media"
