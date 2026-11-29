# Anmeldung am MCP-Server über Zitadel

Bis jetzt hängt der Zugang zu `home-mcp` an einem geheimen Pfad in der URL
(`/<MCP_SECRET>/mcp`). Wer die URL kennt, hat die Queue. Mit OAuth steht nichts
Geheimes mehr in der URL: claude.ai meldet sich bei Zitadel an und schickt bei
jeder Anfrage ein Token mit. Der Server prüft das Token selbst (Issue #64).

## Wie es funktioniert

- Zitadel Cloud ist der Authorization Server. Dort wird angemeldet, dort
  entstehen die Tokens.
- `home-mcp` fragt Zitadel bei einer Anfrage nichts. Er prüft das Token lokal:
  Signatur über die öffentlichen Schlüssel (`<OIDC_ISSUER>/oauth/v2/keys`,
  nur RS256), Aussteller, Audience, Ablaufzeit und Benutzer-ID.
- Audience ist die Projekt-ID aus Zitadel. Erlaubt sind nur die Benutzer-IDs aus
  `OIDC_SUBJECTS`. Ein anderer Benutzer derselben Instanz kommt nicht durch.
- Das Zitadel-Token hat kein `scope`. Der Server verlangt deshalb keinen.
- Ohne Token antwortet der Server mit 401 und einem Verweis auf seine
  Metadaten (`/.well-known/oauth-protected-resource/mcp`). Dort steht Zitadel
  als Authorization Server. Damit findet claude.ai den Anmeldeweg.
- Im Log steht nie ein Token. Bei einer Ablehnung steht nur die Art des Fehlers
  (zum Beispiel `ExpiredSignatureError`), bei einem fremden Benutzer die
  letzten vier Stellen seiner ID.

## Zwei Betriebsarten

Welche gilt, entscheidet die `.env` beim Start.

| Betriebsart | `.env` | Pfad |
|---|---|---|
| Geheimer Pfad (bisher) | `MCP_SECRET` gesetzt, `OIDC_ISSUER` leer | `/<MCP_SECRET>/mcp` |
| OAuth | `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_SUBJECTS`, `MCP_PUBLIC_HOST` gesetzt | `/mcp` |

- Ist `OIDC_ISSUER` gesetzt, gilt OAuth, auch wenn `MCP_SECRET` noch drinsteht.
  Der Server schreibt das beim Start ins Log. Der Watchdog wendet dieselbe
  Regel an (`oidc.betrieb`). Nur Leerraum zählt als nicht gesetzt.
- `OIDC_ISSUER` muss mit `https://` beginnen, sonst startet der Server nicht.
- Ist `OIDC_ISSUER` gesetzt und `OIDC_AUDIENCE`, `OIDC_SUBJECTS` oder
  `MCP_PUBLIC_HOST` leer, startet der Server nicht. Ohne Audience und
  Benutzer-ID nähme er jedes Token der Instanz an.
- Ist keins von beiden gesetzt, startet der Server nicht.

`OIDC_ISSUER` ist die Adresse der Zitadel-Instanz, ohne Schrägstrich am Ende:
`https://<instanz>.zitadel.cloud`. `OIDC_SUBJECTS` ist eine kommagetrennte Liste.

## Einrichtung in Zitadel

1. Ein Projekt anlegen.
2. Im Projekt eine Anwendung anlegen, Typ Web.
3. Response Type: Code. Grant Types: Authorization Code und Refresh Token.
4. Authentication Method: Post. Die Voreinstellung (Private Key JWT) funktioniert
   mit claude.ai nicht.
5. Redirect-URI: `https://claude.ai/api/mcp/auth_callback`.
6. Auth Token Type: JWT. Mit dem Typ Bearer sind die Tokens undurchsichtig und
   der Server kann sie nicht prüfen.
7. Client ID und Client Secret notieren. Das Secret zeigt Zitadel nur einmal.
8. In der Instanz die Selbstregistrierung ausschalten und für den eigenen
   Benutzer einen zweiten Faktor einrichten.

Eine Anwendung genügt für beide Connectoren (`home-mcp` und `sprachkurs-mcp`).
Ein Token für den einen gilt dann auch beim anderen. Bei einem einzigen
erlaubten Benutzer ist das hinnehmbar.

## Projekt-ID und Benutzer-ID

Beide stehen im Token. Zitadel zeigt die Projekt-ID („Resource ID“) nicht in
jeder Ansicht der Konsole.

- `aud` im Token ist eine Liste. Sie enthält die Client ID und die Projekt-ID.
  Die Projekt-ID kommt in `OIDC_AUDIENCE`.
- `sub` ist die Benutzer-ID. Sie kommt in `OIDC_SUBJECTS`.

Den Inhalt eines Tokens liest man, indem man den mittleren Teil (zwischen den
beiden Punkten) Base64-dekodiert. Das Token selbst darf nirgends gespeichert
oder in ein Ticket kopiert werden. Beim Probelauf am 29.11.2026 lief dafür ein
kleiner Wegwerf-Server, der beim ersten gültigen Token `sub` ins Journal schrieb.

## Connector in claude.ai

1. Einstellungen, Connectors, eigenen Connector hinzufügen.
2. URL: `https://<MCP_PUBLIC_HOST>/mcp`.
3. Unter „Advanced settings“ Client ID und Client Secret der Zitadel-Anwendung
   eintragen. Eine offene Client-Registrierung braucht es nicht.
4. Verbinden. claude.ai leitet zu Zitadel, dort anmelden.

Der Tailscale-Funnel braucht für `home-mcp` nichts Neues: `/mcp` und
`/.well-known/oauth-protected-resource/mcp` liegen unter `/` und gehen schon
auf Port 8765. Für `sprachkurs-mcp` (anderes Repo) braucht der Funnel einen
eigenen Pfad für die Metadaten, weil das SDK sie an der Wurzel des Hosts sucht.

## Umschalten

Das macht der Orchestrator mit Florian, nicht der Code.

1. In 1Password (Environment `heim-agent/.env`) `OIDC_ISSUER`, `OIDC_AUDIENCE`,
   `OIDC_SUBJECTS` eintragen und `MCP_SECRET` leeren. `MCP_PUBLIC_HOST` ist
   schon gesetzt.
2. `deploy/pi-env-push.sh heim-agent`.
3. `sudo systemctl restart home-mcp` auf raspi-agent.
4. Im Journal steht `home-mcp lauscht auf 127.0.0.1:8765/mcp, OAuth`.
5. Von außen prüfen, ohne Token:
   `curl -si -X POST https://<MCP_PUBLIC_HOST>/mcp -H 'Content-Type: application/json' -d '{}'`
   muss 401 mit `resource_metadata` im `WWW-Authenticate` liefern.
6. Den Connector in claude.ai neu anlegen (neue URL) und einen Werkzeugaufruf
   machen. Die Routine auf den neuen Connector umhängen.

Reihenfolge: erst `sprachkurs-mcp`, `home-mcp` erst, wenn dort ein Token-Refresh
einmal sauber durchgelaufen ist. Solange `home-mcp` noch im Secret-Modus läuft,
darf `OIDC_ISSUER` in dieser `.env` nicht stehen (es würde `home-mcp`
umschalten). Der Watchdog liest für den Sprachkurs-Connector dann
`SPRACHKURS_MCP_OIDC_ISSUER`.

Rückweg: `OIDC_ISSUER` leeren, `MCP_SECRET` wieder eintragen, `pi-env-push.sh`,
Neustart. Der Connector in claude.ai muss dann wieder die alte URL mit dem
geheimen Pfad bekommen. Der Secret-Modus wird in einem eigenen Schritt
entfernt, wenn beide Server stabil auf OAuth laufen.

## Watchdog

`watchdog.py` prüft jeden Connector nach derselben Regel wie der Server:

- Aussteller gesetzt: OAuth-Prüfung, auch wenn das Secret noch in der `.env`
  steht. POST auf den öffentlichen Pfad ohne Token. Erwartet wird 401 mit
  `resource_metadata` im `WWW-Authenticate`, und die Metadaten müssen den
  Aussteller nennen. Redirects folgt der Watchdog nicht, ein Redirect ist ein
  Befund. Der Pfad ist `/mcp` für `home-mcp` und `/sprachkurs/mcp` für den
  Sprachkurs. Einen Werkzeugaufruf prüft der Watchdog nicht, dafür bräuchte er
  ein Token. Beginnt der Aussteller nicht mit `https://`, gibt es einen Befund
  und keine Anfrage.
- Kein Aussteller, Secret gesetzt: Anfrage an den geheimen Pfad wie bisher.
- Beides leer: nichts zu prüfen.

Für `home-mcp` entscheidet `OIDC_ISSUER`. Für den Sprachkurs entscheidet
`SPRACHKURS_MCP_OIDC_ISSUER` gegenüber `SPRACHKURS_MCP_SECRET`. Das allgemeine
`OIDC_ISSUER` stellt den Sprachkurs nicht um, solange `SPRACHKURS_MCP_SECRET`
gesetzt ist. Erst wenn das Secret leer ist, gilt es als Rückfall.

## Wenn die Anmeldung abgelaufen ist

Die Access-Tokens sind kurz gültig, claude.ai holt sich mit dem Refresh-Token
selbst neue. Läuft auch das Refresh-Token ab oder wird es widerrufen, meldet
sich der Connector als nicht verbunden.

- In claude.ai den Connector öffnen und neu verbinden. Das führt wieder zu
  Zitadel.
- Routinen nutzen dieselbe Anmeldung. Hilft das Neuverbinden dort nicht,
  den Connector in der Routine einmal entfernen und wieder hinzufügen.
- Im Journal von `home-mcp` zeigen Zeilen `Token abgelehnt: <Fehlerart>`, woran
  es liegt: `ExpiredSignatureError` (abgelaufen), `InvalidAudienceError`
  (falsches Projekt), `InvalidIssuerError`, `InvalidSignatureError`, oder
  `fremder Benutzer (...1234)`.
- Wie lange Zitadel Access- und Refresh-Tokens ab Werk gültig hält, steht in
  den Einstellungen der Instanz. Die Laufzeit des Refresh-Tokens bestimmt, wie
  oft neu angemeldet werden muss.
