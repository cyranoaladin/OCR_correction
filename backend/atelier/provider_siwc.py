"""Open-source/local ChatGPT token sharing through the public OAuth flow."""

import base64
from dataclasses import dataclass
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import math
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4
import webbrowser

import httpx
import jwt

from .provider_storage import INITIAL_REVISION, ProviderError, load_record, record_lock, require_revision, save_record

ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
JWKS = ISSUER + "/.well-known/jwks.json"
DISCOVERY = ISSUER + "/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPES = {"resource.invoke", "chatgpt.tokens.use.direct"}
APP_NAME = "Atelier de correction"
PLACEHOLDER_CLIENT = "dynamic_agent_client"
CALLBACK = "/auth/callback"
INDEX = "chatgpt.json"
HOST = "chatgpt-host.json"

_BROWSER_LOCK = threading.Lock()
_BROWSER_STATUS = {}
_BROWSER_LIFETIME = 300


@dataclass(frozen=True, repr=False)
class SignIn:
    url: str
    callback_uri: str
    state: str
    nonce: str
    verifier: str
    account_id: str | None
    client_id: str
    expires_at: float
    generation: str


def _account_file(account_id):
    if not isinstance(account_id, str) or not re.fullmatch(r"[0-9a-f]{64}", account_id):
        raise ProviderError("auth", "Choisissez une connexion ChatGPT enregistrée.")
    return f"chatgpt-{account_id}.json"


def _account(root, account_id):
    if not account_id:
        return {}
    return load_record(root, _account_file(account_id))


def _has_plan(record):
    return PLAN_SCOPES <= set(record.get("scopes", []))


def _host_id(root):
    with record_lock(root, HOST):
        host = load_record(root, HOST)
        if not host.get("id"):
            host = {"id": "urn:uuid:" + str(uuid4())}
            save_record(root, HOST, host)
        return host["id"]


def signin_attempt(root, callback_uri, account_id=None):
    callback = urlsplit(callback_uri)
    if (callback.scheme != "http" or callback.hostname != "127.0.0.1" or not callback.port
            or callback.path != CALLBACK or callback.query or callback.fragment
            or callback.netloc != f"127.0.0.1:{callback.port}"):
        raise ProviderError("invalid_input", "Retour de connexion locale invalide.")
    index = load_record(root, INDEX)
    current = _account(root, account_id)
    client_id = current.get("client_id", PLACEHOLDER_CLIENT)
    if account_id and client_id == PLACEHOLDER_CLIENT:
        raise ProviderError("auth", "Compte ChatGPT absent de cette installation.")
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
    params = {
        "client_id": client_id, "ext_agent_host_id": _host_id(root), "response_type": "code",
        "redirect_uri": callback_uri, "scope": SCOPES, "resource": RESOURCE, "state": state,
        "nonce": nonce, "code_challenge_method": "S256", "code_challenge": challenge,
    }
    if client_id == PLACEHOLDER_CLIENT:
        params["agent_name_hint"] = APP_NAME
    elif current.get("plan_declined"):
        params["prompt"] = "consent"
    return SignIn(AUTHORIZE + "?" + urlencode(params), callback_uri, state, nonce, verifier,
                  account_id, client_id, time.monotonic() + _BROWSER_LIFETIME,
                  index.get("generation", ""))


def _auth_json(method, url, **kwargs):
    try:
        with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
            response = client.request(method, url, **kwargs)
            if not response.is_success:
                if response.status_code >= 500:
                    raise ProviderError("unavailable", "Service de connexion ChatGPT indisponible.")
                try:
                    details = response.json()
                    code = details.get("error") if isinstance(details, dict) else None
                except ValueError:
                    code = None
                if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", code):
                    code = None
                raise ProviderError("auth", "Autorisation ChatGPT refusée ou expirée. Reconnectez le compte.",
                                    remote_code=code, http_status=response.status_code)
            data = response.json()
    except httpx.RequestError:
        raise ProviderError("offline", "Serveur de connexion ChatGPT inaccessible.") from None
    except ValueError:
        raise ProviderError("auth", "Réponse de connexion ChatGPT illisible.") from None
    if not isinstance(data, dict):
        raise ProviderError("auth", "Réponse de connexion ChatGPT invalide.")
    return data


