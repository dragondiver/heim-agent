# Netz-Wächter für raspi-agent

Stand 09.10.2026. Fängt Ausfälle ab, bei denen der Pi läuft, aber kein Netz hat.

## Anlass

Am 07.10. um 15:58 fiel die Namensauflösung aus, ab dem 08.10. um 19:00 gab es keinen
Standardweg mehr (`defIf=""`). Der Pi lief ~40 h weiter, Tailscale rebindete im
Sekundentakt, bis ein Kaltstart am 09.10. half. Kein Stromausfall und kein
Boot-Hänger, daher greift `harden-boot.sh` (Hardware-Watchdog) hier nicht: Das System
lebt, nur das Netz nicht. Im Journal steht nichts zum Moment des WLAN-Abbruchs.

## Ablauf

`net-watchdog.timer` ruft jede Minute (erstmals 5 min nach dem Start)
`net_watchdog.sh` als root auf. Netz gilt als gesund, wenn der Standard-Router auf
Ping antwortet **und** `github.com` aufgelöst wird. Sonst zählt `/run/net-watchdog.count`:

| Fehlschläge in Folge | Reaktion |
|---|---|
| 5 | `systemctl restart NetworkManager` |
| ab 10 | `systemctl reboot`, nur wenn der Pi länger als 30 min läuft |

Die 30-min-Sperre verhindert eine Neustart-Schleife, wenn der Router selbst ausfällt.
Alles steht im Journal: `journalctl -t net-watchdog`.

## Installation

```bash
rsync -a deploy/net-watchdog/ raspi-agent.local:~/net-watchdog/
ssh raspi-agent.local 'sudo bash ~/net-watchdog/install.sh'
```

`install.sh` ist idempotent. Es kopiert Skript und Units, schaltet WLAN-Energiesparen
aus (`/etc/NetworkManager/conf.d/wifi-powersave-off.conf`, wirkt nach Neustart von
NetworkManager oder Pi) und aktiviert den Timer.

## Prüfen

```bash
systemctl list-timers net-watchdog.timer
journalctl -t net-watchdog --since today
nmcli -g 802-11-wireless.powersave con show netplan-wlan0-dragondiver.de
```

## Grenzen

- Nur lesend getestet (gesunder Pfad). Die Neustart-Stufen sind nicht ausgelöst worden.
- Nur auf raspi-agent installiert. telefon-ki hat den Wächter nicht.
- Ein Ausfall des Routers selbst löst höchstens alle 30 min einen unnötigen Neustart aus.
