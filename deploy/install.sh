#!/bin/bash
# Установка и перезапуск StudBaza на Ubuntu 24.04. Можно запускать повторно: данные и .env не трогает.
set -euo pipefail

APP=/opt/studbaza
cd "$APP" 2>/dev/null || { echo "Проект должен лежать в $APP"; exit 1; }
[ "$(id -u)" = 0 ] || { echo "Запустите через sudo"; exit 1; }

python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Нужен Python 3.11 или новее (Ubuntu 24.04)"; exit 1; }
if ! python3 -c 'import ensurepip' 2>/dev/null; then
  apt-get update -q
  apt-get install -y -q python3-venv
fi

id studbaza >/dev/null 2>&1 || useradd --system --home-dir /var/lib/studbaza --shell /usr/sbin/nologin studbaza
install -d -o studbaza -g studbaza -m 750 /var/lib/studbaza
install -d -o studbaza -g studbaza -m 700 /var/backups/studbaza

[ -x .venv/bin/pip ] || python3 -m venv .venv
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt

[ -f .env ] || cp .env.example .env
chown root:studbaza .env
chmod 640 .env

install -m 644 deploy/studbaza-*.service deploy/studbaza-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now studbaza-backup.timer

filled() { grep -Eq "^$1=[[:space:]]*[^[:space:]]" .env; }
run() {
  systemctl enable "$1"
  systemctl restart "$1"
  echo "Запущен: $1"
}

if filled STAFF_BOT_TOKEN; then run studbaza-staff; else echo "Рабочий бот не запущен: заполните STAFF_BOT_TOKEN в $APP/.env"; fi
if filled CLIENT_BOT_TOKEN && filled PAYMENT_DETAILS; then
  run studbaza-client
else
  echo "Клиентский бот не запущен: заполните CLIENT_BOT_TOKEN и PAYMENT_DETAILS в $APP/.env"
fi
if filled CLIENT_BOT_USERNAME; then run studbaza-web; else echo "Сайт не запущен: заполните CLIENT_BOT_USERNAME в $APP/.env"; fi
if filled SITE_DOMAIN; then
  domain=$(sed -n 's/^SITE_DOMAIN=//p' .env | tail -1 | tr -d "[:space:]\"'")
  [[ "$domain" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "SITE_DOMAIN должен быть вида studbaza.uz, без https://"; exit 1; }
  port=$(sed -n 's/^SITE_PORT=//p' .env | tail -1 | tr -d '[:space:]')
  command -v caddy >/dev/null || { apt-get update -q; apt-get install -y -q caddy; }
  # чужие настройки Caddy сохраняем рядом
  if [ -f /etc/caddy/Caddyfile ] && ! grep -q '^# StudBaza' /etc/caddy/Caddyfile; then
    cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.before-studbaza"
  fi
  printf '# StudBaza: файл создаёт deploy/install.sh\n%s {\n\tencode gzip\n\treverse_proxy 127.0.0.1:%s\n}\n' "$domain" "${port:-8080}" > /etc/caddy/Caddyfile
  run caddy
  echo "Сайт: https://$domain"
fi
for name in OWNER_ID ADMIN_CHAT_ID; do
  filled "$name" || echo "Ещё не заполнено: $name. Номер покажет рабочий бот по команде /id"
done