def _token_exchange(grant):
    return _auth_json("POST", TOKEN, data=grant)


def _verify_id_token(token, client_id, nonce):
    if not isinstance(token, str) or len(token) > 65536:
        raise ProviderError("auth", "Le serveur n'a fourni aucune identité vérifiable.")
    try:
        header = jwt.get_unverified_header(token)
        key_id = header.get("kid")
        if not isinstance(key_id, str) or not key_id or header.get("alg") != "RS256":
            raise jwt.InvalidTokenError()
        keys = _auth_json("GET", JWKS).get("keys", [])
        key = next(item for item in keys if isinstance(item, dict) and item.get("kid") == key_id
                   and item.get("kty") == "RSA" and item.get("use", "sig") == "sig")
        public_key = jwt.PyJWK.from_dict(key, algorithm="RS256").key
        claims = jwt.decode(token, public_key, algorithms=["RS256"], issuer=ISSUER,
                            audience=client_id, options={"require": ["sub", "exp", "iat", "nonce"]},
                            leeway=5)
        if claims["nonce"] != nonce or not claims["sub"]:
            raise jwt.InvalidTokenError()
        audience = claims["aud"]
        if isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != client_id:
            raise jwt.InvalidTokenError()
    except (jwt.PyJWTError, StopIteration, TypeError, ValueError):
        raise ProviderError("auth", "Impossible de valider l'identité ChatGPT.") from None
    return claims


