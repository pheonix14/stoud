"""Low-request access to public Drive files. Never retry during a rate-limit cooldown."""

import email.utils
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


class DriveUnavailable(Exception):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


_lock = threading.Lock()
_cooldowns = {}
_failures = {}
_metadata = {}
_inspection_locks = [threading.Lock() for _ in range(64)]
_TTL = 300
_AGENT = "Stoud-Video-Reader/1.0"
_auth_provider = None
_auth_refresh_provider = None


def set_auth_provider(provider_fn):
    """Register an optional callable returning a Google OAuth Bearer access token."""
    global _auth_provider
    _auth_provider = provider_fn


def set_auth_refresh_provider(refresh_fn):
    """Register a callable to clear cached OAuth tokens after a 401 response."""
    global _auth_refresh_provider
    _auth_refresh_provider = refresh_fn


def _get_auth_token():
    if _auth_provider is None:
        return ""
    try:
        return (_auth_provider() or "").strip()
    except Exception:
        return ""


def _api_meta_url(url):
    ident = file_id(url)
    if not ident:
        raise DriveUnavailable("Invalid Google Drive file link.")
    params = {"fields": "name,size,mimeType", "supportsAllDrives": "true"}
    resource_key = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("resourcekey")
    if resource_key:
        params["resourceKey"] = resource_key[0]
    return f"https://www.googleapis.com/drive/v3/files/{ident}?" + urllib.parse.urlencode(params)


def _api_media_url(url):
    ident = file_id(url)
    if not ident:
        raise DriveUnavailable("Invalid Google Drive file link.")
    params = {"alt": "media", "supportsAllDrives": "true"}
    resource_key = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("resourcekey")
    if resource_key:
        params["resourceKey"] = resource_key[0]
    return f"https://www.googleapis.com/drive/v3/files/{ident}?" + urllib.parse.urlencode(params)


def file_id(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.hostname not in ("drive.google.com", "drive.usercontent.google.com"):
            return None
        parts = parsed.path.strip("/").split("/")
        if len(parts) >= 3 and parts[:2] == ["file", "d"]:
            value = parts[2]
        else:
            value = urllib.parse.parse_qs(parsed.query).get("id", [None])[0]
        if value and all(c.isascii() and (c.isalnum() or c in "_-") for c in value):
            return value
    except ValueError:
        pass
    return None


def direct_url(url):
    ident = file_id(url)
    if not ident:
        raise DriveUnavailable("Invalid Google Drive file link.")
    params = {"id": ident, "export": "download", "confirm": "t"}
    resource_key = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("resourcekey")
    if resource_key:
        params["resourcekey"] = resource_key[0]
    return "https://drive.usercontent.google.com/download?" + urllib.parse.urlencode(params)


def _retry_seconds(value, fallback):
    if value:
        try:
            return max(1, int(value))
        except ValueError:
            try:
                return max(1, int(email.utils.parsedate_to_datetime(value).timestamp() - time.time()))
            except (ValueError, TypeError, OverflowError):
                pass
    return fallback


def open_file(url, byte_range=None):
    ident = file_id(url)
    if not ident:
        raise DriveUnavailable("Invalid Google Drive file link.")
    with _lock:
        remaining = int(_cooldowns.get(ident, 0) - time.monotonic())
    if remaining > 0:
        raise DriveUnavailable(f"Google Drive is rate limiting this file. Retry in {remaining} seconds.", remaining)

    for attempt in range(2):
        headers = {"User-Agent": _AGENT}
        if byte_range:
            headers["Range"] = byte_range
        token = _get_auth_token()
        using_oauth = bool(token)
        target_url = _api_media_url(url) if using_oauth else direct_url(url)
        if using_oauth:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = urllib.request.urlopen(urllib.request.Request(target_url, headers=headers), timeout=25)
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and using_oauth and attempt == 0 and _auth_refresh_provider is not None:
                exc.close()
                _auth_refresh_provider()
                continue
            if exc.code == 429:
                with _lock:
                    failures = _failures.get(ident, 0)
                    delay = _retry_seconds(exc.headers.get("Retry-After"), min(300, 5 * 2 ** min(failures, 6)))
                    _failures[ident] = failures + 1
                    _cooldowns[ident] = max(_cooldowns.get(ident, 0), time.monotonic() + delay)
                exc.close()
                raise DriveUnavailable(f"Google Drive is rate limiting this file. Retry in {delay} seconds.", delay) from None
            if exc.code in (401, 403, 404):
                exc.close()
                raise DriveUnavailable("Google Drive denied access or the file was not found. Check the file's sharing permissions.") from None
            raise
    if "text/html" in response.headers.get("Content-Type", "").lower():
        response.close()
        raise DriveUnavailable("Google Drive returned a page instead of video. Check sharing or try again later.")
    if byte_range and response.status != 206:
        response.close()
        raise DriveUnavailable("Google Drive did not accept the video range request.")
    with _lock:
        _cooldowns.pop(ident, None)
        _failures.pop(ident, None)
    return response


def inspect(url):
    import json
    ident = file_id(url)
    if not ident:
        raise DriveUnavailable("Invalid Google Drive file link.")
    gate = _inspection_locks[hash(ident) % len(_inspection_locks)]
    with gate:
        with _lock:
            entry = _metadata.get(ident)
            if entry and entry[0] > time.monotonic():
                return dict(entry[1])
        result = {"filesize_bytes": None}
        token = _get_auth_token()
        if token:
            try:
                req = urllib.request.Request(
                    _api_meta_url(url),
                    headers={"User-Agent": _AGENT, "Authorization": f"Bearer {token}", "Accept": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=15) as meta_resp:
                    meta = json.loads(meta_resp.read().decode("utf-8"))
                size_val = meta.get("size")
                result["filesize_bytes"] = int(size_val) if str(size_val).isdigit() else None
                if meta.get("name"):
                    result["title"] = meta["name"]
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and _auth_refresh_provider is not None:
                    _auth_refresh_provider()
                exc.close()
        if result["filesize_bytes"] is None:
            with open_file(url, "bytes=0-0") as response:
                content_range = response.headers.get("Content-Range", "")
                total = content_range.rsplit("/", 1)[-1]
                result["filesize_bytes"] = int(total) if total.isdigit() else None
        with _lock:
            _metadata[ident] = (time.monotonic() + _TTL, result)
            # Bound the inspection cache.
            if len(_metadata) > 256:
                expired = [key for key, value in _metadata.items() if value[0] <= time.monotonic()]
                for key in expired:
                    _metadata.pop(key, None)
                if len(_metadata) > 256:
                    _metadata.pop(next(iter(_metadata)))
        return dict(result)
