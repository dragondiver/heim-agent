"""Ergebnistexte fuer Mail und Sprache aufbereiten.

Ergebnisse schreiben Haiku (processor.py) und der Coworker (complete_task)
in Markdown: Absaetze, Ueberschriften, Aufzaehlungen, Tabellen. Bis zum
11.10.2026 ging das als reiner Text raus — eine Recherche ueber vier Themen
kam als ein einziger Absatz an. Jetzt bekommt die Mail einen HTML-Teil, der
Text-Teil bleibt als Rueckfall das Markdown selbst (liest sich auch roh).

Fuer die Sprachwege (Telefon, Elektra) gilt das Gegenteil: Dort wuerde die
Stimme "Raute Raute" und Tabellenstriche vorlesen. klartext() nimmt die
Auszeichnung wieder heraus.
"""

import re

from markdown_it import MarkdownIt

# html=False: Rohes HTML im Ergebnis wird maskiert, nicht durchgereicht. Der
# Text stammt zum Teil aus Web-Suchen — ein eingeschmuggeltes <img> oder
# <a> darf in der Mail nicht lebendig werden. breaks=True: ein einfacher
# Zeilenumbruch bleibt einer, sonst klebt Camilles Brief zusammen.
_MD = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table")

# Mailprogramme werfen <style>-Bloecke teils weg; was zaehlt, steht inline.
_INLINE = {
    "<table>": '<table style="border-collapse:collapse;margin:12px 0">',
    "<th>": '<th style="border:1px solid #ccc;padding:4px 8px;text-align:left;background:#f4f4f4">',
    "<td>": '<td style="border:1px solid #ccc;padding:4px 8px;vertical-align:top">',
    '<th style="text-align:': '<th style="border:1px solid #ccc;padding:4px 8px;background:#f4f4f4;text-align:',
    '<td style="text-align:': '<td style="border:1px solid #ccc;padding:4px 8px;vertical-align:top;text-align:',
}

_RAHMEN = (
    '<!doctype html><html><head><meta charset="utf-8"></head>'
    '<body style="font-family:-apple-system,Helvetica,Arial,sans-serif;'
    'font-size:15px;line-height:1.5;color:#222;max-width:720px">{inhalt}</body></html>'
)


def html(markdown: str) -> str:
    """Markdown als vollstaendiges HTML-Dokument fuer den Mail-Teil."""
    inhalt = _MD.render(markdown)
    for alt, neu in _INLINE.items():
        inhalt = inhalt.replace(alt, neu)
    return _RAHMEN.format(inhalt=inhalt)


_UEBERSCHRIFT = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.*?)[ \t]*#*[ \t]*$", re.MULTILINE)
_TRENNZEILE = re.compile(
    r"^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$\n?", re.MULTILINE
)
_TABELLENZEILE = re.compile(r"^[ \t]*\|(.*)\|[ \t]*$", re.MULTILINE)
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^>\s]+)>")
_BETONT = re.compile(r"(\*\*|__)(.+?)\1")
_KURSIV = re.compile(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])")
_CODE = re.compile(r"`([^`\n]+)`")
_ZAUN = re.compile(r"^[ \t]*```.*$", re.MULTILINE)
_TRENNLINIE = re.compile(r"^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$", re.MULTILINE)
_AUFZAEHLUNG = re.compile(r"^([ \t]*)[*+-][ \t]+", re.MULTILINE)
_LEERZEILEN = re.compile(r"\n{3,}")


def _tabellenzeile(m: re.Match[str]) -> str:
    zellen = [z.strip() for z in m.group(1).split("|")]
    return ", ".join(z for z in zellen if z) + "."


def klartext(markdown: str) -> str:
    """Markdown-Auszeichnung entfernen, damit eine Stimme es vorlesen kann.

    Bewusst grob: Ueberschrift wird zur eigenen Zeile, Tabellenzeile zu
    "a, b, c.", Link zu seinem Text. Was nicht passt, bleibt stehen — lieber
    ein Sternchen zu viel als ein verschluckter Satz.
    """
    text = _ZAUN.sub("", markdown)
    text = _TRENNZEILE.sub("", text)
    text = _TABELLENZEILE.sub(_tabellenzeile, text)
    text = _TRENNLINIE.sub("", text)
    # Listenmarker: "* eins" laese die Stimme sonst als "Stern eins".
    text = _AUFZAEHLUNG.sub(r"\1", text)
    text = _UEBERSCHRIFT.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _AUTOLINK.sub(r"\1", text)
    text = _BETONT.sub(r"\2", text)
    text = _KURSIV.sub(r"\1", text)
    text = _CODE.sub(r"\1", text)
    return _LEERZEILEN.sub("\n\n", text).strip()
