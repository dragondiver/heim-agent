# Modelle

Welche KI-Modelle dieses Repo nutzt, wofür, und was auf dem Gerät wirklich läuft.
Die monatliche Routine „Monatscheck KI-Modelle“ liest diese Datei zuerst und gleicht sie
gegen den Code ab. Wer ein Modell wechselt, ändert diese Datei im selben PR; wer einen
Gerätewert in 1Password ändert, trägt ihn hier mit Datum nach.

Spalten: **Code** = Wert oder Default im Code, **Gerät** = was tatsächlich läuft
(1Password/Unit, mit Prüfdatum), **Denken** = thinking bzw. reasoning.effort.

Gerät: raspi-agent, `~/heim-agent/.env` (geprüft 01.11.2026).

| Stelle | Zweck | Anbieter | Code | Gerät | Denken |
|---|---|---|---|---|---|
| `src/heim_agent/worker.py` (`WORKER_MODEL`), Aufruf in `processor.py` | Notnagel: bearbeitet eine Aufgabe aus der Warteschlange per API, wenn Cowork sie länger liegen lässt; mit Websuche; Monatsbudget `WORKER_MONTHLY_BUDGET_USD` (9 $) | Anthropic | `claude-haiku-5-5` | `claude-haiku-5-5` | aus (`processor.py`) |

Die Preise in `processor.py` rechnen das Budget: `HAIKU_IN_USD`/`HAIKU_OUT_USD` bis 100K Prompt-Token, `HAIKU_LONG_IN_USD`/`HAIKU_LONG_OUT_USD` darüber (Schwelle `LONG_PROMPT_TOKENS`). Bei einem Modellwechsel alle mit anpassen.
