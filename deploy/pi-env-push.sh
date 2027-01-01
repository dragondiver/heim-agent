#!/bin/bash
# Die .env eines Repos aus 1Password auf seinen Pi schieben.
#
# Quelle ist die eingehaengte .env im Repo auf dem Mac: eine Named Pipe, die
# 1Password aus dem Environment <repo>/.env fuellt. Dasselbe Environment gilt
# fuer Mac und Pi (heim-agent#87). Was nur auf dem Pi anders sein muss und kein
# Geheimnis ist, steht in der systemd-Unit, nicht hier.
#
# Werte erscheinen nie: verglichen wird pro Name ueber Pruefsummen, angezeigt
# werden nur Namen. Ist inhaltlich alles gleich, wird nichts geschrieben (die
# Kommentare in der Pi-Datei bleiben dann stehen).
#
# Kein Neustart: Das Skript nennt nur die Dienste, die die neue .env erst nach
# einem Neustart sehen. Neustarts bleiben Supervised wie jeder Deploy.
#
# Aufruf vom Mac aus:  deploy/pi-env-push.sh <repo> [--ja] [--ziel HOST:PFAD]
#   <repo>       heim-agent | sprachkurs | rundfunk | telefon-ai | kuechen-display
#   --ja         ohne Rueckfrage schreiben
#   QUELLE=…     andere Quelldatei statt ~/Development/<repo>/.env (Tests)
#   --ziel …     anderes Ziel als host:pfad, z. B. raspi-agent.local:/tmp/x/.env (Tests);
#                ZIEL=… als Variable davor geht auch
# Pfade ohne fuehrendes / gelten auf dem Pi relativ zum Home-Verzeichnis, und
# $pfad wird absichtlich schon auf dem Mac in die ssh-Befehle eingesetzt.
# shellcheck disable=SC2029
set -euo pipefail

repo=${1:-}
[ $# -gt 0 ] && shift
ja=0
# An unknown argument stops the script before it reads or writes anything.
while [ $# -gt 0 ]; do
  case "$1" in
    --ja) ja=1; shift ;;
    --ziel)
      [ -n "${2:-}" ] || { echo "Fehler: --ziel braucht host:pfad." >&2; exit 2; }
      ZIEL=$2; shift 2 ;;
    *) echo "Fehler: unbekanntes Argument $1 (erlaubt: --ja, --ziel HOST:PFAD)." >&2; exit 2 ;;
  esac
done

case "$repo" in
  heim-agent) host=raspi-agent.local; pfad='heim-agent/.env'; dienste="heim-worker home-mcp" ;;
  sprachkurs) host=raspi-agent.local; pfad='sprachkurs/.env'; dienste="sprachkurs-mcp" ;;
  rundfunk)   host=raspi-agent.local; pfad='rundfunk/.env';   dienste="rundfunk" ;;
  telefon-ai) host=telefon-ki.local;  pfad='telefon-ai/.env'; dienste="kitelefon" ;;
  kuechen-display) host=kuechen-display.local; pfad='kuechen-display/.env'; dienste="kuechen-dienst" ;;
  *)
    echo "Aufruf: $0 heim-agent|sprachkurs|rundfunk|telefon-ai|kuechen-display [--ja] [--ziel HOST:PFAD]" >&2
    exit 2 ;;
esac

