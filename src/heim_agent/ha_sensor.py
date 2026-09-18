"""Queue-Laenge als Sensor an Home Assistant melden (#58).

Muster wie /usr/local/lib/pi_status.py auf raspi-agent: ein POST auf
/api/states/<entity> mit Long-lived Token. HA_URL und HA_TOKEN kommen aus
der Umgebung — auf dem Pi aus /etc/pi-status.env, das der Dienst zusaetzlich
einliest. Fehlen sie, wird still nicht gemeldet; der Worker sagt das einmal
beim Start.

Ein Fehler beim Melden darf die Queue-Verarbeitung nie stoeren: nur
Warnung ins Log, kein Alarm, keine Ausnahme nach oben.
"""

import json
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger("ha_sensor")

ENTITY = "sensor.heim_worker_queue"
ATTRIBUTE = {
    "friendly_name": "heim-worker Queue",
    "state_class": "measurement",
    "unit_of_measurement": "Aufträge",
    "icon": "mdi:tray-full",
}
# Kurz, damit ein haengendes HA den Minutentakt des Workers nicht aufhaelt.
TIMEOUT_SEKUNDEN = 3


def konfiguriert() -> bool:
    return bool(os.environ.get("HA_URL")) and bool(os.environ.get("HA_TOKEN"))


def melde_queue(anzahl: int) -> bool:
    """Den Zaehler setzen. Rueckgabe: ob gemeldet wurde."""
    if not konfiguriert():
        return False
    url = os.environ["HA_URL"].rstrip("/")
    body = json.dumps({"state": anzahl, "attributes": ATTRIBUTE}).encode()
    try:
        # Request() prueft die URL schon beim Bauen: ein Tippfehler wie http//host
        # wirft ValueError, und das darf den Worker nicht abschiessen.
        req = urllib.request.Request(
            f"{url}/api/states/{ENTITY}",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {os.environ['HA_TOKEN']}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT_SEKUNDEN) as antwort:
            antwort.read()
    except urllib.error.HTTPError as e:
        log.warning("Home Assistant lehnt %s ab: Antwort %s", ENTITY, e.code)
        return False
    except (urllib.error.URLError, OSError, ValueError) as e:
        log.warning("Home Assistant nicht erreichbar, %s nicht gemeldet: %s", ENTITY, e)
        return False
    return True
