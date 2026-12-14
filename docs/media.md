# 视频号下载

面板「收藏 → 📥 下载」。添加视频号作者 → 点作者看已有作品，点「筛选作品」拉取 TA 的全部作品并按互动数据排出
「最值得下载」→ 勾选「下载所选」或「忽略所选」→ 文件落到执行端的 `<MEDIA_WX_ROOT>/<作者>/`。

**执行端** = 一台开着电脑微信的电脑，服务器 ssh 过去指挥它。只配一台：具体主机写在 `.env` 的
`MEDIA_AGENT_HOST`，代码和文档里不出现。两种形态都支持：

- **Windows**（当前）：Windows 版 ltaoo + 电脑微信，agent 跑在同机 **WSL2**（`networkingMode=mirrored`，
  WSL 的 127.0.0.1 就是 Windows 的）。`MEDIA_WX_ROOT` 写 **Windows 路径**（如 `D:\Videos`），原样交给 ltaoo；
  agent 自己查文件 / 磁盘时换成 `/mnt/d/...`（`local_path`）。库里的 `file_path` 是 Windows 路径。
- **Linux 桌面**：Linux 版 ltaoo，`MEDIA_WX_ROOT` 写 Linux 路径（默认 `~/Videos/视频号`）。

执行端关机时，「下载所选」只把作品放进待下载队列，下次开机后在面板点「开始下载」。

## 架构

```
面板 ─> 服务器 myspider ─ssh─> ~/.local/share/media-agent/agent.py（执行端，纯标准库）
                              ├─ http://127.0.0.1:2022  ltaoo/wx_channels_download（Windows 登录自启 / Linux 用户级 systemd）
                              └─ ffmpeg（只做预览动图）
```

| 组件 | 在哪 | 说明 |
|---|---|---|
| `app/features/media/service.py` | 服务器 | 编排：检测 / 抓取 / 预览 / 下载 / 停止；read、dl 两条车道各一把非阻塞锁 |
| `app/features/media/agent_client.py` | 服务器 | ssh 传输；每次长任务前把 agent **推过去覆盖** |
| `app/features/media/rules.py` | 服务器 | 纯规则：输入识别、**排序**（`rank_works`）、状态集合 |
| `app/features/media/repo.py` | 服务器 | `media_sources` / `media_items` / `media_runs`；`migrate()` 启动时跑 |
| `deploy/media-agent/media_agent.py` | 仓库 → 执行端 | 唯一一份。那边的 `agent.py` 只是缓存 |
| `deploy/media-agent/setup_windows.sh` | 执行端（WSL） | Windows 执行端一次性准备（幂等） |
| `deploy/media-agent/setup_media_agent.sh` | 执行端 | Linux 执行端一次性准备（幂等、**不要 sudo**） |

**为什么检测只在执行端开着时发生**：视频号没有对外接口能列出某个作者的作品。ltaoo 让电脑版微信
打开视频号页面，再借那个页面的登录态调接口。服务器自己做不到，所以每 30 分钟 ssh 过去问一次，
**连不上就静默跳过**（关机是常态，不是故障，不推送、不报红）。

**为什么用 ltaoo**：有完整的本地 HTTP API（`/api/channels/*`、`/api/v1/download_task/*`，
OpenAPI 在其仓库 `docs/public/openapi/`），解密也由它做；Windows / Linux 都有。

## 日常使用：视频号页面要一直开着

「视频号页面已连接」= 微信里的视频号页面和下载器之间有一条活的连接（ltaoo 的 `Available()` 就是
「当前连着的页面数 > 0」）。抓取、检测、取作品详情全都**借这个页面调接口**；下载时每个作品开始前也要先
经它取一次最新的 `feed/profile`（CDN 链接带 token 会过期）。所以：

- 视频号窗口**关掉**＝断开：筛选立刻失败；下载中关掉，已经开始的那几个会下完，还没开始的会失败
  （可重试，「全部重试」即可）；每 30 分钟的新作品检测也会跳过。
- 窗口最小化、切到别的程序不影响（页面还在）。
- 都弄完了再关。

## 一次性准备：Windows 执行端