if [ -n "${ZIEL:-}" ]; then
  # A bare host (e.g. a ZIEL exported for push.sh) would become the path as well, and the
  # secrets would end up in a file named after the host.
  case "$ZIEL" in
    -* | :* | *:) echo "Fehler: Ziel '$ZIEL' ist nicht host:pfad." >&2; exit 2 ;;
    *:*) ;;
    *) echo "Fehler: Ziel '$ZIEL' ist nicht host:pfad." >&2; exit 2 ;;
  esac
  host=${ZIEL%%:*}
  pfad=${ZIEL#*:}
fi
quelle=${QUELLE:-$HOME/Development/$repo/.env}

# Liest eine .env von stdin und gibt pro Name "NAME<TAB>sha256" aus. Dieselbe
# einfache Lesart auf beiden Seiten, damit Anfuehrungszeichen um einen Wert
# keinen Unterschied machen. Laeuft nur auf dem Mac, die Pi-Datei wird per ssh
# hergeholt.
# shellcheck disable=SC2016
pruefsummen='
import hashlib, sys
for z in sys.stdin.read().splitlines():
    z = z.strip()
    if not z or z.startswith("#") or "=" not in z:
        continue
    k, v = z.split("=", 1)
    k = k.strip().removeprefix("export ").strip()
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"\x27":
        v = v[1:-1]
    print(k + "\t" + hashlib.sha256(v.encode()).hexdigest())
'

if [ ! -p "$quelle" ] && [ -z "${QUELLE:-}" ]; then
  echo "$quelle ist keine eingehaengte 1Password-.env (keine Named Pipe) — Abbruch." >&2
  echo "In der 1Password-App unter Developer → View Environments → $repo/.env einhaengen." >&2
  exit 1
fi

# Einmal lesen und im Speicher halten: Die Pipe bedient nur einen Leser, und
# der Inhalt soll auf dem Mac in keiner Datei landen. $( ) frisst den letzten
# Zeilenumbruch, beim Schreiben kommt er wieder dazu.
inhalt=$(cat "$quelle")
if [ -z "$inhalt" ]; then
  echo "$quelle ist leer — Abbruch, nichts geschrieben." >&2
  exit 1
fi

neu=$(printf '%s\n' "$inhalt" | python3 -c "$pruefsummen" | sort)
# Fehlt die Datei auf dem Pi, ist "alt" leer, und alles gilt als neu.
alt=$(ssh -n "$host" "cat $pfad 2>/dev/null || true" | python3 -c "$pruefsummen" | sort)

namen() { cut -f1 <<<"$1" | sort -u; }
dazu=$(comm -23 <(namen "$neu") <(namen "$alt"))
weg=$(comm -13 <(namen "$neu") <(namen "$alt"))
# Gleicher Name, andere Pruefsumme: in beiden Listen, aber nicht als Paar gleich.
anders=$(comm -12 <(namen "$neu") <(namen "$alt") \
  | while read -r k; do
      [ "$(grep -m1 "^$k"$'\t' <<<"$neu")" != "$(grep -m1 "^$k"$'\t' <<<"$alt")" ] && echo "$k"
    done || true)

zeige() {  # Ueberschrift, Liste
  [ -n "$2" ] && echo "  $1: $(tr '\n' ' ' <<<"$2")"
  return 0
}

echo "→ $repo/.env aus 1Password gegen $host:$pfad"
if [ -z "$dazu$weg$anders" ]; then
  echo "  unverändert ($(namen "$neu" | wc -l | tr -d ' ') Variablen) — nichts geschrieben."
  exit 0
fi
zeige "neu auf dem Pi    " "$dazu"
zeige "fällt auf dem Pi weg" "$weg"
zeige "Wert geändert     " "$anders"
echo "  (Kommentare der Pi-Datei gehen beim Schreiben verloren.)"

if [ "$ja" != "1" ]; then
  read -r -p "Schreiben? [j/N] " antwort
  [ "$antwort" = "j" ] || { echo "Abgebrochen, nichts geschrieben."; exit 1; }
fi

# Auf dem Pi: alte Datei sichern, neue nur fuer den Besitzer lesbar anlegen und
# erst komplett geschrieben an ihren Platz schieben. mv auf demselben
# Dateisystem ist atomar — ein Dienst, der gerade startet, sieht nie eine halbe
# Datei. Reisst die Verbindung mitten im Strom ab, endet cat trotzdem mit 0 —
# deshalb vor dem mv die Laenge pruefen, sonst bliebe eine gekuerzte Datei.
laenge=$(printf '%s\n' "$inhalt" | wc -c | tr -d ' ')
printf '%s\n' "$inhalt" | ssh "$host" "set -e; umask 077
  ziel=$pfad
  cat > \"\$ziel.neu\"
  if [ \"\$(wc -c < \"\$ziel.neu\")\" -ne $laenge ]; then
    rm -f \"\$ziel.neu\"; echo '  !! Übertragung unvollständig, nichts geändert.' >&2; exit 1
  fi
  [ -f \"\$ziel\" ] && cp -p \"\$ziel\" \"\$ziel.bak\"
  chmod 600 \"\$ziel.neu\"
  mv \"\$ziel.neu\" \"\$ziel\""

# Nachmessen statt annehmen: Was jetzt auf dem Pi steht, muss Name fuer Name
# der Quelle entsprechen.
jetzt=$(ssh -n "$host" "cat $pfad" | python3 -c "$pruefsummen" | sort)
if [ "$jetzt" != "$neu" ]; then
  echo "  !! Nach dem Schreiben weicht $host:$pfad von 1Password ab. Sicherung: $pfad.bak" >&2
  exit 1
fi
rechte=$(ssh -n "$host" "stat -c %a $pfad")
sicherung="Sicherung $pfad.bak"
[ -z "$alt" ] && sicherung="neu angelegt, keine Sicherung"
echo "  geschrieben und nachgeprüft ($(namen "$neu" | wc -l | tr -d ' ') Variablen, Rechte $rechte, $sicherung)."
echo "  Wirksam erst nach Neustart von: $dienste"
echo "    ssh $host sudo systemctl restart $dienste"
