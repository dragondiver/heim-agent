"""Token-Pruefung (#64). Schluesselpaar im Test, JWKS-Abruf ersetzt, kein Netz."""

import asyncio
import json
import logging
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from heim_agent import mcp_server as srv
from heim_agent import oidc

ISSUER = "https://zitadel.example.test"
AUDIENCE = "projekt-123"
SUB = "benutzer-4711"
KID = "test-kid"


def _schluessel():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def privat():
    return _schluessel()


@pytest.fixture
def config():
    return oidc.OidcConfig(issuer=ISSUER, audience=AUDIENCE, subjects=frozenset({SUB}))


def _jwks(privat):
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(privat.public_key()))
    jwk.update(kid=KID, use="sig", alg="RS256")
    return {"keys": [jwk]}


@pytest.fixture
def verifier(config, privat, monkeypatch):
    client = jwt.PyJWKClient(f"{ISSUER}{oidc.JWKS_PFAD}")
    # Der einzige Netzzugriff des Clients; ersetzt durch das Test-JWKS.
    monkeypatch.setattr(client, "fetch_data", lambda: _jwks(privat))
    return oidc.OidcVerifier(config, jwks_client=client)


def _token(privat, **aenderung):
    jetzt = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": [AUDIENCE, "client-id-1"],
        "sub": SUB,
        "exp": jetzt + 600,
        "iat": jetzt,
        "client_id": "client-id-1",
    }
    claims.update(aenderung)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, privat, algorithm="RS256", headers={"kid": KID})


def test_gueltiges_token(verifier, privat):
    at = verifier.pruefen(_token(privat))
    assert at is not None
    assert at.subject == SUB and at.client_id == "client-id-1" and at.scopes == []


def test_audience_als_text_statt_liste(verifier, privat):
    assert verifier.pruefen(_token(privat, aud=AUDIENCE)) is not None


def test_falsche_audience(verifier, privat):
    assert verifier.pruefen(_token(privat, aud=["anderes-projekt"])) is None


def test_falscher_issuer(verifier, privat):
    assert verifier.pruefen(_token(privat, iss="https://boese.example.test")) is None


def test_abgelaufen(verifier, privat):
    assert verifier.pruefen(_token(privat, exp=int(time.time()) - 60)) is None


def test_fremde_benutzer_id(verifier, privat):
    assert verifier.pruefen(_token(privat, sub="benutzer-9999")) is None


@pytest.mark.parametrize("feld", ["exp", "iss", "aud", "sub"])
def test_pflichtfeld_fehlt(verifier, privat, feld):
    assert verifier.pruefen(_token(privat, **{feld: None})) is None


class _KaputterClient:
    def __init__(self, fehler):
        self.fehler = fehler

    def get_signing_key_from_jwt(self, token):
        raise self.fehler


@pytest.mark.parametrize(
    "fehler", [ValueError("kein JSON"), json.JSONDecodeError("x", "", 0), OSError("Netz")]
)
def test_kaputter_schluesselabruf_ist_abgelehnt_nicht_500(config, privat, fehler, caplog):
    caplog.set_level(logging.WARNING)
    v = oidc.OidcVerifier(config, jwks_client=_KaputterClient(fehler))
    token = _token(privat)
    assert v.pruefen(token) is None
    assert asyncio.run(v.verify_token(token)) is None
    assert type(fehler).__name__ in caplog.text
    assert token not in caplog.text


def test_kaputtes_token(verifier):
    assert verifier.pruefen("das-ist-kein-jwt") is None
    assert verifier.pruefen("") is None


def test_fremde_signatur(verifier):
    assert verifier.pruefen(_token(_schluessel())) is None


def test_alg_none(verifier):
    jetzt = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": SUB, "exp": jetzt + 600}
    token = jwt.encode(claims, None, algorithm="none", headers={"kid": KID})
    assert verifier.pruefen(token) is None


def test_hs256_mit_oeffentlichem_schluessel(verifier, privat):
    """Klassischer Angriff: das Token mit dem oeffentlichen Schluessel als
    HMAC-Geheimnis signieren. algorithms=["RS256"] muss es abweisen."""
    pem = privat.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    jetzt = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": SUB, "exp": jetzt + 600}
    # PyJWT verbietet das selbst; deshalb den HMAC von Hand bauen.
    import base64
    import hashlib
    import hmac

    def b64(b: bytes) -> bytes:
        return base64.urlsafe_b64encode(b).rstrip(b"=")

    kopf = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": KID}).encode())
    rumpf = b64(json.dumps(claims).encode())
    sig = b64(hmac.new(pem, kopf + b"." + rumpf, hashlib.sha256).digest())
    assert verifier.pruefen((kopf + b"." + rumpf + b"." + sig).decode()) is None


