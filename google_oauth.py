"""Optional Google OAuth 2.0 helper for authenticated Google Drive streaming (drive.readonly)."""

import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_DRIVE_ABOUT_URL = "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)"

_lock = threading.Lock()
_cached_access_token = {"token": "", "expires_at": 0.0, "refresh_token": ""}
_pending_states = {}
_credentials_provider = None


def set_credentials_provider(provider_fn):
    """Register a callable returning {'client_id', 'client_secret', 'redirect_uri'} from stoud_gcloud."""
    global _credentials_provider
    _credentials_provider = provider_fn


def _stored_creds():
    if _credentials_provider is None:
        return {}
    try:
        data = _credentials_provider()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_client_id():
    env_val = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    if env_val:
        return env_val
    return (_stored_creds().get("client_id") or "").strip()


def get_client_secret():
    env_val = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if env_val:
        return env_val
    return (_stored_creds().get("client_secret") or "").strip()


def get_credentials_source():
    if os.environ.get("GOOGLE_CLIENT_ID", "").strip() and os.environ.get("GOOGLE_CLIENT_SECRET", "").strip():
        return "env"
    stored = _stored_creds()
    if (stored.get("client_id") or "").strip() and (stored.get("client_secret") or "").strip():
        return stored.get("source") or "stoud_gcloud"
    return "none"


def is_configured():
    return bool(get_client_id() and get_client_secret())


def resolve_redirect_uri(request_url_root=""):
    explicit = os.environ.get("GOOGLE_REDIRECT_URI", "").strip()
    if explicit:
        return explicit
    stored_uri = (_stored_creds().get("redirect_uri") or "").strip()
    if stored_uri:
        return stored_uri
    render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if render_url:
        return f"{render_url}/api/auth/google/callback"
    base = (request_url_root or "").strip().rstrip("/")
    if base.startswith("http://") and "127.0.0.1" not in base and "localhost" not in base:
        base = "https://" + base[len("http://"):]
    return f"{base}/api/auth/google/callback"


def create_state():
    state = secrets.token_urlsafe(24)
    now = time.monotonic()
    with _lock:
        expired = [k for k, ts in _pending_states.items() if ts <= now]
        for k in expired:
            _pending_states.pop(k, None)
        _pending_states[state] = now + 600
    return state


def consume_state(state):
    if not state:
        return False
    now = time.monotonic()
    with _lock:
        expiry = _pending_states.pop(state, None)
    return bool(expiry and expiry > now)


def build_auth_url(redirect_uri, state):
    params = {
        "client_id": get_client_id(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": DRIVE_READONLY_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"


def _post_token_form(fields):
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(
        GOOGLE_TOKEN_URL,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "Stoud-Google-OAuth/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def exchange_code_for_tokens(code, redirect_uri):
    return _post_token_form({
        "client_id": get_client_id(),
        "client_secret": get_client_secret(),
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    })


def refresh_access_token(refresh_token):
    tokens = _post_token_form({
        "client_id": get_client_id(),
        "client_secret": get_client_secret(),
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    })
    access_token = tokens.get("access_token", "")
    expires_in = int(tokens.get("expires_in") or 3600)
    with _lock:
        _cached_access_token["token"] = access_token
        _cached_access_token["expires_at"] = time.monotonic() + max(60, expires_in - 60)
        _cached_access_token["refresh_token"] = refresh_token
    return access_token


def clear_cache():
    with _lock:
        _cached_access_token["token"] = ""
        _cached_access_token["expires_at"] = 0.0
        _cached_access_token["refresh_token"] = ""


def fetch_user_email(access_token):
    if not access_token:
        return ""
    req = urllib.request.Request(
        GOOGLE_DRIVE_ABOUT_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "Stoud-Google-OAuth/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data.get("user") or {}).get("emailAddress", "")
    except Exception:
        return ""


def get_valid_access_token(refresh_token_provider):
    if not is_configured() or refresh_token_provider is None:
        return ""
    refresh_token = (refresh_token_provider() or "").strip()
    if not refresh_token:
        return ""
    now = time.monotonic()
    with _lock:
        if (
            _cached_access_token["token"]
            and _cached_access_token["refresh_token"] == refresh_token
            and _cached_access_token["expires_at"] > now
        ):
            return _cached_access_token["token"]
    try:
        return refresh_access_token(refresh_token)
    except Exception:
        return ""
