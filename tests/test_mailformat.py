from heim_agent import mailformat


def test_ueberschrift_absatz_liste_tabelle():
    md = "## Haiku\n\nErster Absatz.\n\n- eins\n- zwei\n\n| Tarif | Preis |\n|---|---:|\n| Pro | 20 |"
    out = mailformat.html(md)
    assert "<h2>Haiku</h2>" in out
    assert "<p>Erster Absatz.</p>" in out
    assert "<li>eins</li>" in out
    assert "border-collapse" in out
    assert "text-align:right" in out and ">20</td>" in out


def test_rohes_html_wird_maskiert():
    """Ergebnisse stammen aus Web-Suchen — eingeschmuggeltes HTML bleibt Text."""
    out = mailformat.html('Hallo <img src="https://boese.example/x.png"> <script>x</script>')
    assert "<img" not in out and "<script" not in out
    assert "&lt;img" in out


def test_javascript_link_wird_nicht_lebendig():
    out = mailformat.html("[klick](javascript:alert(1)) [ok](https://b.de)")
    assert 'href="javascript' not in out
    assert '<a href="https://b.de">ok</a>' in out


def test_einfacher_zeilenumbruch_bleibt():
    """Camilles Brief hat einzelne Umbrueche — die duerfen nicht verkleben."""
    assert "Liebe Karin,<br />" in mailformat.html("Liebe Karin,\nheute")


def test_klartext_fuers_vorlesen():
    md = (
        "## Haiku 5.5\n\n**Neu** seit *7. Oktober*.\n\n"
        "| Tarif | Preis |\n|---|---|\n| Pro | 20 |\n\n"
        "Mehr: [Release Notes](https://a.de) und <https://b.de>\n\n---\n\n`code`"
    )
    assert mailformat.klartext(md) == (
        "Haiku 5.5\n\nNeu seit 7. Oktober.\n\n"
        "Tarif, Preis.\nPro, 20.\n\n"
        "Mehr: Release Notes und https://b.de\n\ncode"
    )


def test_klartext_laesst_gewoehnlichen_text_in_ruhe():
    text = "Zwei Stunden, 3 * 4 = 12. Quelle: bahn.de"
    assert mailformat.klartext(text) == text


def test_klartext_ohne_listenmarker():
    assert mailformat.klartext("Neu:\n* eins\n- zwei\n  + drei") == "Neu:\neins\nzwei\n  drei"