def test_verify_token_laeuft_im_thread(verifier, privat):
    at = asyncio.run(verifier.verify_token(_token(privat)))
    assert at is not None and at.subject == SUB
    assert asyncio.run(verifier.verify_token("müll")) is None


def test_log_enthaelt_kein_token_und_nur_vier_stellen_der_id(verifier, privat, caplog):
    caplog.set_level(logging.DEBUG)
    token = _token(privat, sub="benutzer-geheim-1234")
    verifier.pruefen(token)
    verifier.pruefen(_token(privat, aud="x"))
    text = caplog.text
    assert token not in text and token.split(".")[1] not in text
    assert "benutzer-geheim" not in text
    assert "...1234" in text
    assert "InvalidAudienceError" in text


# --- Konfiguration -----------------------------------------------------------


def test_config_ohne_issuer_ist_none():
    assert oidc.config_aus_env({}) is None
    assert oidc.config_aus_env({"OIDC_ISSUER": "  ", "OIDC_AUDIENCE": "x"}) is None


def test_config_vollstaendig():
    c = oidc.config_aus_env(
        {"OIDC_ISSUER": ISSUER + "/", "OIDC_AUDIENCE": AUDIENCE, "OIDC_SUBJECTS": " a , b,,"}
    )
    assert c == oidc.OidcConfig(ISSUER, AUDIENCE, frozenset({"a", "b"}))


@pytest.mark.parametrize(
    "issuer", ["http://zitadel.example.test", "zitadel.example.test", "ftp://x"]
)
def test_config_issuer_ohne_https_verweigert(issuer):
    env = {"OIDC_ISSUER": issuer, "OIDC_AUDIENCE": "x", "OIDC_SUBJECTS": "a"}
    with pytest.raises(oidc.OidcKonfigFehler, match="https://"):
        oidc.config_aus_env(env)


@pytest.mark.parametrize(
    "env, fehlt",
    [
        ({"OIDC_ISSUER": ISSUER, "OIDC_SUBJECTS": "a"}, "OIDC_AUDIENCE"),
        ({"OIDC_ISSUER": ISSUER, "OIDC_AUDIENCE": "x"}, "OIDC_SUBJECTS"),
        ({"OIDC_ISSUER": ISSUER, "OIDC_AUDIENCE": "x", "OIDC_SUBJECTS": " , "}, "OIDC_SUBJECTS"),
        ({"OIDC_ISSUER": ISSUER}, "OIDC_AUDIENCE und OIDC_SUBJECTS"),
    ],
)
def test_config_unvollstaendig_verweigert(env, fehlt):
    with pytest.raises(oidc.OidcKonfigFehler, match=fehlt):
        oidc.config_aus_env(env)


# --- Betriebsarten -----------------------------------------------------------

OAUTH_ENV = {
    "OIDC_ISSUER": ISSUER,
    "OIDC_AUDIENCE": AUDIENCE,
    "OIDC_SUBJECTS": SUB,
    "MCP_PUBLIC_HOST": "mcp.example.test",
}


def test_betriebsart_oauth():
    art, config = srv.betriebsart(dict(OAUTH_ENV))
    assert art == "oauth" and config.issuer == ISSUER


def test_betriebsart_secret():
    assert srv.betriebsart({"MCP_SECRET": "s"}) == ("secret", None)


def test_secret_nur_leerraum_zaehlt_als_nicht_gesetzt():
    with pytest.raises(SystemExit, match="weder OIDC_ISSUER"):
        srv.betriebsart({"MCP_SECRET": "  \t "})
    assert srv.betriebsart({"MCP_SECRET": " s "}) == ("secret", None)


def test_oauth_gewinnt_auch_gegen_leeres_secret():
    assert srv.betriebsart({**OAUTH_ENV, "MCP_SECRET": "  "})[0] == "oauth"


def test_start_ohne_beides_scheitert():
    with pytest.raises(SystemExit, match="weder OIDC_ISSUER"):
        srv.betriebsart({"MCP_PUBLIC_HOST": "x"})