1. 前提：WSL2 开 `networkingMode=mirrored`，WSL 里有 `python3`、`ffmpeg`、`openssl`，服务器能 ssh 进 WSL。
2. 在服务器上：`ssh <执行端> 'bash -s -- "<下载目录>"' < deploy/media-agent/setup_windows.sh`
   （下载目录是 Windows 路径，与 `MEDIA_WX_ROOT` 一致）。做的事：
   - 校验 sha256 后放 ltaoo **safe 版**到 `%LOCALAPPDATA%\wx_video_download\`（safe = 不加 UPX 壳的同一程序，少被杀软误报）；
   - 生成**名称受限 CA**（同下文 Linux 那张，只能签 qq.com），`certutil -user -addstore Root` 装进**当前用户**
     根存储（Windows 弹一次「安全警告」，点「是」）；`config.yaml` 里 `cert.*` 指向它、`skipInstallRootCert: true`，
     `download.dir` = 下载目录；
   - **只代理微信**：`proxy.system: false`（ltaoo 不再设全局系统代理），改设当前用户的「使用设置脚本」=
     `http://127.0.0.1:2024/wx.pac`，PAC 只把 `channels.weixin.qq.com`、`res.wx.qq.com` 交给 `127.0.0.1:2023`，
     其余 `DIRECT`（见下）；
   - 启动文件夹放一个 `.vbs`：登录后**无窗口**启动 PAC 服务（`pac\pac-server.ps1`）和下载器，并立即启动一次。
3. 电脑微信里打开一次视频号（已开着就关掉重开），面板顶栏「视频号页面已连接」变绿即可。
4. `.env`：`MEDIA_AGENT_HOST=<WSL 的 ssh 别名>`、`MEDIA_AGENT_PATH=<WSL 里的绝对路径>`、`MEDIA_WX_ROOT=<Windows 路径>`，重启 myspider。

### Windows 上也只代理微信（PAC）

以前 Windows 版 ltaoo 自己设**全局系统代理** `127.0.0.1:2023`：MITM 只拦视频号域名，但整台机器的浏览器、
Spotify 等全部流量都要先穿过它，它一卡全机网页都慢（2026-12-13 机主 Chrome 打开面板很慢时，系统代理就是它）。
现在和 Linux 一样走 PAC：

- PAC 是 `"PROXY 127.0.0.1:2023; DIRECT"`：下载器没在跑时自动直连；PAC 服务没在跑时系统取不到脚本，也是直连。
  被强杀不会再残留「开不了网页」。
- 电脑微信（`WeChatAppEx`）认系统 PAC：设好后关掉重开视频号即「已连接」，`follow/list` 正常（2026-12-13 实测）。
- **PAC 不能让 ltaoo 的 `/api/file?path=…` 提供**：WinHTTP（Chrome / 微信都靠它解析 PAC）只认路径以 `.pac` / `.js`
  结尾的脚本 URL，否则一律 `12166 ERROR_WINHTTP_BAD_AUTO_PROXY_SCRIPT`，内容和响应头一字不差也没用。
  所以另起一个 PowerShell 小服务在 `127.0.0.1:2024/wx.pac`。
- 验证某个网址走不走代理：WinHTTP 的 `WinHttpGetProxyForUrl`（`System.Net.WebRequest.GetSystemWebProxy()` 判 PAC 不准）。
- 撤销：删启动文件夹的 vbs；`reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings" /v AutoConfigURL /f`；
  结束跑 `pac-server.ps1` 的 powershell；config 改回 `system: true`（若想回到全局代理）。

旧版 ltaoo 默认装的 **SunnyNet** 根证书私钥是公开的（谁都能用它冒充任何网站），换成受限 CA 后应从
当前用户与本机根存储里删掉（`certutil -delstore Root D70CD039051F77C30673B8209FC15EFA650ED52C`，本机那份要管理员）。

脚本整段包在 `{ … } </dev/null` 里：用 `bash -s` 从 stdin 读脚本时，中途调用的 Windows 程序（`cmd.exe` 等）
会把剩下的脚本当输入吃掉，后半段**静默不执行**、退出码还是 0。

## 一次性准备：Linux 执行端

1. 在服务器上：`ssh <执行端> 'bash -s' < deploy/media-agent/setup_media_agent.sh`。
   全程用户级：下载器放 `~/.local/share/media-agent/`，用户级 systemd 服务 `wx-channels-dl`；
   **不改系统代理、不往系统信任库装证书**（执行端可能是公司电脑，没有 sudo，也不该动全局网络）。
2. 重启电脑微信并打开一次视频号，面板顶栏「视频号页面已连接」变绿即可。
3. 手机订阅 ntfy topic `<前缀>media`（已在盯的作者出新作品、一批下载结束，都是 low）。

### 只代理微信域名，不碰别的流量

ltaoo 要做中间人才能往视频号页面里注入脚本。默认做法是设系统代理 + 装根 CA，影响整台机器。
这里改成两件事：

- **PAC**（`wx.pac`，GNOME `org.gnome.system.proxy` mode=auto）：只有 `channels.weixin.qq.com`
  与 `res.wx.qq.com` 走 `127.0.0.1:2023`，其余直连；后面跟 `; DIRECT`，下载器没在跑时自动退回直连。
