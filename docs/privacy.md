# 隐私模式

两把令牌：设备上**常驻访客令牌**（localStorage），**管理员令牌只临时解锁**（sessionStorage，
关标签页即失效，30 分钟无操作自动上锁，`Alt L` 立刻上锁）。为什么不反过来：常驻的那把决定了
「忘了切换」的后果 —— 忘了锁只是看不到，而不是全露着。

- 配置：`.env` 里 `GUEST_TOKEN`（留空 = 整个机制关闭，行为与以前一样）。隐藏哪些模块存在 Mongo
  `privacy_config`，工具箱「🙈 隐私模式」卡片里改（只有解锁时出现）。公开仓库里只有机制，没有清单。
- 访客 = 带了访客令牌、乱填的令牌、或什么都没带。对访客，隐藏模块的路由前缀（`/api/<x>`、`/legacy/<x>`、
  `/hook/<x>`，由注册表的路由自动算出）一律 **404，GET 也是**，响应与不存在的路由一模一样；
  有隐藏模块时 `/docs`、`/openapi.json` 也 404（它们列着所有路由）。网关是 `app/core/privacy.py` 的
  `PrivacyGate`（纯 ASGI，不用 BaseHTTPMiddleware：它会缓冲 SSE）。
- 访客令牌在其余地方等同管理员令牌（`require_admin_token` 两个都认）。只认完整令牌的：隐私配置、
  `/api/system/dsh-url`（dsh 等于服务器 shell，给访客就全绕过了）。
- App 令牌（`app_token`）不是访客：隐私模式不拦它，手机 App 照常用。
- **免输令牌解锁**：在一台设备上用管理员令牌解锁时，前端自动领一把**设备钥匙**（`dk_…`，
  `POST /api/privacy/devices`，只认管理员令牌原文）存进 localStorage；之后**连点侧边栏 Logo 10 下**
  （两下间隔 ≤ 0.8 秒；手机上先点 ☰ 打开侧边栏）就拿它走同一套临时解锁。钥匙权限等同管理员令牌
  （`is_full_token` 认它），库里只存 sha256（`privacy_config` 的 `devices`），工具箱「🙈 隐私模式」里
  逐台吊销。手势是公开的也无妨：真正的门是 Cloudflare Access，隐私模式防的是旁人看屏幕 / 借设备。

## 不报错的失效

- **带不了请求头的请求**（`<img>`、`<audio>`、iframe 里的旧页面、EventSource）：解锁时前端
  `POST /api/privacy/unlock` 换一个 HttpOnly cookie（HMAC 过的过期时间，不含令牌，10 分钟过期，
  4 分钟续一次），网关「没带任何令牌」时才看它。显式带了访客令牌时以令牌为准，cookie 不提权。
  外壳在 cookie 续上之前不渲染页面（`tokenReady`），否则 iframe 抢先加载会被当成访客。
- **机器调用方**（下载工具、ntfy 通知按钮回调、只读令牌取代理）不带管理员令牌，模块隐藏后会被 404。
  在 `Module.privacy_exempt` 里声明这些路径前缀；它们自己有鉴权。新加这类调用方时别忘了。
- **跨模块的汇总**会把隐藏模块漏出来：导航（`/api/modules`）、爬虫列表与 SSE（任务按模块的 `jobs()`
  归属）、健康页的存储与备份明细。这些地方读 `hidden_for(request)` 自己过滤；新加汇总时同样要过滤。
- 读不到隐藏清单（Mongo 挂了）时**宁可多藏**：除 `system` 外全藏。`system` 永远不能藏（令牌校验、
  爬虫管理、健康页都在里面）。
- 上锁 = 删 cookie + 清 sessionStorage + **重载页面**：导航、查询缓存、播放器、iframe 一次清干净，
  不逐个打补丁。隐藏模块的页面不记成「上次打开的页面」。
- 老设备 localStorage 里存的是管理员令牌时，外壳启动后自动挪进 sessionStorage 并换成访客令牌
  （`GET /api/privacy/guest-token`，只认完整令牌）。
- 设备钥匙只在隐私模式开着时生效（没配 `GUEST_TOKEN` 时 `is_full_token` 不认它）。用设备钥匙
  不能再签发钥匙，否则丢一台设备就等于丢了全部。被吊销的钥匙：正在用的标签页下次续 cookie 时 401 → 上锁；
  那台设备再连点 Logo 时前端发现失效，删掉本地钥匙并弹出令牌框。
