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
#   config.yaml             下载目录、证书、不自动装 SunnyNet 证书
#   启动文件夹里的 .vbs      登录后无窗口启动下载器
#
# 和 Linux 执行端的区别：Windows 版 ltaoo 会设系统代理（全局 127.0.0.1:2023），但它的 MITM
# 只拦匹配的视频号域名，其余流量原样隧道转发；退出时把代理关掉。
#
# 撤销：删启动文件夹里的 vbs；taskkill /IM wx_video_download.exe；
#       certutil -user -delstore Root "media-agent wx qq-only CA"；Internet 选项里关代理。
set -euo pipefail
# 整段包进 { }：bash 先读完整个脚本再执行。否则用 `bash -s` 从 stdin 读脚本时，
# 中途调用的 Windows 程序（cmd.exe 等）会把剩下的脚本当输入吃掉，后半段静默不执行。
{

VER=v261123
SHA=7df226d1e797d5a8dad395b647508870fed92cb059c96e13e0307bd0b75b5e22   # safe 版 zip
DL_DIR="${1:-D:\\Videos\\视频号}"
CA_NAME="media-agent wx qq-only CA"
W=/mnt/c/Windows/System32
cd /mnt/c   # Windows 程序在 WSL 的 cwd 下会报 UNC 警告
LA_WIN=$($W/cmd.exe /c "echo %LOCALAPPDATA%" | tr -d '\r')
L="$(wslpath "$LA_WIN")/wx_video_download"
L_WIN="$LA_WIN\\wx_video_download"
STARTUP="$(wslpath "$($W/cmd.exe /c 'echo %APPDATA%' | tr -d '\r')")/Microsoft/Windows/Start Menu/Programs/Startup"
VBS="$STARTUP/wx_video_download (media-agent).vbs"
mkdir -p "$L/certs" "$(wslpath "$DL_DIR")"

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
s = re.sub(r"(?m)^cert:\n(?:  .*\n)*", "", s)
s = s.rstrip("\n") + f"\n\ncert:\n  file: '{home}\\certs\\ca.crt'\n  key: '{home}\\certs\\ca.key'\n  name: \"{name}\"\n"
open(p, "w", encoding="utf-8").write(s)
EOF

# ── 4. 登录自启（无窗口）并立即启动 ─────────────────────────────────────────
printf '%s\r\n' "' media-agent：登录后在后台启动视频号下载器（无窗口）。删掉本文件即取消自启。" \
  'Set sh = CreateObject("WScript.Shell")' \
  "sh.CurrentDirectory = \"$L_WIN\"" \
  "sh.Run \"\"\"$L_WIN\\wx_video_download.exe\"\"\", 0, False" \
  | iconv -f utf-8 -t utf-16le | { printf '\xff\xfe'; cat; } > "$VBS"
$W/taskkill.exe /IM wx_video_download.exe /F >/dev/null 2>&1 || true
sleep 1
$W/wscript.exe "$(wslpath -w "$VBS")"
sleep 5
curl -fsS --noproxy '*' -o /dev/null -w "下载器 API：HTTP %{http_code}\n" http://127.0.0.1:2022/ || echo "下载器 API 暂未响应"
echo "完成。在电脑微信里打开一次视频号（已开着就关掉重开），面板「视频号页面已连接」变绿即可。"
} </dev/null
