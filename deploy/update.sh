#!/bin/bash
# Обновление до свежей версии с GitHub. Сначала делает копию базы.
set -euo pipefail
cd /opt/studbaza
[ "$(id -u)" = 0 ] || { echo "Запустите через sudo"; exit 1; }
if [ -f /var/lib/studbaza/studbaza.db ]; then systemctl start studbaza-backup.service; fi
git pull --ff-only
exec bash deploy/install.sh
