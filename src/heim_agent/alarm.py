"""Meldet per Mail, dass eine systemd-Einheit fehlgeschlagen ist.

Haengt an `OnFailure=` und ist die Antwort auf die Frage, wer den Waechter
bewacht. Am 14.08. starb `heim-watchdog` fuenfmal hintereinander mit Exit 2
— folgenlos, weil ein fehlgeschlagener Dienst niemanden anruft.

Bewusst winzig und ohne Datenbank: Was hier laeuft, laeuft in dem Moment, in
dem etwas anderes schon kaputt ist.
"""
import subprocess
import sys

from dotenv import load_dotenv

from heim_agent import notify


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

    notify.send(
        f"{einheit} ist fehlgeschlagen",
        f"Die Einheit {einheit} hat mit einem Fehler geendet.\n\n"
        f"Letzte Zeilen:\n{log}",
    )


if __name__ == "__main__":
    main()
