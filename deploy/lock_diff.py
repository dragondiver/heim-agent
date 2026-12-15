"""Vergleicht zwei uv.lock-Dateien und listet die Paketaenderungen.

Aufruf:  python3 deploy/lock_diff.py ALT NEU

Gedacht fuer deploy/push.sh: vor dem Spiegeln zeigt es, welche Pakete sich
auf dem Pi aendern wuerden (ALT = uv.lock vom Pi, NEU = lokale). Am 29.11.
lagen der Mac-Checkout von sprachkurs und der Pi beide 19 Commits hinter
origin/main (nur pyproject.toml und uv.lock); der Deploy fuer #121 hob
nebenbei anthropic 1.12.1 auf 2.11.0. Der Unterschied fiel erst per
rsync -n -c auf (Issue #126). Nur Standardbibliothek, damit es ohne venv laeuft.
Das Skript zeigt nur an und scheitert nie an einer Aenderung.
"""

import sys
import tomllib


def pakete(text: str) -> dict[str, set[str]]:
    """name -> Menge der Versionen (ein Paket kann mehrfach im Lock stehen)."""
    erg: dict[str, set[str]] = {}
    for p in tomllib.loads(text).get("package", []):
        # Das Projekt selbst (source = editable/virtual) ist kein Paket-Update.
        src = p.get("source", {})
        if "version" in p and not ({"editable", "virtual"} & src.keys()):
            erg.setdefault(p["name"], set()).add(p["version"])
    return erg


def unterschiede(alt: str, neu: str) -> list[str]:
    a, n = pakete(alt), pakete(neu)
    zeilen = []
    for name in sorted(a.keys() | n.keys()):
        va, vn = a.get(name), n.get(name)
        if va == vn:
            continue
        if va is None:
            zeilen.append(f"{name}: neu {', '.join(sorted(vn))}")
        elif vn is None:
            zeilen.append(f"{name}: entfernt (war {', '.join(sorted(va))})")
        else:
            zeilen.append(f"{name}: {', '.join(sorted(va))} → {', '.join(sorted(vn))}")
    return zeilen


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("Aufruf: lock_diff.py ALT NEU", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as f:
        alt = f.read()
    with open(argv[2], encoding="utf-8") as f:
        neu = f.read()
    zeilen = unterschiede(alt, neu)
    print("\n".join(f"  {z}" for z in zeilen) if zeilen else "  keine Paketänderung")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
