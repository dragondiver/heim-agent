# Anmeldung am MCP-Server über Zitadel

Der Zugang zu `home-mcp` (und `sprachkurs-mcp`) läuft über OAuth. Es steht
nichts Geheimes in der URL: claude.ai meldet sich bei Zitadel an und schickt bei
jeder Anfrage ein Token mit. Der Server prüft das Token selbst (Issue #64). Der
frühere geheime Pfad in der URL ist ausgebaut.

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

## Pflichtangaben

Die `.env` braucht `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_SUBJECTS` und
`MCP_PUBLIC_HOST`. Fehlt eine, startet der Server nicht und nennt im Journal,
welche. Ohne Audience und Benutzer-ID nähme er jedes Token der Instanz an.
`OIDC_ISSUER` muss mit `https://` beginnen. Nur Leerraum zählt als nicht
gesetzt.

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

## Rückweg

Es gibt keinen Schalter mehr. Wer zum geheimen Pfad zurück will, macht den PR
zum Ausbau des Secret-Modus rückgängig (Revert) und holt das Secret aus
1Password. Der Connector in claude.ai braucht dann wieder die alte URL mit dem
geheimen Pfad.

## Watchdog

`watchdog.py` prüft beide Connectoren auf die OAuth-Art. POST auf den
öffentlichen Pfad ohne Token. Erwartet wird 401 mit `resource_metadata` im
`WWW-Authenticate`, und die Metadaten müssen den Aussteller nennen. Redirects
folgt der Watchdog nicht, ein Redirect ist ein Befund. Der Pfad ist `/mcp` für
`home-mcp` und `/sprachkurs/mcp` für den Sprachkurs. Einen Werkzeugaufruf prüft
der Watchdog nicht, dafür bräuchte er ein Token.

Der Aussteller kommt für beide aus `OIDC_ISSUER`. Ist `OIDC_ISSUER` leer oder
beginnt nicht mit `https://`, meldet der Watchdog das als Befund und stellt
keine Anfrage. Ein Connector, dessen Host nicht gesetzt ist, gilt als nicht
konfiguriert und wird nicht geprüft.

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
