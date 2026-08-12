"""Benachrichtigungen. Bis Home Assistant steht: E-Mail via SMTP."""
import logging
import os
import smtplib
from email.message import EmailMessage

log = logging.getLogger("notify")


def send(subject: str, body: str) -> bool:
    """Nie werfen — eine gescheiterte Benachrichtigung darf den Worker
    nicht anhalten. Sie landet dann wenigstens im Log.

    Rueckgabe: ob die Mail wirklich raus ist. Der Zusteller muss das wissen,
    sonst hakt er eine Aufgabe als zugestellt ab, die nie ankam.
    """
    host = os.environ.get("SMTP_HOST")
    empfaenger = os.environ.get("NOTIFY_EMAIL")
    if not host or not empfaenger:
        log.warning("SMTP nicht konfiguriert — nur im Log: %s | %s", subject, body[:200])
        return False
    try:
        msg = EmailMessage()
        msg["Subject"] = f"[Heim-Agent] {subject}"
        msg["From"] = os.environ["SMTP_USER"]
        msg["To"] = empfaenger
        msg.set_content(body)
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587")), timeout=20) as s:
            s.starttls()
            s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            s.send_message(msg)
        log.info("benachrichtigt: %s", subject)
        return True
    except Exception as e:  # noqa: BLE001 — Zustellweg darf nie der Grund sein
        log.error("Benachrichtigung fehlgeschlagen (%s): %s | %s", e, subject, body[:200])
        return False