def _expiry(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    if isinstance(value, str):
        try:
            point = datetime.fromisoformat(value)
            if point.tzinfo:
                return point.timestamp()
        except ValueError:
            pass
    return None


def _credentials(data, previous_scopes=None):
    expiry = data.get("expires_in")
    access = data.get("access_token")
    refresh = data.get("refresh_token")
    scope = data.get("scope")
    token_type = data.get("token_type")
    if (not isinstance(token_type, str) or token_type.lower() != "bearer" or not isinstance(access, str)
            or not access or not re.fullmatch(r"[!-~]{1,65536}", access)
            or type(expiry) not in {int, float} or not math.isfinite(expiry) or not 0 < expiry <= 86400
            or (refresh is not None and (not isinstance(refresh, str) or not refresh))):
        raise ProviderError("auth", "Identifiants de connexion ChatGPT incomplets.")
    scopes = scope.split() if isinstance(scope, str) else (previous_scopes or [])
    return {"access_token": access, "refresh_token": refresh, "scopes": scopes,
            "expires_at": time.time() + expiry, "earliest_refresh_at": _expiry(data.get("earliest_refresh_at"))}


def complete_signin(root, attempt, query):
    state = query.get("state")
    if not isinstance(state, str) or not state.isascii() or not secrets.compare_digest(state, attempt.state):
        raise ProviderError("auth", "État de session ChatGPT invalide.")
    if attempt.expires_at < time.monotonic():
        raise ProviderError("auth", "La session de connexion a expiré.")
    if query.get("error"):
        raise ProviderError("auth", "Vous pouvez reprendre la connexion ChatGPT depuis les paramètres.")
    callback_client = query.get("client_id")
    client = attempt.client_id
    if client == PLACEHOLDER_CLIENT:
        client = callback_client
        if not isinstance(client, str) or not re.fullmatch(r"oaiapp_[A-Za-z0-9_-]{1,200}", client):
            raise ProviderError("auth", "Inscription ChatGPT incomplète.")
    elif callback_client and client != callback_client:
        raise ProviderError("auth", "L'inscription ChatGPT ne correspond pas au compte sélectionné.")
    code = query.get("code")
    if not isinstance(code, str) or not code or len(code) > 4096:
        raise ProviderError("auth", "Code de connexion ChatGPT absent ou invalide.")
    tokens = _token_exchange({
        "grant_type": "authorization_code", "client_id": client, "code": code,
        "code_verifier": attempt.verifier, "redirect_uri": attempt.callback_uri, "resource": RESOURCE,
    })
    identity = _verify_id_token(tokens.get("id_token"), client, attempt.nonce)
    account_id = hashlib.sha256(f"{ISSUER}\0{client}\0{identity['sub']}".encode()).hexdigest()
    if attempt.account_id and account_id != attempt.account_id:
        raise ProviderError("auth", "Le compte ChatGPT connecté ne correspond pas au compte sélectionné.")
    raw_scope = tokens.get("scope")
    granted = set(raw_scope.split()) if isinstance(raw_scope, str) else set()
    plan_authorized = PLAN_SCOPES <= granted
    credentials = _credentials(tokens) if plan_authorized else {"plan_declined": True}
    email = identity.get("email")
    if not isinstance(email, str) or identity.get("email_verified") is not True:
        email = None
    credentials.update({"account_id": account_id, "client_id": client, "issuer": ISSUER,
                        "subject": identity["sub"], "email": email})
    if plan_authorized:
        credentials["id_token"] = tokens["id_token"]
    with record_lock(root, INDEX):
        index = load_record(root, INDEX)
        if index.get("generation", "") != attempt.generation:
            raise ProviderError("auth", "La session a été remplacée par une autre sélection de connexion.")
        current_records = list(index.get("accounts", []))
        if account_id not in current_records:
            current_records.append(account_id)
        save_record(root, _account_file(account_id), credentials)
        index["accounts"] = current_records
        index.pop("revocation_confirmed", None)
        if not index.get("active_account") and plan_authorized:
            index["active_account"] = account_id
        elif index.get("active_account") == account_id and not plan_authorized:
            index["active_account"] = None
        index["generation"] = uuid4().hex
        save_record(root, INDEX, index)
    if not plan_authorized:
        raise ProviderError("auth", "La connexion est enregistrée. L'autorisation d'utiliser le forfait manque.")
    return account_id


def account_identity(root):
    index = load_record(root, INDEX)
    account_id = index.get("active_account")
    record = _account(root, account_id)
    return account_id if _session_usable(record) else None


def _session_usable(record):
    expires_at = _expiry(record.get("expires_at"))
    if not (_has_plan(record) and record.get("access_token") and expires_at):
        return False
    now = time.time()
    return now < expires_at or bool(record.get("refresh_token") and
                                   now >= (_expiry(record.get("earliest_refresh_at")) or 0))


def status(root):
    index = load_record(root, INDEX)
    accounts = []
    active = index.get("active_account")
    for account_id in index.get("accounts", []):
        account = _account(root, account_id)
        if account:
            accounts.append({"id": account_id, "email": account.get("email"),
                             "registration": account.get("client_id"), "plan_allowed": _has_plan(account),
                             "connected": bool(account.get("access_token")),
                             "session": "ready" if _session_usable(account) else "reauthorize",
                             "expires_at": account.get("expires_at")})
    with _BROWSER_LOCK:
        browser = _BROWSER_STATUS.get(root.resolve(), {"state": "idle"})
        signin = {name: browser[name] for name in ("state", "message") if name in browser}
    configured = any(account["id"] == active and account["session"] == "ready" for account in accounts)
    return {"configured": configured, "accounts": accounts, "active_account": active,
            "revision": index.get("generation") or INITIAL_REVISION,
            "balance": None, "signin": signin,
            "usage_url": "https://chatgpt.com/settings/usage",
            "revocation_confirmed": index.get("revocation_confirmed")}


def select_account(root, account_id, *, revision=None):
    with record_lock(root, INDEX):
        index = load_record(root, INDEX)
        require_revision(revision, index.get("generation") or INITIAL_REVISION)
        if account_id not in index.get("accounts", []) or not _session_usable(_account(root, account_id)):
            raise ProviderError("auth", "Réautorisez ce compte avant de le sélectionner.")
        if index.get("active_account") == account_id:
            return
        index["active_account"] = account_id
        index["generation"] = uuid4().hex
        save_record(root, INDEX, index)


def _revoke_refresh(record):
    for delay in (0, 0.5, 1.5):
        time.sleep(delay)
        try:
            discovery = _auth_json("GET", DISCOVERY)
            endpoint = discovery.get("revocation_endpoint")
            if not isinstance(endpoint, str):
                return False
            address = urlsplit(endpoint)
            if (address.scheme, address.netloc) != ("https", "auth.openai.com") or not address.path:
                return False
            with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
                response = client.post(endpoint, data={
                    "token": record["refresh_token"], "token_type_hint": "refresh_token",
                    "client_id": record["client_id"],
                })
            if response.status_code < 500:
                return response.status_code == 200
        except httpx.RequestError:
            continue
        except ProviderError as error:
            if error.code not in {"offline", "unavailable"}:
                return False
    return False


def disconnect(root, account_id=None, *, revision=None):
    with record_lock(root, INDEX):
        index = load_record(root, INDEX)
        require_revision(revision, index.get("generation") or INITIAL_REVISION)
        account_id = account_id or index.get("active_account")
        if account_id is not None:
            record = _account(root, account_id)
            if not record:
                raise ProviderError("auth", "Compte ChatGPT absent de cette installation.")
            revocation = _revoke_refresh(record) if record.get("refresh_token") else None
            index["revocation_confirmed"] = revocation
            if account_id == index.get("active_account"):
                index["active_account"] = None
            kept = {key: record[key] for key in ("account_id", "client_id", "issuer", "subject", "email")}
            save_record(root, _account_file(account_id), kept)
        index["generation"] = uuid4().hex
        save_record(root, INDEX, index)


def access_credentials(root):
    with record_lock(root, INDEX):
        index = load_record(root, INDEX)
        account_id = index.get("active_account")
        record = _account(root, account_id)
        if not record or not _has_plan(record):
            raise ProviderError("auth", "Connectez puis sélectionnez un forfait ChatGPT autorisé.")
        now = time.time()
        expires_at = _expiry(record.get("expires_at"))
        if not expires_at:
            raise ProviderError("auth", "Session ChatGPT sans date de validité. Reconnectez le compte.")
        can_refresh = record.get("refresh_token") and now >= (record.get("earliest_refresh_at") or 0)
        if now + 30 >= expires_at and can_refresh:
            try:
                data = _token_exchange({
                    "grant_type": "refresh_token", "client_id": record["client_id"],
                    "refresh_token": record["refresh_token"], "resource": RESOURCE,
                })
            except ProviderError as error:
                if error.remote_code in {"invalid_grant", "invalid_refresh_token", "token_expired",
                                         "refresh_token_expired", "refresh_token_invalidated",
                                         "refresh_token_reused"}:
                    kept = {key: record[key] for key in ("account_id", "client_id", "issuer", "subject", "email")}
                    save_record(root, _account_file(account_id), kept)
                    index["active_account"] = None
                    index["generation"] = uuid4().hex
                    save_record(root, INDEX, index)
                raise
            refreshed = _credentials(data, previous_scopes=record["scopes"])
            if not refreshed["refresh_token"]:
                raise ProviderError("auth", "Le renouvellement ChatGPT n'a pas remplacé le jeton.")
            record.update(refreshed)
            save_record(root, _account_file(account_id), record)
        elif now >= expires_at:
            raise ProviderError("auth", "Session ChatGPT expirée. Reconnectez le compte sélectionné.")
        if not _has_plan(record):
            raise ProviderError("auth", "Le forfait n'est plus autorisé pour ce compte.")
        return record["access_token"], account_id


class _LoopbackServer(HTTPServer):
    timeout = 1

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(3)
        return connection, address


def resume_browser_signin(root):
    with _BROWSER_LOCK:
        status = _BROWSER_STATUS.get(root.resolve(), {})
        return status.get("authorization_url") if time.monotonic() < status.get("expires_at", 0) else None


def start_browser_signin(root, account_id=None):
    key = root.resolve()

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_):
            return

        def _reply(self, code, message):
            content = message.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path != CALLBACK or self.headers.get("Host") != f"127.0.0.1:{server.server_port}":
                self._reply(404, "Page de connexion introuvable.")
                return
            try:
                params = parse_qs(parsed.query, max_num_fields=12)
            except ValueError:
                self._reply(400, "Paramètres de connexion invalides.")
                return
            if any(len(values) != 1 for values in params.values()):
                self._reply(400, "Paramètres de connexion ambigus.")
                return
            query = {name: values[0] for name, values in params.items()}
            state = query.get("state", "")
            if not state.isascii() or not secrets.compare_digest(state, attempt.state) or finished.is_set():
                self._reply(400, "État de session invalide.")
                return
            finished.set()
            with _BROWSER_LOCK:
                browser_status.pop("authorization_url", None)
                browser_status.pop("expires_at", None)
            try:
                complete_signin(root, attempt, query)
            except ProviderError as error:
                with _BROWSER_LOCK:
                    browser_status.update(state="failed", message=str(error))
                self._reply(400, str(error))
            except Exception:
                with _BROWSER_LOCK:
                    browser_status.update(state="failed", message="Impossible d'enregistrer la connexion.")
                self._reply(500, "Impossible d'enregistrer la connexion.")
            else:
                with _BROWSER_LOCK:
                    browser_status.update(state="succeeded")
                self._reply(200, "Connexion ChatGPT enregistrée. Vous pouvez fermer cet onglet.")

    finished = threading.Event()
    with _BROWSER_LOCK:
        if _BROWSER_STATUS.get(key, {}).get("state") == "pending":
            raise ProviderError("auth", "Une connexion ChatGPT est déjà en attente dans le navigateur.")
        try:
            server = _LoopbackServer(("127.0.0.1", 0), Callback)
        except OSError:
            raise ProviderError("unavailable", "Impossible d'ouvrir le retour de connexion locale.") from None
        try:
            attempt = signin_attempt(root, f"http://127.0.0.1:{server.server_port}{CALLBACK}", account_id)
        except Exception:
            server.server_close()
            raise
        browser_status = {"state": "pending", "authorization_url": attempt.url, "expires_at": attempt.expires_at}
        _BROWSER_STATUS[key] = browser_status

    def expire():
        browser_status.clear()
        browser_status.update(state="expired", message="Reprenez la connexion depuis les paramètres.")

    def listen():
        try:
            with server:
                while not finished.is_set() and time.monotonic() < attempt.expires_at:
                    server.handle_request()
        finally:
            with _BROWSER_LOCK:
                if browser_status["state"] == "pending":
                    expire()

    threading.Thread(target=listen, name="atelier-chatgpt-callback", daemon=True).start()
    try:
        opened = webbrowser.open(attempt.url, new=2)
    except (OSError, webbrowser.Error):
        opened = False
    with _BROWSER_LOCK:
        if "expires_at" in browser_status and time.monotonic() >= browser_status["expires_at"]:
            expire()
        if browser_status["state"] == "expired":
            raise ProviderError("auth", "La session de connexion a expiré. Reprenez la connexion depuis les paramètres.")
        if not opened and "authorization_url" in browser_status:
            return {"state": "pending", "authorization_url": browser_status["authorization_url"]}
        return {"state": browser_status["state"]}
