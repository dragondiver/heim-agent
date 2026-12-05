"""Token-Pruefung fuer den MCP-Server (#64).

Zitadel Cloud ist der Authorization Server, er stellt die Tokens aus. Dieser
Server prueft sie selbst: Signatur ueber die oeffentlichen Schluessel des
Ausstellers (JWKS), Aussteller, Audience (die Projekt-ID in Zitadel) und die
Benutzer-ID. Nichts davon geht ueber einen Rueckruf zu Zitadel pro Anfrage;
nur die Schluessel werden gelegentlich neu geholt.

Ins Log kommt nie ein Token und nie sein Inhalt. Bei einer Ablehnung steht
dort nur die Art des Fehlers, bei einem fremden Benutzer hoechstens die
letzten vier Stellen der ID.
"""

import asyncio
import logging
import os
from dataclasses import dataclass

import jwt
from mcp.server.auth.provider import AccessToken

log = logging.getLogger("home-mcp.oidc")

# Zitadel liefert die Schluessel unter diesem Pfad (nicht unter /.well-known).
JWKS_PFAD = "/oauth/v2/keys"
# Wie lange die Schluessel im Speicher bleiben, ohne neu geholt zu werden.
JWKS_LEBENSDAUER_S = 3600


class OidcKonfigFehler(Exception):
    """OIDC_ISSUER ist gesetzt, aber die uebrigen Angaben fehlen."""


@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    audience: str
    subjects: frozenset[str]


def betrieb(issuer: str, secret: str) -> str | None:
    """Die eine Regel, nach der Server und Waechter die Betriebsart waehlen.

    "oauth", wenn der Aussteller gesetzt ist (auch wenn das Secret noch
    daneben steht), sonst "secret", wenn das Secret gesetzt ist, sonst None.
    Nur Leerraum zaehlt als nicht gesetzt.
    """
    if issuer.strip():
        return "oauth"
    if secret.strip():
        return "secret"
    return None


def issuer_ist_https(issuer: str) -> bool:
    return issuer.strip().lower().startswith("https://")


def config_aus_env(env: dict[str, str] | None = None) -> OidcConfig | None:
    """Liest OIDC_ISSUER, OIDC_AUDIENCE und OIDC_SUBJECTS.

    None heisst: OIDC_ISSUER ist nicht gesetzt, der Server laeuft im
    Secret-Modus. Ist der Aussteller gesetzt und eine der beiden anderen
    Angaben leer, gibt es einen Fehler. Ein Server, der jedes Token seines
    Ausstellers annimmt, waere offener als der geheime Pfad.
    """
    env = os.environ if env is None else env
    issuer = env.get("OIDC_ISSUER", "").strip().rstrip("/")
    if not issuer:
        return None
    if not issuer_ist_https(issuer):
        raise OidcKonfigFehler(
            "OIDC_ISSUER muss mit https:// beginnen. Ueber eine unverschluesselte "
            "Adresse liessen sich die Schluessel zur Token-Pruefung unterschieben."
        )
    audience = env.get("OIDC_AUDIENCE", "").strip()
    subjects = frozenset(s.strip() for s in env.get("OIDC_SUBJECTS", "").split(",") if s.strip())
    fehlt = [
        name
        for name, wert in (("OIDC_AUDIENCE", audience), ("OIDC_SUBJECTS", subjects))
        if not wert
    ]
    if fehlt:
        raise OidcKonfigFehler(
            f"OIDC_ISSUER ist gesetzt, aber {' und '.join(fehlt)} "
            f"{'ist' if len(fehlt) == 1 else 'sind'} leer. Ohne Audience und "
            "Benutzer-ID wuerde der Server jedes Token des Ausstellers annehmen; "
            "er startet deshalb nicht."
        )
    return OidcConfig(issuer=issuer, audience=audience, subjects=subjects)


def _kuerzel(sub: str) -> str:
    return f"...{sub[-4:]}"


class OidcVerifier:
    """Prueft Zitadel-Access-Tokens (JWT, RS256). Erfuellt das TokenVerifier-Protokoll des SDK."""

    def __init__(self, config: OidcConfig, jwks_client: jwt.PyJWKClient | None = None) -> None:
        self._config = config
        self._jwks = jwks_client or jwt.PyJWKClient(
            f"{config.issuer}{JWKS_PFAD}", cache_keys=True, lifespan=JWKS_LEBENSDAUER_S
        )

    def pruefen(self, token: str) -> AccessToken | None:
        """Blockierend (PyJWKClient holt die Schluessel per urllib)."""
        try:
            key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self._config.issuer,
                audience=self._config.audience,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except Exception as e:  # noqa: BLE001 — jeder Fehler beim Schluesselabruf oder
            # Dekodieren (kaputtes JWKS, Netz, ...) heisst abgelehnt, nie 500.
            log.warning("Token abgelehnt: %s", type(e).__name__)
            return None
        sub = str(claims["sub"])
        if sub not in self._config.subjects:
            log.warning("Token abgelehnt: fremder Benutzer (%s)", _kuerzel(sub))
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or ""),
            scopes=[],
            expires_at=int(claims["exp"]),
            subject=sub,
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        return await asyncio.to_thread(self.pruefen, token)
