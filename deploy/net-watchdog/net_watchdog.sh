#!/usr/bin/env bash
# Netz-Waechter: laeuft jede Minute (net-watchdog.timer) als root.
# Netz gilt als kaputt, wenn der Router nicht antwortet oder DNS nichts aufloest.
#   5 Fehlschlaege in Folge  -> NetworkManager neu starten
#   10 Fehlschlaege in Folge -> Neustart, aber hoechstens alle 30 min (kein Reboot-Kreis
#                               bei Router-Ausfall)
set -u
STATE=/run/net-watchdog.count
count=$(cat "$STATE" 2>/dev/null || echo 0)

gw=$(ip -4 route show default | awk '{print $3; exit}')
if [ -n "$gw" ] && ping -c1 -W3 "$gw" >/dev/null 2>&1 && getent hosts github.com >/dev/null 2>&1; then
    [ "$count" -gt 0 ] && logger -t net-watchdog "Netz wieder da nach $count Fehlschlaegen"
    echo 0 > "$STATE"
    exit 0
fi

count=$((count + 1))
echo "$count" > "$STATE"
logger -t net-watchdog "Netz kaputt (gw=${gw:-keins}), Fehlschlag $count"

if [ "$count" -eq 5 ]; then
    logger -t net-watchdog "starte NetworkManager neu"
    systemctl restart NetworkManager
elif [ "$count" -ge 10 ]; then
    up=$(cut -d. -f1 /proc/uptime)
    if [ "$up" -gt 1800 ]; then
        logger -t net-watchdog "Netz seit $count Minuten weg, starte neu"
        systemctl reboot
    fi
fi
