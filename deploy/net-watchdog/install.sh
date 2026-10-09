#!/usr/bin/env bash
# Auf dem Pi: sudo bash install.sh   (idempotent)
# Installiert den Netz-Waechter und schaltet WLAN-Energiesparen aus.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo starten." >&2; exit 1; }
d=$(cd "$(dirname "$0")" && pwd)
install -m 755 "$d/net_watchdog.sh" /usr/local/lib/net_watchdog.sh
install -m 644 "$d/net-watchdog.service" "$d/net-watchdog.timer" /etc/systemd/system/
cat > /etc/NetworkManager/conf.d/wifi-powersave-off.conf <<'CONF'
[connection]
wifi.powersave = 2
CONF
systemctl daemon-reload
systemctl enable --now net-watchdog.timer
echo "Fertig. WLAN-Energiesparen wirkt nach 'sudo systemctl restart NetworkManager' bzw. Neustart."