- **名称受限 CA**：自建根证书带 `nameConstraints=permitted;DNS:qq.com,.qq.com` 和 `pathlen:0`，
  只装进用户级 NSS 库（`~/.pki/nssdb`，trust `C,,`）。就算私钥泄露，也只能冒充 qq.com。
  ltaoo 的 `proxy.system=false`、`skipInstallRootCert=true`、`cert.*` 指向这张证书。

撤销：

```
gsettings set org.gnome.system.proxy mode none
certutil -D -n "media-agent wx qq-only CA" -d sql:$HOME/.pki/nssdb
systemctl --user disable --now wx-channels-dl
```

## 作品状态

| 状态 | 含义 | 进入排序？ |
|---|---|---|
| `new` 待筛 | 检测 / 抓取发现，还没表态 | **是** |
| `pending` 待下载 | 机主选了「下载」 | 否 |
| `downloading` / `done` / `failed` | 下载过程 | 否 |
| `ignored` 已忽略 | 机主选了「忽略」 | 否（队列「已忽略」里可恢复 → 回到待筛） |

- **只有 `new` 出现在「筛选作品」里**：表过态（下载 / 忽略）的作品下次不再进入排序——机主说的
  「看了前 2 页、下 5 个、忽略 3 个，下次这 8 个不应该再出现」。
- **但排序的基准用该作者的全部作品**（含已下载、已忽略）：分数是「在这个作者全部作品里的百分位」，
  如果只拿剩下的算，每挑走一批，剩下的分数就整体上浮，同一个作品今天 40 分、明天 70 分。
- **检测和抓取都不会自动加入下载队列**，下什么永远由机主挑。检测只把新作品记为「待筛」，
  已检测过的作者有新作品才推一条 low（新加的作者第一次检测到的是历史作品，不推）。
- **检测 / 抓取不改已有作品的状态**（`$setOnInsert`），只刷新标题、封面、互动数。
  互动数缺失（`None`）时不覆盖旧值，否则一次接口缺字段就把排名打到底。
- **删作者不删已下载 / 已忽略记录**（那是「表过态」的凭据：以后再加回来，它们也不会重新冒出来）。
- 队列「清空」= 待下载全部退回待筛，不是忽略。

## 作者标签

机主自己给作者打的标签（「热舞」「AI」…），存在 `media_sources.tags`，`PATCH /sources/{sid} {tags}` 整组替换，
服务器用 `rules.normalize_tags` 清洗（去 #、不分大小写去重、≤20 字、≤12 个）。

- 名字搜索框下面一排筛选按钮：多选 = 全都有（AND）；「无标签」与其他标签互斥。
- 按钮上的数 = 在当前名字筛选和已选标签之上，**再点它会剩几个**；为 0 的置灰。
- 作者行里的标签点一下 = 只看这一个标签。选中状态存在本地（`media.tags`）。
- 同一个人加了两次被合并时（`rekey_source`），两边的标签合起来。

## 排序：「最值得下载」（`rules.rank_works`）

四项互动加发布时间：

| 项 | 权重 | 字段 | 说明 |
|---|---|---|---|
| 转发 | .30 | `forwardCount` | 最强的「值得留」信号 |
| ❤ 推荐 | .30 | `favCount` | 视频号的「推荐」，通常是四项里最大的数 |
| 👍 赞 | .25 | `likeCount` | |
| 评论 | .15 | `commentCount` | 争议内容评论也多，权重最低 |
| 新近 | .30 | `createtime` | 一年内线性衰减 |

- 每项取 `log1p`：一条爆款的点赞是常见作品的 100 倍，线性加权会让单项碾压一切。
- **按作品年龄修正**：发布不到 7 天的作品，互动还在涨，按 `sqrt(年龄/7天)` 外推，避免新作品永远排在底部。
- 每项减去**该作者的中位数**：比较的是「这条在 TA 的作品里算不算好」，不同作者的粉丝量不在一个量级。
- 结果 `score` = 百分位（0–100），`boost` = `exp(eng)`，约等于「互动是 TA 典型作品的几倍」。
  没有互动数据的作品排最后、`score=None`（一般是还没抓过）。

### 抓取（「筛选作品」）

- **点作者行**（任何空白处）= 只显示这个作者：库里已有的作品与排序，不碰执行端。
  行里的按钮、标签、候选人各自 `stopPropagation`，不会顺带切换作者。
