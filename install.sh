#!/usr/bin/env bash
# Малика: Ubuntu/Debian серверга ўрнатиш ёки янгилаш.
#   curl -fsSL https://raw.githubusercontent.com/shavkatovmuhammadsolih007-cyber/malika/main/install.sh | sudo bash
set -euo pipefail

REPO=https://github.com/shavkatovmuhammadsolih007-cyber/malika
DIR=/opt/malika
PORT=8080

[ "$(id -u)" = 0 ] || { echo "sudo bilan ishga tushiring: sudo bash install.sh"; exit 1; }

echo "1/5  Керакли дастурлар ўрнатилмоқда…"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip curl ca-certificates git >/dev/null

# Скрипт ёнида код бўлмаса (curl | sudo bash), кодни GitHub'дан оламиз.
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ ! -f "$SRC/malika/main.py" ]; then
  SRC=$(mktemp -d)
  git clone -q --depth 1 "$REPO" "$SRC"
fi

echo "2/5  Малика файллари нусхаланмоқда…"
mkdir -p "$DIR"
systemctl stop malika.service 2>/dev/null || true
# Эски (бошқа тузилишдаги) Малика маълумотлари бўлса, четга олиб қўямиз.
if [ -d "$DIR/data" ] && [ ! -f "$DIR/data/.v3" ] && [ -n "$(ls -A "$DIR/data" 2>/dev/null)" ]; then
  mv "$DIR/data" "$DIR/data.old-$(date +%Y%m%d%H%M%S)"
  echo "     Эски маълумотлар четга олинди: калитларни қайта киритасиз."
fi
rm -rf "$DIR/malika" "$DIR/.venv"
cp -r "$SRC/malika" "$SRC/requirements.txt" "$DIR/"
id malika >/dev/null 2>&1 || useradd --system --home "$DIR" --shell /usr/sbin/nologin malika
mkdir -p "$DIR/data"
touch "$DIR/data/.v3"

echo "3/5  Python кутубхоналари ўрнатилмоқда (бир неча дақиқа)…"
python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --upgrade pip
"$DIR/venv/bin/pip" install -q -r "$DIR/requirements.txt"
chown -R malika:malika "$DIR"

echo "4/5  HTTPS ҳавола учун туннель тайёрланмоқда…"
TUNNEL=1
if ! command -v cloudflared >/dev/null; then
  case "$(uname -m)" in
    x86_64) ARCH=amd64 ;; aarch64|arm64) ARCH=arm64 ;; armv7l) ARCH=arm ;; *) ARCH="" ;;
  esac
  if [ -n "$ARCH" ] && curl -fsSL -o /usr/local/bin/cloudflared \
      "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$ARCH"; then
    chmod +x /usr/local/bin/cloudflared
  else
    TUNNEL=0
  fi
fi
HOST=127.0.0.1
[ "$TUNNEL" = 1 ] || HOST=0.0.0.0

cat > /etc/systemd/system/malika.service <<EOF
[Unit]
Description=Malika - Telegram ovozli yordamchi
After=network-online.target
Wants=network-online.target

[Service]
User=malika
WorkingDirectory=$DIR
Environment=MALIKA_HOST=$HOST
Environment=MALIKA_PORT=$PORT
Environment=MALIKA_DATA=$DIR/data
ExecStart=$DIR/venv/bin/python -m malika.main
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

if [ "$TUNNEL" = 1 ]; then
cat > /etc/systemd/system/malika-tunnel.service <<EOF
[Unit]
Description=Malika HTTPS tunnel
After=malika.service

[Service]
ExecStartPre=/bin/rm -f /run/malika-tunnel.log
ExecStart=/usr/local/bin/cloudflared tunnel --no-autoupdate --url http://127.0.0.1:$PORT --logfile /run/malika-tunnel.log
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
fi

cat > /usr/local/bin/malika-link <<EOF
#!/usr/bin/env bash
KEY=\$(cat $DIR/data/setup_key 2>/dev/null)
URL=\$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' /run/malika-tunnel.log 2>/dev/null | tail -1)
if [ -n "\$URL" ]; then echo "\$URL/?k=\$KEY"
else echo "http://\$(curl -fsS https://api.ipify.org 2>/dev/null || hostname -I | awk '{print \$1}'):$PORT/?k=\$KEY"; fi
EOF
chmod +x /usr/local/bin/malika-link

echo "5/5  Малика ишга туширилмоқда…"
systemctl daemon-reload
systemctl enable --now malika.service >/dev/null
[ "$TUNNEL" = 1 ] && systemctl enable --now malika-tunnel.service >/dev/null
[ "$TUNNEL" = 1 ] && systemctl restart malika-tunnel.service

for _ in $(seq 1 30); do
  [ -s "$DIR/data/setup_key" ] || { sleep 1; continue; }
  if [ "$TUNNEL" = 0 ] || grep -q trycloudflare /run/malika-tunnel.log 2>/dev/null; then break; fi
  sleep 1
done

echo
echo "Тайёр! Шу ҳаволани очинг (уни бошқаларга берманг):"
echo
echo "    $(malika-link)"
echo
echo "Ҳавола эсдан чиқса:  sudo malika-link"
echo "Журнал:  sudo journalctl -u malika -f"
