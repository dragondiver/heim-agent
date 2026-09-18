# pi-status: Pi-Monitoring in Home Assistant

Stand 18.09.2026, gebaut in einer HA-Session. Liegt hier im heim-agent-Repo, weil raspi-agent der Heim-Agent-Pi ist; das Skript läuft aber unabhängig vom Heim-Agent auch auf telefon-ki. Meldet Systemwerte und Dienst-Status der Raspberry Pis an Home
Assistant, ohne Glances, ohne MQTT-Broker, ohne offenen Port. Ein Python-Skript pro Pi,
per systemd-Timer jede Minute, schreibt per REST direkt in HA.

## Was wo läuft

| Pi | Rolle | Gemeldete Dienste | HA-URL |
|---|---|---|---|
| raspi-agent (Pi 4) | HA-Host, Heim-Agent, rundfunk | rundfunk, home-mcp, heim-worker, sprachkurs-mcp, docker | http://localhost:8123 |
| telefon-ki (Pi 5) | KI-Telefon | kitelefon | http://raspi-agent.local:8123 |
| homematic-raspi (Pi 3B+, OpenCCU) | CCU | keine, Werte kommen aus der Homematic-Integration | – |

Die CCU ist Buildroot ohne Paketmanager und wird nicht per SSH angefasst. Systemzustand,
Latenz, Duty Cycle, Servicemeldungen und Funkmodul-Status liefert `homematicip_local`
von selbst.

## Dateien auf jedem Pi

| Pfad | Inhalt |
|---|---|
| `/usr/local/lib/pi_status.py` | das Skript (Kopie von `pi_status.py` hier) |
| `/etc/pi-status.env` | Konfiguration und HA-Token, chmod 600, Eigentümer florian |
| `/etc/systemd/system/pi-status.service` | oneshot, User florian |
| `/etc/systemd/system/pi-status.timer` | 30 s nach Boot, dann alle 60 s |

Jeder Pi hat einen eigenen Long-lived Token in HA (Clients `pi-status-raspi-agent`,
`pi-status-telefon-ki`). Wird ein Pi ausgemustert, den Token in HA unter Profil >
Sicherheit löschen.

## Was in HA ankommt

Pro Pi (`<pi>` = `raspi_agent` oder `telefon_ki`):

- `sensor.<pi>_cpu_temperatur` (°C), `sensor.<pi>_last` (Load 1 min),
  `sensor.<pi>_ram` (%), `sensor.<pi>_platte` (%), `sensor.<pi>_laeuft_seit` (Zeitstempel)
- `binary_sensor.<pi>_dienst_<unit>` je Eintrag in `PI_UNITS`, on = `systemctl is-active`
  sagt active. Bindestriche werden zu Unterstrichen (`home-mcp` → `dienst_home_mcp`).
- optional `sensor.<name>_wlan_signal` je Eintrag in `FSAPI_HOSTS` (Frontier-Silicon-Radios
  wie der Pure Evoke Play, herstellereigene 0–100-Skala, nicht mit den Pi-Prozenten
  vergleichbar). Seit 18.09.2026 auf raspi-agent für `evoke_play=192.168.2.128`, weil der
  Evoke am 2,4-GHz-Band des Studio-Repeaters zwischen 37 und 54 schwankte.

Dashboard: **„Pis und Dienste"** in der HA-Seitenleiste (`/pis-dienste`), eine Sektion pro
Pi plus CCU und Elektra. Elektra steht dort bislang nur als WLAN-Präsenz aus der
Fritz!Box (`device_tracker.xiaozhi_403c`); ob sie an der Bridge hängt, kommt mit
rundfunk#84.

## Eigenschaften und Grenzen

- Gepushte States (`POST /api/states/<entity_id>`) haben keine `unique_id`: in der
  HA-Oberfläche nicht umbenennbar, nach einem HA-Neustart leer bis zum nächsten Push
  (max. eine Minute). Verlauf und Statistik funktionieren trotzdem, weil `state_class`
  als Attribut mitgeschickt wird.
- Fällt ein Pi aus, bleibt sein letzter Wert stehen. Wer das sehen will, legt in HA eine
  Automation auf `last_updated` älter als fünf Minuten an; bisher nicht gebaut.
- Wenn Verlauf pro Gerät, Verfügbarkeit (LWT) oder Bearbeiten in der UI gebraucht wird,
  ist der nächste Schritt MQTT mit Discovery und ein Mosquitto-Container auf raspi-agent.
  Bewusst noch nicht gemacht (Maßstab Privatprojekt).

## Dienst hinzufügen oder entfernen

Auf dem Pi `PI_UNITS` in `/etc/pi-status.env` anpassen, fertig. Beim nächsten Tick
erscheint der neue `binary_sensor`. Ein entfernter Dienst bleibt als alter State in HA
stehen, bis er in Einstellungen > Entitäten gelöscht wird.

## Skript ändern und ausrollen

```bash
scp deploy/pi-status/pi_status.py raspi-agent.local:/tmp/ && ssh raspi-agent.local 'sudo install -m 644 /tmp/pi_status.py /usr/local/lib/pi_status.py && sudo systemctl start pi-status.service && systemctl status pi-status.service --no-pager | tail -2'
```

Gleiches für `telefon-ki.local`. Bei geänderten Unit-Dateien zusätzlich
`sudo systemctl daemon-reload`.

## Individuelle Werte aus den Diensten

Gleicher Kanal, gleicher Token (liegt in `/etc/pi-status.env`), Muster in `pi_status.py`.
Offene Karten: rundfunk#84 (Elektra verbunden, aktive Gespräche), heim-agent#58
(Queue-Länge), telefon-ai#69 (Anrufe heute).