- **点「筛选作品」**（作者行或右侧头部）= 让执行端把 TA 的全部作品翻一遍：拉新作品、刷新互动数
  （`collect`），再重排。不自动触发——以前「打开就自动抓、6 小时内不重抓」让人分不清点了哪个会动执行端。
- 每页 15 个、间隔 ≥1.2 秒，一页一个 `found` 事件边翻边落库，正在抓的是当前作者时面板每 8 秒刷新一次排序。
  上限 200 页（3000 个作品）。read 车道同时只跑一个抓取或检测，忙时点了会提示「执行端正忙」。

### 抓取结果的两种「不报错的失效」

- **主页显示 N 个、接口一个都不给**（作者设成仅粉丝 / 仅自己可见，或刚删光；`feedsCount>0` 但 `object` 为空、
  `continueFlag=0`）：记为**失败**，原因写进 `last_scan_error`，面板弹出提示；库里已有的待筛不动
  （可能只是这次接口抽风）。以前这种情况记成「完成，共 0 个」，看起来像没反应。
- **翻到底后没出现的作品**：打上 `missing_at`（`repo.mark_missing`），不再列入待筛，但仍参与排名基准；
  状态不改，以后检测或筛选又看到了就自动去掉标记（`upsert_found` 里 `$unset`）。作者计数里单列「已消失」。
- 面板靠「点击时刻之后开始、已结束的那条 collect」判断收尾（`watchFinish`），不靠「上次轮询看到在跑」——
  作品少的作者 1–2 秒就抓完，第一次轮询时已经结束，旧判据会漏掉刷新和失败提示。

## 预览动图

ffmpeg 从视频的 10% / 35% / 60% / 85% 处各取 1 秒（8 秒以下的只取开头），8fps、宽 240，
拼成 animated WebP（同等观感约是 GIF 的 1/10，实测约 160KB、1.6 秒生成）。

- 视频流走 ltaoo 的 `/play?url=<url+urlToken+&X-snsvideoflag=<最小规格>>&key=<decodeKey>`，
  它边下边解密；ffmpeg 用 `-ss` 定位只读需要的那几段，不下载整片。
- CDN 链接约 48 小时有效：库里的超过 40 小时就让 agent 先重取 `feed/profile`，新链接存回库。
- 服务器缓存在 `app/data/media_preview/<key>.webp`（已 gitignore，60 天没访问的清掉）。
- 旧页面的 `api()` 靠 `x-token` 头鉴权，`<img src>` 带不上头，所以接口回 base64，前端拼 `data:` URL。
- 封面图加 `referrerpolicy="no-referrer"` 才能直接从微信 CDN 加载。
- 同时最多 2 个预览在生成（悬停扫一排会连发）。

## 两条车道

- **read**：定时检测（每个作者看最新 3 页，本页已知 >3 个就停）+ 抓取。
- **dl**：下载。

两条可以同时跑：一边下载，一边筛下一个作者。服务器侧各一把非阻塞锁（立刻回 409），执行端各一个
pidfile（`run-read.pid` / `run-dl.pid`，防服务器重启后旧 ssh 会话还没断干净时的重入）。
预览是短命令，不占车道。下载跑完一批会再看一眼队列，途中新挑的接着下。

## 规则

- **翻页判据不能是「遇到已知就停」**：作者置顶的老视频排在第一页最前面，碰到它就停会让新作品
  永远检测不到。判据是「本页里已知的 ≤3 个才继续翻」（`should_continue_paging`）。抓取不用这个判据，翻到底。
- **昵称只在完全一致且唯一时自动绑定**：搜「龙虾」会回来一串相似昵称，模糊匹配会静默盯错人。
  否则作者进 `needs_pick`，面板里点选。
- **下载前先重新取 `feed/profile`**：检测时拿到的 CDN 链接带 token，会过期。
- 文件放 `<MEDIA_WX_ROOT>/<作者名>/`（`join_dir`：Windows 路径用反斜杠拼）。

## 停止 / 断线

- 「停止」按车道：远端 `agent.py stop`（SIGTERM → 杀 ffmpeg 进程组 + 暂停进行中的 ltaoo 任务）
  + 本地断 ssh。没下完的作品退回「待下载」；抓取停下时已翻到的作品保留。
- ssh 断了（电脑睡眠、服务器重启）：不带 tty 的 ssh 会话断开时远端**不一定**收到 SIGHUP，
  所以 agent 另有两道：stdout 断管即停、父进程（sshd 会话）消失即停。
- myspider 重启：`recover_on_startup()` 先跑 `migrate()`（幂等），再把 downloading 打回 pending、
  running 的运行记 interrupted。

## 排查

