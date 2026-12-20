#!/usr/bin/env bash
# Малика: Ubuntu/Debian серверга ўрнатиш ёки янгилаш.
# curl -fsSL https://raw.githubusercontent.com/shavkatovmuhammadsolih007-cyber/malika/main/install.sh | sudo bash
set -euo pipefail
REPO=https://github.com/shavkatovmuhammadsolih007-cyber/malika
DIR=/opt/malika
[ "$(id -u)" = 0 ] || { echo "sudo билан ишга туширинг"; exit 1; }

echo "1/4 Керакли дастурлар..."
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip ffmpeg curl git >/dev/null

# Скрипт ёнида код бўлмаса (curl | sudo bash), уни GitHub'дан оламиз
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ ! -f "$SRC/malika/app.py" ]; then
  SRC=$(mktemp -d)
  git clone -q --depth 1 "$REPO" "$SRC"
fi

echo "2/4 Малика файллари..."
mkdir -p "$DIR"
cp -r "$SRC/malika" "$SRC/requirements.txt" "$DIR/"
id malika >/dev/null 2>&1 || useradd -r -d "$DIR" -s /usr/sbin/nologin malika
mkdir -p "$DIR/data"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q -U pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"
chown -R malika:malika "$DIR"

echo "3/4 Хавфсиз ҳавола (Cloudflare) ..."
if ! command -v cloudflared >/dev/null; then
  case "$(uname -m)" in x86_64) A=amd64;; aarch64|arm64) A=arm64;; *) A=amd64;; esac
  curl -fsSL -o /usr/local/bin/cloudflared \
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$A"
  chmod +x /usr/local/bin/cloudflared
fi

cat > /etc/systemd/system/malika.service <<UNIT
[Unit]
Description=Malika voice assistant
After=network-online.target
Wants=network-online.target
[Service]
User=malika
WorkingDirectory=$DIR
Environment=MALIKA_DATA=$DIR/data MALIKA_HOST=127.0.0.1 MALIKA_PORT=8080
ExecStart=$DIR/.venv/bin/python -m malika.app
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/malika-link.service <<UNIT
[Unit]
Description=Malika setup page tunnel
After=malika.service
[Service]
ExecStart=/usr/local/bin/cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8080
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
UNIT

cat > /usr/local/bin/malika-link <<'SH'
#!/usr/bin/env bash
URL=$(journalctl -u malika-link --no-pager -o cat | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1)
KEY=$(cat /opt/malika/data/secret 2>/dev/null)
if [ -n "$URL" ] && [ -n "$KEY" ]; then echo "$URL/#$KEY"; else echo "Ҳавола ҳали тайёр эмас, 10 сониядан кейин қайта: malika-link"; fi
SH
chmod +x /usr/local/bin/malika-link

echo "4/4 Ишга тушириш..."
systemctl daemon-reload
systemctl enable --now malika malika-link >/dev/null
systemctl restart malika
for i in $(seq 1 30); do L=$(malika-link); case "$L" in https*) break;; esac; sleep 2; done
echo
echo "Тайёр! Шу ҳаволани очинг:"
echo
echo "   $L"
echo
echo "Ҳаволани ҳеч кимга берманг. Кейин керак бўлса: malika-link"
