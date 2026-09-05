"""Meldet per Mail, dass eine systemd-Einheit fehlgeschlagen ist.

Haengt an `OnFailure=` und ist die Antwort auf die Frage, wer den Waechter
bewacht. Am 14.08. starb `heim-watchdog` fuenfmal hintereinander mit Exit 2
— folgenlos, weil ein fehlgeschlagener Dienst niemanden anruft.

Bewusst winzig und ohne Datenbank: Was hier laeuft, laeuft in dem Moment, in
dem etwas anderes schon kaputt ist.

Und weil das oft ein Netzproblem ist, wird mehrfach versucht: Am 05.09. fiel
das DNS der Fritzbox eine Minute aus, der Watchdog scheiterte daran und der
Alarm gleich mit — ein Versuch, eine Zeile im Journal, Exit 0. Niemand hat
etwas gemerkt. Jetzt wird mit wachsender Pause nachgesetzt, und wenn auch der
letzte Versuch scheitert, endet die Unit mit Fehler statt still.
"""
import subprocess
import sys
import time

from dotenv import load_dotenv

from heim_agent import notify


# Sekunden zwischen den Versuchen: gut sieben Minuten insgesamt — laenger als
# ein DNS-Schluckauf, kuerzer als der naechste Watchdog-Lauf.
PAUSEN = (30, 60, 120, 240)


def main() -> None:
    load_dotenv()
    einheit = sys.argv[1] if len(sys.argv) > 1 else "unbekannt"
    try:
        log = subprocess.run(
            ["journalctl", "-u", einheit, "-n", "20", "--no-pager"],
            capture_output=True, text=True, timeout=15,
        ).stdout
    except Exception as e:  # noqa: BLE001 — die Meldung ist wichtiger als das Log
        log = f"(Log nicht lesbar: {e})"

    betreff = f"{einheit} ist fehlgeschlagen"
    text = (
        f"Die Einheit {einheit} hat mit einem Fehler geendet.\n\n"
        f"Letzte Zeilen:\n{log}"
    )
    for pause in (*PAUSEN, None):
        if notify.send(betreff, text):
            return
        if pause is not None:
            time.sleep(pause)
    # notify.send hat den Grund schon geloggt; hier zaehlt nur, dass die Unit
    # sichtbar auf failed steht statt "Deactivated successfully".
    sys.exit(1)


if __name__ == "__main__":
    main()
