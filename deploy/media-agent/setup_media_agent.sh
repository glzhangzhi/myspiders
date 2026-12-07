#!/usr/bin/env bash
# 执行端（开着电脑微信的 Ubuntu 桌面）一次性准备视频号下载环境。幂等，可重跑。
# **全程用户级、不要 sudo**：不改系统代理、不往系统信任库装证书。
#
#   在服务器上执行：  ssh <执行端> 'bash -s' < deploy/media-agent/setup_media_agent.sh
#
# 装的东西（全在 ~/.local/share/media-agent/ 下）：
#   ltaoo/      wx_channels_download（视频号下载器，API 127.0.0.1:2022、代理 127.0.0.1:2023）
#   ltaoo/certs 一张**名称受限**的根 CA：只能给 qq.com 签证书（nameConstraints），
#               就算私钥泄露也冒充不了别的网站
#   bin/        certutil（没有 sudo 装 libnss3-tools 时从 deb 里解出来）
#   wx.pac      只把视频号页面的两个域名交给下载器，其余一律直连
#   agent.py    不在这里装 —— 服务器每次运行前都推一份最新的过去
#
# 撤销：
#   gsettings set org.gnome.system.proxy mode none
#   certutil -D -n "media-agent wx qq-only CA" -d sql:$HOME/.pki/nssdb
#   systemctl --user disable --now wx-channels-dl
set -euo pipefail

VER=v261123
SHA=5bdc9fef622f5d3abc3fe16b65e8fb300fa217a9d447a590a6bfb7e9e338adae
CA_NAME="media-agent wx qq-only CA"
D="$HOME/.local/share/media-agent"
L="$D/ltaoo"
OUT="$HOME/Videos/视频号"
mkdir -p "$L/certs" "$D/bin" "$OUT" "$HOME/.config/systemd/user"
chmod 700 "$L/certs"

need() { command -v "$1" >/dev/null || { echo "缺 $1：请让管理员装上（apt install $2）" >&2; exit 1; }; }
need ffmpeg ffmpeg          # 预览动图用；下载本身不需要
need openssl openssl
need python3 python3

# ── 1. 下载器 ─────────────────────────────────────────────────────────────
if [ ! -x "$L/wx_video_download" ]; then
  T=$(mktemp -d)
  F=wx_video_download_${VER}_linux_x86_64.tar.gz
  curl -fsSL -o "$T/$F" "https://github.com/ltaoo/wx_channels_download/releases/download/$VER/$F"
  echo "$SHA  $T/$F" | sha256sum -c -
  tar -xzf "$T/$F" -C "$L"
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
    -keyout "$L/certs/ca.key" -out "$L/certs/ca.crt" -config "$L/certs/ca.cnf"
  chmod 600 "$L/certs/ca.key"
fi

# ── 3. certutil（用户级 NSS 库 = 电脑微信内置浏览器和 Chrome/Firefox 读的那份）──
CERTUTIL=$(command -v certutil || true)
if [ -z "$CERTUTIL" ]; then
  if [ ! -x "$D/bin/certutil" ]; then
    T=$(mktemp -d)
    (cd "$T" && apt-get download libnss3-tools >/dev/null && dpkg-deb -x libnss3-tools_*.deb x)
    cp "$T/x/usr/bin/certutil" "$D/bin/"
    rm -rf "$T"
  fi
  CERTUTIL="$D/bin/certutil"
fi
mkdir -p "$HOME/.pki/nssdb"
[ -f "$HOME/.pki/nssdb/cert9.db" ] || "$CERTUTIL" -N -d "sql:$HOME/.pki/nssdb" --empty-password
"$CERTUTIL" -L -d "sql:$HOME/.pki/nssdb" -n "$CA_NAME" >/dev/null 2>&1 \
  || "$CERTUTIL" -A -d "sql:$HOME/.pki/nssdb" -n "$CA_NAME" -t "C,," -i "$L/certs/ca.crt"

# ── 4. 配置 ──────────────────────────────────────────────────────────────
# 只改需要的几项；其余用下载器默认值（首次运行时它会自己写出完整的 config.yaml）
if [ ! -f "$L/config.yaml" ]; then
  cat > "$L/config.yaml" <<EOF
download:
  dir: "$OUT"
  maxRunning: 3
api:
  protocol: "http"
  hostname: "127.0.0.1"
  port: 2022
proxy:
  enabled: true
  system: false              # 不碰系统代理：交给下面的 PAC，只代理微信域名
  hostname: "127.0.0.1"
  port: 2023
  skipInstallRootCert: true  # 证书上面已经装进用户 NSS 库了
cert:
  file: "$L/certs/ca.crt"
  key: "$L/certs/ca.key"
  name: "$CA_NAME"
EOF
fi

# ── 5. PAC：只有视频号页面走下载器；下载器没在跑时 "; DIRECT" 自动退回直连 ──────
cat > "$D/wx.pac" <<'EOF'
// media-agent：只把视频号页面的两个域名交给本机 wx_channels_download（127.0.0.1:2023），其余一律直连。
// 下载器没在跑时 "; DIRECT" 让浏览器自动退回直连。
function FindProxyForURL(url, host) {
  if (host == "channels.weixin.qq.com" || host == "res.wx.qq.com")
    return "PROXY 127.0.0.1:2023; DIRECT";
  return "DIRECT";
}
EOF
if command -v gsettings >/dev/null; then
  gsettings set org.gnome.system.proxy autoconfig-url "file://$D/wx.pac"
  gsettings set org.gnome.system.proxy mode auto
fi

# ── 6. 用户级 systemd 服务（登录桌面时启动，Nice=10 不和前台抢 CPU）──────────
cat > "$HOME/.config/systemd/user/wx-channels-dl.service" <<'EOF'
[Unit]
Description=wx_channels_download (视频号下载器，面板 media 功能用；只代理 PAC 里的微信域名)

[Service]
WorkingDirectory=%h/.local/share/media-agent/ltaoo
ExecStart=%h/.local/share/media-agent/ltaoo/wx_video_download --config %h/.local/share/media-agent/ltaoo/config.yaml
Restart=on-failure
RestartSec=10
Nice=10

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now wx-channels-dl
sleep 2
curl -fsS -o /dev/null -w "下载器 API：HTTP %{http_code}\n" http://127.0.0.1:2022/ || echo "下载器 API 暂未响应（看 journalctl --user -u wx-channels-dl）"
echo "完成。重启电脑微信并打开一次视频号，面板里「视频号页面已连接」变绿即可。"
