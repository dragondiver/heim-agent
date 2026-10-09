#!/usr/bin/env bash
# Haertet die Pis (raspi-agent und telefon-ki) gegen Stromausfaelle (Stand 03.10.2026).
#   1. Bootloader: SD-Boot bei Fehlschlag endlos wiederholen (BOOT_ORDER=0xf1)
#   2. systemd-Hardware-Watchdog: Haenger im Betrieb und beim Reboot abfangen
#   3. journald: Logs ueber Neustarts hinweg behalten (max. 100 MB, schont die SD)
# Auf dem Pi ausfuehren: sudo bash harden-boot.sh   (idempotent, nichts wird geloescht)
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo starten." >&2; exit 1; }

echo "== 1. Bootloader =="
if ! command -v rpi-eeprom-config >/dev/null 2>&1; then
    echo "rpi-eeprom-config fehlt (Pi 3 oder aelter, kein EEPROM) - Bootloader-Teil uebersprungen."
else
    current=$(rpi-eeprom-config | grep -E '^BOOT_ORDER=' || true)
    echo "Aktuell: ${current:-<nicht gesetzt>}"
    if [[ "$current" == BOOT_ORDER=0xf* ]]; then
        echo "Startet schon im Wiederhol-Modus (fuehrendes f), nichts zu tun."
    else
        tmp=$(mktemp)
        trap 'rm -f "$tmp"' EXIT
        rpi-eeprom-config > "$tmp"
        if grep -q '^BOOT_ORDER=' "$tmp"; then
            sed -i 's/^BOOT_ORDER=.*/BOOT_ORDER=0xf1/' "$tmp"
        else
            sed -i '/^\[all\]/a BOOT_ORDER=0xf1' "$tmp"
        fi
        if ! grep -q '^BOOT_ORDER=0xf1$' "$tmp"; then
            echo "FEHLER: BOOT_ORDER=0xf1 konnte nicht in die Konfiguration eingefuegt werden" >&2
            echo "(kein BOOT_ORDER-Eintrag und keine [all]-Sektion). Nichts geschrieben." >&2
            exit 1
        fi
        rpi-eeprom-config --apply "$tmp"
        echo "Neue Konfiguration wird beim naechsten Neustart geschrieben."
    fi
fi

echo "== 2. Hardware-Watchdog =="
mkdir -p /etc/systemd/system.conf.d
cat > /etc/systemd/system.conf.d/watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=15
RebootWatchdogSec=2min
EOF

echo "== 3. Persistentes Journal =="
mkdir -p /var/log/journal /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/persistent.conf <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=100M
EOF
systemctl restart systemd-journald
journalctl --flush
systemctl daemon-reexec

echo
echo "Fertig. Jetzt neu starten (sudo reboot), damit der Bootloader schreibt."
echo "Danach pruefen:  rpi-eeprom-config | grep BOOT_ORDER   (erwartet 0xf1)"
echo "                 systemctl show -p RuntimeWatchdogUSec   (erwartet 15s)"
echo "                 journalctl --list-boots"