def test_oauth_ohne_audience_scheitert():
    env = {k: v for k, v in OAUTH_ENV.items() if k != "OIDC_AUDIENCE"}
    with pytest.raises(SystemExit, match="OIDC_AUDIENCE"):
        srv.betriebsart(env)


def test_oauth_ohne_public_host_scheitert():
    env = {k: v for k, v in OAUTH_ENV.items() if k != "MCP_PUBLIC_HOST"}
    with pytest.raises(SystemExit, match="MCP_PUBLIC_HOST"):
        srv.betriebsart(env)


def test_beides_gesetzt_oauth_gewinnt_und_logzeile(caplog):
    caplog.set_level(logging.INFO)
    art, _ = srv.betriebsart({**OAUTH_ENV, "MCP_SECRET": "s"})
    assert art == "oauth"
    assert "OAuth gilt" in caplog.text
    assert "MCP_SECRET" in caplog.text and "s'" not in caplog.text


def _main_starten(monkeypatch, env):
    for k in ("OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_SUBJECTS", "MCP_SECRET", "MCP_PUBLIC_HOST"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    aufrufe = []
    monkeypatch.setattr(srv.uvicorn, "run", lambda app, **kw: aufrufe.append(app))
    srv.main()
    return aufrufe[0]


def test_main_oauth_baut_app_ohne_secret_pfad(monkeypatch):
    app = _main_starten(monkeypatch, OAUTH_ENV)
    with TestClient(app) as c:
        assert c.post("/mcp", json={}).status_code == 401
        assert c.post("/irgendwas/mcp", json={}).status_code == 404


def test_main_ohne_beides_scheitert(monkeypatch):
    with pytest.raises(SystemExit):
        _main_starten(monkeypatch, {})


# --- App-Ebene ---------------------------------------------------------------

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
KOPF = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def oauth_app(config, verifier, monkeypatch):
    from mcp.server.auth.settings import AuthSettings

    server = srv.server_bauen(
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=ISSUER,
            resource_server_url="https://mcp.example.test/mcp",
            validate_token_resource=False,
        ),
    )
    return srv.app_bauen(server, srv.OAUTH_PFAD, "mcp.example.test")


def test_app_ohne_token_401_mit_verweis(oauth_app):
    with TestClient(oauth_app) as c:
        r = c.post("/mcp", json=INIT, headers=KOPF)
    assert r.status_code == 401
    assert "resource_metadata=" in r.headers["www-authenticate"]


def test_app_metadaten_nennen_den_issuer(oauth_app):
    with TestClient(oauth_app) as c:
        r = c.get("/.well-known/oauth-protected-resource/mcp")
    assert r.status_code == 200
    meta = r.json()
    assert [a.rstrip("/") for a in meta["authorization_servers"]] == [ISSUER]
    assert meta["resource"].rstrip("/") == "https://mcp.example.test/mcp"


def test_app_falsches_token_401(oauth_app, privat):
    kopf = {**KOPF, "Authorization": f"Bearer {_token(privat, aud='x')}"}
    with TestClient(oauth_app) as c:
        assert c.post("/mcp", json=INIT, headers=kopf).status_code == 401


def test_app_mit_gueltigem_token_kommt_durch(oauth_app, privat):
    kopf = {**KOPF, "Authorization": f"Bearer {_token(privat)}", "Host": "mcp.example.test"}
    with TestClient(oauth_app, base_url="https://mcp.example.test") as c:
        r = c.post("/mcp", json=INIT, headers=kopf)
    assert r.status_code == 200, r.text
    assert "agent-tasks" in r.text


def test_secret_modus_app_antwortet_nur_am_geheimen_pfad(monkeypatch):
    app = _main_starten(
        monkeypatch, {"MCP_SECRET": "geheim", "MCP_PUBLIC_HOST": "mcp.example.test"}
    )
    with TestClient(app, base_url="https://mcp.example.test") as c:
        assert c.post("/geheim/mcp", json=INIT, headers=KOPF).status_code == 200
        assert c.post("/mcp", json=INIT, headers=KOPF).status_code == 404


def test_werkzeuge_in_beiden_servern_gleich(config, verifier):
    oauth = srv.oauth_server_bauen(config, "mcp.example.test")
    namen = lambda s: sorted(t.name for t in asyncio.run(s.list_tools()))  # noqa: E731
    assert namen(oauth) == namen(srv.mcp) == sorted(f.__name__ for f in srv.WERKZEUGE)
    assert len(namen(srv.mcp)) == 6