| 现象 | 原因 / 处理 |
|---|---|
| 顶栏「离线」 | 执行端关机 / 睡眠，或 ssh 不通 |
| 「下载器未运行」 | Windows：任务管理器里有没有 `wx_video_download.exe`，没有就双击启动文件夹里那个 `.vbs`（或重跑 setup 脚本）。Linux：`systemctl --user status wx-channels-dl` |
| 「视频号页面未连接」 | 电脑微信里打开视频号（开着就关掉重开）。Windows 还不行：`curl http://127.0.0.1:2024/wx.pac` 应回 PAC（不回就双击启动文件夹的 `.vbs`），「Internet 选项 → 局域网设置 → 使用设置脚本」应指向它。Linux 还不行：`gsettings get org.gnome.system.proxy mode` 应为 `'auto'`，且微信是在设 PAC **之后**启动的 |
| 视频号页面证书报错 | 用户 NSS 库里没有那张 CA：`certutil -L -d sql:$HOME/.pki/nssdb` |
| 拉关注报 `WXU.API4.finderGetFollowList is not a function` | 微信更新后 ltaoo 注入脚本失配。去 [ltaoo releases](https://github.com/ltaoo/wx_channels_download/releases) 换新版，改 `setup_media_agent.sh` 的 `VER`/`SHA`，删掉旧二进制重跑脚本 |
| 预览失败 | 执行端缺 ffmpeg；或作品已被删除 |
| 视频号任务长时间没进展 | ltaoo 任务 30 分钟无进展会被判失败，面板「全部重试」即可 |

## 历史

- 2026-12：执行端从 Windows（WSL + Windows 版 ltaoo）换到 Linux 桌面；删掉 YouTube 播放列表下载
  与「仅新作 / 全部」模式、自动入队、补下历史、暂停；改成「筛选作品」+ 排序 + 预览。
  启动时 `migrate()`：`skipped` → `new`，删掉 YouTube 的来源和条目，去掉来源上的 mode / baseline 字段。

- 2026-12：执行端换回 Windows（WSL 里跑 agent + Windows 版 ltaoo，下载目录写 Windows 路径）；
  Linux 执行端停用但仍支持。Windows 上的证书从 SunnyNet 换成名称受限 CA。
- 2026-12-13：Windows 执行端不再设全局系统代理，改为 PAC 只代理视频号两个域名（`127.0.0.1:2024/wx.pac`）。

## 真机校准

用 ltaoo + 机主的微信实测，样本存为 `tests/fixtures/media/real_*.json`：

- **微信搜索（`contact/search`）不可用**：一直回 `-70003 JSAPI_JSONPARSE_FAILED`
  （`H5ExtTransfer:fail` / `resp mmpkg invalid`），是微信那边的问题、换关键词也一样。
  所以 agent 在搜索失败时**退回到「在我关注的作者里按昵称找」**（`follow/list`，每页 20，
  实测 215 个约 15 秒）。面板另有「关注」按钮直接列出全部关注。推论：**要下载的作者得先在微信里关注**。
- `feed/list`：`data.data.object` + `lastBuffer` + **`continueFlag`**（以它判断还有没有下一页）+
  `feedsCount`（作者主页显示的作品总数）。每个 object 带 `likeCount` / `favCount` / `forwardCount` /
  `commentCount` / `createtime`；`media[0]` 带 `url` + `urlToken`、`decodeKey`、`spec[]`（各规格的宽度）。
- 下载任务的 `files[].kind` 是 MIME（`video/mp4`），不是文档示例里的 `video`；
  下载中 `progress` 口径不稳，进度按 `downloaded/size` 自己算。
- **规格要显式传最宽的一档**（`pick_download_spec`），不传 `original`。2026-12 在 Linux 版 ltaoo
  上实测：`original` = 请求时不带 `X-snsvideoflag`，CDN 多半给最小档（720 宽的作品下成 576）；
  作品原片是 1080 的，各档转码也都只到 720/1280，不带 flag 同样拿不到 1080。各档宽度在
  `media[0].spec[]`；同宽时列表里靠前的码率更高（xWT111 ≈ 1.0Mbps、xWT112 ≈ 0.76Mbps）。
  （旧 Windows 版 ltaoo 上 `original` 曾拿到 1080，不再成立。）
- 文件名传 `YYYYMMDD_描述前 50 字`（去掉 #话题），ltaoo 在后面补 `_<规格>`，例如 `…_xWT111.mp4`。
- ltaoo 按 `<feed id>_<规格>` 去重：同一作品同一规格已有任务时，create 直接回旧任务（和旧路径），
  不会重下。要真的重下，先在 ltaoo 里删掉那条任务（`POST /api/v1/download_task/delete {task_ids}`）。
