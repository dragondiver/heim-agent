#!/usr/bin/env python3
"""Meldet Systemwerte und Dienst-Status dieses Pis an Home Assistant (REST, /api/states).

Konfiguration über Umgebungsvariablen (Env-Datei des systemd-Dienstes):
  HA_URL     z. B. http://localhost:8123
  HA_TOKEN   Long-lived Token
  PI_NAME    Präfix für entity_ids, z. B. raspi_agent
  PI_LABEL   Anzeigename, z. B. "raspi-agent"
  PI_UNITS   Leerzeichen-getrennte systemd-Units, z. B. "rundfunk home-mcp"
  FSAPI_HOSTS  optional, Leerzeichen-getrennt "name=host" für Frontier-Silicon-Radios,
               z. B. "evoke_play=192.168.2.128": meldet deren WLAN-Signal (PIN 1234)
"""

import json
import os
import shutil
import subprocess
import time
import urllib.request

URL = os.environ["HA_URL"].rstrip("/")
TOKEN = os.environ["HA_TOKEN"]
NAME = os.environ["PI_NAME"]
LABEL = os.environ.get("PI_LABEL", NAME)
UNITS = os.environ.get("PI_UNITS", "").split()
FSAPI_HOSTS = os.environ.get("FSAPI_HOSTS", "").split()


def melde(entity: str, state, attrs: dict) -> None:
    body = json.dumps({"state": state, "attributes": attrs}).encode()
    req = urllib.request.Request(
        f"{URL}/api/states/{entity}",
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        r.read()


def cpu_temp() -> float:
    with open("/sys/class/thermal/thermal_zone0/temp") as f:
        return round(int(f.read()) / 1000, 1)


def ram_prozent() -> float:
    m = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            m[k] = int(v.split()[0])
    return round(100 * (1 - m["MemAvailable"] / m["MemTotal"]), 1)


def platte_prozent() -> float:
    u = shutil.disk_usage("/")
    return round(100 * u.used / u.total, 1)


def boot_zeit() -> str:
    with open("/proc/uptime") as f:
        up = float(f.read().split()[0])
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - up))


def fsapi_rssi(host: str) -> int | None:
    """WLAN-Signal (0-100, herstellereigene Skala) eines Frontier-Silicon-Radios."""
    url = f"http://{host}/fsapi/GET/netRemote.sys.net.wlan.rssi?pin=1234"
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            text = r.read().decode()
    except OSError:
        return None
    if "<u8>" not in text:
        return None
    return int(text.split("<u8>")[1].split("</u8>")[0])


def unit_aktiv(unit: str) -> bool:
    r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
    return r.stdout.strip() == "active"


melde(
    f"sensor.{NAME}_cpu_temperatur",
    cpu_temp(),
    {
        "friendly_name": f"{LABEL} CPU-Temperatur",
        "unit_of_measurement": "°C",
        "device_class": "temperature",
        "state_class": "measurement",
        "icon": "mdi:thermometer",
    },
)
melde(
    f"sensor.{NAME}_last",
    round(os.getloadavg()[0], 2),
    {"friendly_name": f"{LABEL} Last (1 min)", "state_class": "measurement", "icon": "mdi:gauge"},
)
melde(
    f"sensor.{NAME}_ram",
    ram_prozent(),
    {
        "friendly_name": f"{LABEL} RAM belegt",
        "unit_of_measurement": "%",
        "state_class": "measurement",
        "icon": "mdi:memory",
    },
)
melde(
    f"sensor.{NAME}_platte",
    platte_prozent(),
    {
        "friendly_name": f"{LABEL} Platte belegt",
        "unit_of_measurement": "%",
        "state_class": "measurement",
        "icon": "mdi:harddisk",
    },
)
melde(
    f"sensor.{NAME}_laeuft_seit",
    boot_zeit(),
    {
        "friendly_name": f"{LABEL} läuft seit",
        "device_class": "timestamp",
        "icon": "mdi:clock-start",
    },
)
for u in UNITS:
    melde(
        f"binary_sensor.{NAME}_dienst_{u.replace('-', '_')}",
        "on" if unit_aktiv(u) else "off",
        {"friendly_name": f"Dienst {u}", "device_class": "running", "icon": "mdi:cog"},
    )
for eintrag in FSAPI_HOSTS:
    name, host = eintrag.split("=", 1)
    rssi = fsapi_rssi(host)
    melde(
        f"sensor.{name}_wlan_signal",
        rssi if rssi is not None else "unavailable",
        {
            "friendly_name": f"{name.replace('_', ' ').title()} WLAN-Signal",
            "unit_of_measurement": "%",
            "state_class": "measurement",
            "icon": "mdi:wifi",
        },
    )
