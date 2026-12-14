#!/usr/bin/env bash
# 执行端 = Windows（电脑微信 + Windows 版 ltaoo），agent 跑在同机 WSL2 里。一次性准备，幂等可重跑。
#
#   在服务器上执行：  ssh <WSL 执行端> 'bash -s -- "D:\\Videos\\视频号"' < deploy/media-agent/setup_windows.sh
#   参数 = 下载目录（Windows 路径，和 .env 的 MEDIA_WX_ROOT 一致）；省略时用 D:\Videos\视频号
#
# 前提：WSL2 networkingMode=mirrored（WSL 的 127.0.0.1 就是 Windows 的），有 python3 / ffmpeg / openssl。
# 装的东西（%LOCALAPPDATA%\wx_video_download\）：
#   wx_video_download.exe   ltaoo safe 版（API 127.0.0.1:2022、代理 127.0.0.1:2023）
#   certs/ca.{crt,key}      名称受限根 CA（只能签 qq.com），装进**当前用户**根存储 —— 会弹一个确认框
#   config.yaml             下载目录、证书、不自动装 SunnyNet 证书、proxy.system=false
#   pac/wx.pac              只把 channels.weixin.qq.com / res.wx.qq.com 交给 127.0.0.1:2023，其余 DIRECT
#   pac/pac-server.ps1      在 127.0.0.1:2024 提供 wx.pac（系统「使用设置脚本」指向 http://127.0.0.1:2024/wx.pac）
#   启动文件夹里的 .vbs      登录后无窗口启动 PAC 服务和下载器
#
# 只代理微信：ltaoo 不设全局系统代理（proxy.system=false），改由当前用户的 PAC 只把两个视频号域名
# 交给它；浏览器等其余流量全部直连。PAC 里是 "PROXY 127.0.0.1:2023; DIRECT"，下载器没在跑时自动直连；
# PAC 服务没在跑时系统取不到脚本，也是直连。
# PAC 为什么不让 ltaoo 的 /api/file?path=… 提供：WinHTTP 只认路径以 .pac/.js 结尾的脚本 URL，
# 否则一律 ERROR_WINHTTP_BAD_AUTO_PROXY_SCRIPT(12166)，内容和响应头再对也没用（2026-12-13 实测）。
#
# 撤销：删启动文件夹里的 vbs；taskkill /IM wx_video_download.exe；结束跑 pac-server.ps1 的 powershell；
#       reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings" /v AutoConfigURL /f；
#       certutil -user -delstore Root "media-agent wx qq-only CA"。
set -euo pipefail
# 整段包进 { }：bash 先读完整个脚本再执行。否则用 `bash -s` 从 stdin 读脚本时，
# 中途调用的 Windows 程序（cmd.exe 等）会把剩下的脚本当输入吃掉，后半段静默不执行。
{

VER=v261123
SHA=7df226d1e797d5a8dad395b647508870fed92cb059c96e13e0307bd0b75b5e22   # safe 版 zip
DL_DIR="${1:-D:\\Videos\\视频号}"
CA_NAME="media-agent wx qq-only CA"
W=/mnt/c/Windows/System32
PS=$W/WindowsPowerShell/v1.0/powershell.exe
PAC_PORT=2024
cd /mnt/c   # Windows 程序在 WSL 的 cwd 下会报 UNC 警告
LA_WIN=$($W/cmd.exe /c "echo %LOCALAPPDATA%" | tr -d '\r')
L="$(wslpath "$LA_WIN")/wx_video_download"
L_WIN="$LA_WIN\\wx_video_download"
STARTUP="$(wslpath "$($W/cmd.exe /c 'echo %APPDATA%' | tr -d '\r')")/Microsoft/Windows/Start Menu/Programs/Startup"
VBS="$STARTUP/wx_video_download (media-agent).vbs"
mkdir -p "$L/certs" "$L/pac" "$(wslpath "$DL_DIR")"

# ── 1. 下载器 ─────────────────────────────────────────────────────────────
have=$(cd "$L" && [ -f wx_video_download.exe ] && timeout 20 ./wx_video_download.exe version 2>/dev/null | tail -1 | tr -d '\r' || true)
if [ "v$have" != "$VER" ]; then
  T=$(mktemp -d)
  F=wx_video_download_safe_${VER}_windows_x86_64.zip
  curl -fsSL -o "$T/$F" "https://github.com/ltaoo/wx_channels_download/releases/download/$VER/$F"
  echo "$SHA  $T/$F" | sha256sum -c -
  $W/taskkill.exe /IM wx_video_download.exe /F >/dev/null 2>&1 || true
  sleep 1
  [ -f "$L/wx_video_download.exe" ] && cp "$L/wx_video_download.exe" "$L/wx_video_download_v${have:-old}.exe.bak"
  python3 -c "import zipfile,sys; z=zipfile.ZipFile(sys.argv[1]); open(sys.argv[2],'wb').write(z.read('wx_video_download.exe'))" \
    "$T/$F" "$L/wx_video_download.exe"
  rm -rf "$T"
fi

# ── 2. 名称受限 CA ────────────────────────────────────────────────────────
if [ ! -f "$L/certs/ca.crt" ]; then
  cat > "$L/certs/ca.cnf" <<'EOF'
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no
[dn]
CN = media-agent wx qq-only CA
[v3_ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
nameConstraints = critical,permitted;DNS:qq.com,permitted;DNS:.qq.com
EOF
  openssl req -x509 -new -newkey rsa:2048 -nodes -days 3650 -sha256 \
    -keyout "$L/certs/ca.key" -out "$L/certs/ca.crt" -config "$L/certs/ca.cnf" 2>/dev/null
fi
if ! $W/certutil.exe -user -store Root "$CA_NAME" >/dev/null 2>&1; then
  echo ">>> Windows 上会弹「安全警告：即将安装证书 $CA_NAME」，请点「是」"
  (cd "$L/certs" && $W/certutil.exe -user -addstore Root ca.crt >/dev/null)
fi

# ── 3. 配置 ──────────────────────────────────────────────────────────────
[ -f "$L/config.yaml" ] || (cd "$L" && timeout 15 ./wx_video_download.exe version >/dev/null 2>&1 || true)
python3 - "$L/config.yaml" "$DL_DIR" "$L_WIN" "$CA_NAME" <<'EOF'
import re, sys
p, dl, home, name = sys.argv[1:]
try:
    s = open(p, encoding="utf-8").read()
except FileNotFoundError:
    s = "download:\n  dir: \"\"\nproxy:\n  enabled: true\n  system: true\n  skipInstallRootCert: false\n"
s = re.sub(r"(?m)^  dir: .*$", f"  dir: '{dl}'", s, count=1)
s = re.sub(r"(?m)^  skipInstallRootCert: .*$", "  skipInstallRootCert: true", s, count=1)
# 不设全局系统代理：只有 PAC 里列的视频号域名才走它（见第 4 步）
s = re.sub(r"(?m)^(proxy:\n(?:  .*\n)*?)  system: .*$", r"\1  system: false", s, count=1)
s = re.sub(r"(?m)^cert:\n(?:  .*\n)*", "", s)
s = s.rstrip("\n") + f"\n\ncert:\n  file: '{home}\\certs\\ca.crt'\n  key: '{home}\\certs\\ca.key'\n  name: \"{name}\"\n"
open(p, "w", encoding="utf-8").write(s)
EOF

# ── 4. PAC：只有视频号域名走下载器 ─────────────────────────────────────────
cat > "$L/pac/wx.pac" <<'EOF'
// media-agent：只把视频号的两个域名交给下载器（127.0.0.1:2023），其余直连。
// "; DIRECT"：下载器没在跑时退回直连，不断网。
function FindProxyForURL(url, host) {
  host = host.toLowerCase();
  if (host === "channels.weixin.qq.com" || host === "res.wx.qq.com")
    return "PROXY 127.0.0.1:2023; DIRECT";
  return "DIRECT";
}
EOF
cat > "$L/pac/pac-server.ps1" <<EOF
# media-agent：在 127.0.0.1:$PAC_PORT 提供 wx.pac。系统「使用设置脚本」指向 http://127.0.0.1:$PAC_PORT/wx.pac。
# 由启动文件夹里的 wx_video_download (media-agent).vbs 在登录后无窗口启动。
EOF
cat >> "$L/pac/pac-server.ps1" <<'EOF'
$pac = Join-Path $PSScriptRoot 'wx.pac'
$l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, PAC_PORT)
try { $l.Start() } catch { exit 0 }   # 已有一个实例在听
while ($true) {
  try {
    $c = $l.AcceptTcpClient()
    try {
      $c.ReceiveTimeout = 2000; $s = $c.GetStream()
      $buf = New-Object byte[] 8192; $req = ''
      while ($req -notmatch "`r`n`r`n") { $n = $s.Read($buf, 0, $buf.Length); if ($n -le 0) { break }; $req += [Text.Encoding]::ASCII.GetString($buf, 0, $n) }
      $body = [IO.File]::ReadAllBytes($pac)
      $hdr = "HTTP/1.1 200 OK`r`nContent-Type: application/x-ns-proxy-autoconfig`r`nContent-Length: $($body.Length)`r`nCache-Control: no-cache`r`nConnection: close`r`n`r`n"
      $h = [Text.Encoding]::ASCII.GetBytes($hdr); $s.Write($h, 0, $h.Length)
      if ($req -notmatch '^HEAD ') { $s.Write($body, 0, $body.Length) }
    } catch {} finally { $c.Close() }
  } catch { Start-Sleep -Milliseconds 200 }
}
EOF
sed -i "s/PAC_PORT)/$PAC_PORT)/" "$L/pac/pac-server.ps1"

# ── 5. 登录自启（无窗口）：先 PAC 服务，再下载器 ──────────────────────────────
printf '%s\r\n' "' media-agent：登录后在后台启动 PAC 服务和视频号下载器（无窗口）。删掉本文件即取消自启。" \
  'Set sh = CreateObject("WScript.Shell")' \
  "sh.Run \"powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"\"$L_WIN\\pac\\pac-server.ps1\"\"\", 0, False" \
  "sh.CurrentDirectory = \"$L_WIN\"" \
  "sh.Run \"\"\"$L_WIN\\wx_video_download.exe\"\"\", 0, False" \
  | iconv -f utf-8 -t utf-16le | { printf '\xff\xfe'; cat; } > "$VBS"
$W/taskkill.exe /IM wx_video_download.exe /F >/dev/null 2>&1 || true
sleep 1

# ── 6. 系统代理：关全局代理，改用 PAC（当前用户，不要管理员） ──────────────────
K='HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$W/reg.exe add "$K" /v ProxyEnable /t REG_DWORD /d 0 /f >/dev/null
$W/reg.exe add "$K" /v AutoConfigURL /t REG_SZ /d "http://127.0.0.1:$PAC_PORT/wx.pac" /f >/dev/null
# 通知 WinINet 立即重读代理设置（否则已开着的程序要等一会才换）
cat > "$L/pac/notify.ps1" <<'EOF'
$t = Add-Type -MemberDefinition '[DllImport("wininet.dll")] public static extern bool InternetSetOption(IntPtr h, int o, IntPtr b, int l);' -Name WinInet -Namespace MediaAgent -PassThru
[void]$t::InternetSetOption([IntPtr]::Zero, 39, [IntPtr]::Zero, 0)
[void]$t::InternetSetOption([IntPtr]::Zero, 37, [IntPtr]::Zero, 0)
EOF
$PS -NoProfile -ExecutionPolicy Bypass -File "$L_WIN\\pac\\notify.ps1"

$W/wscript.exe "$(wslpath -w "$VBS")"
sleep 5
curl -fsS --noproxy '*' -o /dev/null -w "PAC：HTTP %{http_code}\n" "http://127.0.0.1:$PAC_PORT/wx.pac" || echo "PAC 服务暂未响应"
curl -fsS --noproxy '*' -o /dev/null -w "下载器 API：HTTP %{http_code}\n" http://127.0.0.1:2022/ || echo "下载器 API 暂未响应"
echo "完成。在电脑微信里打开一次视频号（已开着就关掉重开），面板「视频号页面已连接」变绿即可。"
} </dev/null
