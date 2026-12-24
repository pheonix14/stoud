import base64
import copy
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import backupbase as _backupbase
except ImportError:
    _backupbase = None

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")


class SettingsManager:
    """Keep one in-memory configuration and persist changes atomically."""

    def __init__(self, filepath=CONFIG_PATH, supabase_url=None, supabase_key=None, supabase_enabled=None):
        self.filepath = filepath
        self.lock = threading.RLock()
        self._backup_lock = threading.Lock()
        self._supabase_lock = threading.Lock()
        fallback_url = (getattr(_backupbase, "SUPABASE_URL", "") or "") if _backupbase else ""
        fallback_key = (getattr(_backupbase, "SUPABASE_KEY", "") or "") if _backupbase else ""
        raw_url = supabase_url if supabase_url is not None else (os.environ.get("SUPABASE_URL", "").strip() or fallback_url)
        raw_key = supabase_key if supabase_key is not None else (os.environ.get("SUPABASE_KEY", "").strip() or fallback_key)
        self.supabase_url = raw_url.strip().rstrip("/")
        self.supabase_key = raw_key.strip()
        if supabase_enabled is not None:
            enabled_value = supabase_enabled
        elif "SUPABASE_ENABLED" in os.environ:
            enabled_value = os.environ.get("SUPABASE_ENABLED", "")
        else:
            enabled_value = "true" if (self.supabase_url and self.supabase_key) else "false"
        self.supabase_enabled = str(enabled_value).lower() in {"1", "true", "yes", "on"} and bool(self.supabase_url and self.supabase_key)
        self.supabase_last_sync = None
        self.supabase_last_error = ""
        self.supabase_ready = False
        self.gcloud_table_error = ""
        self._gcloud_row = {
            "client_id": "",
            "client_secret": "",
            "redirect_uri": "",
            "refresh_token": "",
            "email": "",
        }
        self.config = self._load_local()
        self._resume_active_stream = self._idle_stream()
        self.config["active_stream"] = self._idle_stream()
        if self.supabase_enabled:
            self.sync_from_supabase(seed_if_missing=True)
            self.load_gcloud_from_supabase()
        elif self.config.get("settings", {}).get("github_backup", {}).get("enabled"):
            self.sync_from_github()

    @staticmethod
    def _idle_stream():
        return {
            "status": "idle",
            "current_video": None,
            "start_time": None,
            "pid": None,
            "log_file": None,
        }

    def _get_template_config(self):
        render_url = os.environ.get("RENDER_EXTERNAL_URL", "")
        return {
            "settings": {
                "destinations": [
                    {
                        "id": "youtube-default",
                        "name": "YouTube Live",
                        "rtmp_url": "rtmp://a.rtmp.youtube.com/live2",
                        "stream_key": "",
                        "enabled": True,
                    }
                ],
                "quality": "copy",
                "loop_current_video": False,
                "budget_mode": True,
                "auto_shard_drive": True,
                "shard_duration_minutes": 30,
                "portrait_mode": False,
                "github_backup": {
                    "enabled": False,
                    "repo": "",
                    "branch": "main",
                    "token": "",
                    "path": "stoud-config.json",
                },
                "google_oauth": {
                    "client_id": "",
                    "client_secret": "",
                    "redirect_uri": "",
                    "refresh_token": "",
                    "email": "",
                },
                "auto_ping_url": render_url,
                "break_video_url": "",
                "break_image_url": "",
                "break_mode": False,
                "intro_enabled": False,
                "intro_video_url": "",
                "outro_enabled": False,
                "ending_video_url": "",
            },
            "schedules": [],
            "playlists": [],
            "saved_videos": [],
            "active_stream": self._idle_stream(),
        }

    def _normalize_config(self, data):
        defaults = self._get_template_config()
        if not isinstance(data, dict):
            data = {}
        normalized = copy.deepcopy(defaults)
        normalized.update({key: value for key, value in data.items() if key != "settings"})
        supplied_settings = data.get("settings")
        if isinstance(supplied_settings, dict):
            normalized["settings"].update(supplied_settings)
        for key in ("schedules", "playlists", "saved_videos"):
            if not isinstance(normalized.get(key), list):
                normalized[key] = []
        if not isinstance(normalized.get("active_stream"), dict):
            normalized["active_stream"] = self._idle_stream()
        return normalized

    def _load_local(self):
        if not os.path.exists(self.filepath):
            return self._get_template_config()
        try:
            with open(self.filepath, "r", encoding="utf-8") as config_file:
                return self._normalize_config(json.load(config_file))
        except Exception as exc:
            print(f"Error loading local config.json: {exc}")
            return self._get_template_config()

    def _write_local(self, data):
        directory = os.path.dirname(os.path.abspath(self.filepath))
        os.makedirs(directory, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=directory,
                prefix=".config-",
                suffix=".tmp",
                delete=False,
            ) as config_file:
                temp_path = config_file.name
                json.dump(data, config_file, indent=2)
                config_file.flush()
                os.fsync(config_file.fileno())
            os.replace(temp_path, self.filepath)
            return True
        except Exception as exc:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            print(f"Error writing config.json: {exc}")
            return False

    @staticmethod
    def _secret_hint(value):
        text = (value or "").strip()
        if not text:
            return ""
        if len(text) <= 8:
            return "••••"
        return f"••••{text[-4:]}"

    def get_config(self, include_secrets=False):
        with self.lock:
            snapshot = copy.deepcopy(self.config)
            snapshot["storage_status"] = {
                "supabase_enabled": self.supabase_enabled,
                "supabase_url_set": bool(self.supabase_url),
                "supabase_key_set": bool(self.supabase_key),
                "supabase_last_sync": self.supabase_last_sync,
                "supabase_last_error": self.supabase_last_error,
            }
            gcloud_secret = self._gcloud_row.get("client_secret", "")
            gcloud_refresh = self._gcloud_row.get("refresh_token", "")
        if include_secrets:
            return snapshot
        github = snapshot.get("settings", {}).get("github_backup", {})
        raw_gh_token = github.get("token", "")
        github["token_configured"] = bool(raw_gh_token)
        github["token_hint"] = self._secret_hint(raw_gh_token)
        github["token"] = ""
        oauth = snapshot.get("settings", {}).get("google_oauth", {})
        raw_client_secret = oauth.get("client_secret") or gcloud_secret
        oauth["connected"] = bool(oauth.get("refresh_token") or gcloud_refresh)
        oauth["client_secret_configured"] = bool(raw_client_secret)
        oauth["client_secret_hint"] = self._secret_hint(raw_client_secret)
        oauth["client_secret"] = ""
        oauth["refresh_token"] = ""
        for destination in snapshot.get("settings", {}).get("destinations", []):
            raw_key = destination.get("stream_key", "")
            destination["stream_key_configured"] = bool(raw_key)
            destination["stream_key_hint"] = self._secret_hint(raw_key)
            destination["stream_key"] = ""
        return snapshot

    def save(self):
        with self._supabase_lock:
            with self.lock:
                config_to_save = copy.deepcopy(self.config)
                stream_state = config_to_save.get("active_stream") or self._idle_stream()
                if stream_state.get("status") != "streaming" and self._resume_active_stream.get("status") == "streaming":
                    stream_state = copy.deepcopy(self._resume_active_stream)
                stream_state = dict(stream_state)
                stream_state["pid"] = None
                stream_state["log_file"] = None
                config_to_save["active_stream"] = stream_state
                enabled = self.config.get("settings", {}).get("github_backup", {}).get("enabled")
            if not self._write_local(config_to_save):
                return False
            if self.supabase_enabled and not self.supabase_ready:
                self.supabase_last_error = "Load the Supabase config before saving."
                return False
            if self.supabase_enabled and not self._write_supabase_snapshot(config_to_save):
                return False
        if enabled:
            threading.Thread(target=self._backup_to_github, daemon=True).start()
        return True

    def _supabase_request(self, method, endpoint, body=None, headers=None):
        request_headers = {
            "apikey": self.supabase_key,
            "User-Agent": "Stoud-Config-Sync",
            "Accept": "application/json",
        }
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(
            f"{self.supabase_url}/storage/v1{endpoint}",
            data=body,
            headers=request_headers,
            method=method,
        )
        with urllib.request.urlopen(request, timeout=12) as response:
            return response.read()

    def _write_supabase_snapshot(self, config_snapshot):
        """Persist streaming links/destinations to stoud_live and app config to stoud_config."""
        if not self.supabase_enabled:
            return True
        snapshot = copy.deepcopy(config_snapshot)
        raw_stream = snapshot.get("active_stream") if isinstance(snapshot.get("active_stream"), dict) else self._idle_stream()
        persisted_stream = dict(raw_stream)
        persisted_stream["pid"] = None
        persisted_stream["log_file"] = None
        settings_copy = dict(snapshot.get("settings") or {})
        destinations = settings_copy.pop("destinations", [])
        settings_copy.pop("google_oauth", None)
        saved_videos = snapshot.get("saved_videos") if isinstance(snapshot.get("saved_videos"), list) else []
        schedules = snapshot.get("schedules") if isinstance(snapshot.get("schedules"), list) else []
        playlists = snapshot.get("playlists") if isinstance(snapshot.get("playlists"), list) else []
        queue = snapshot.get("queue") if isinstance(snapshot.get("queue"), list) else []
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        headers = {
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        }
        try:
            self._supabase_rest_request(
                "POST",
                "/stoud_live?on_conflict=id",
                body=json.dumps({
                    "id": "default",
                    "destinations": destinations,
                    "saved_videos": saved_videos,
                    "active_stream": persisted_stream,
                    "updated_at": now_iso,
                }).encode("utf-8"),
                headers=headers,
            )
            self._supabase_rest_request(
                "POST",
                "/stoud_config?on_conflict=id",
                body=json.dumps({
                    "id": "default",
                    "settings": settings_copy,
                    "schedules": schedules,
                    "playlists": playlists,
                    "queue": queue,
                    "active_stream": persisted_stream,
                    "updated_at": now_iso,
                }).encode("utf-8"),
                headers=headers,
            )
            with self.lock:
                self.supabase_last_sync = int(time.time())
                self.supabase_last_error = ""
                self.supabase_ready = True
            return True
        except Exception as exc:
            with self.lock:
                self.supabase_last_error = f"Supabase save failed: {type(exc).__name__}"
            print(f"Supabase config save failed: {type(exc).__name__}")
            return False

    def sync_from_supabase(self, seed_if_missing=False):
        """Load state from stoud_live, stoud_config, and stoud_gcloud tables only."""
        if not self.supabase_enabled:
            return False
        with self._supabase_lock:
            try:
                live_rows = self._supabase_rest_request(
                    "GET",
                    "/stoud_live?id=eq.default&select=id,destinations,saved_videos,active_stream",
                )
                cfg_rows = self._supabase_rest_request(
                    "GET",
                    "/stoud_config?id=eq.default&select=id,settings,schedules,playlists,queue,active_stream",
                )
                live_row = live_rows[0] if isinstance(live_rows, list) and live_rows else None
                cfg_row = cfg_rows[0] if isinstance(cfg_rows, list) and cfg_rows else None

                if not live_row and not cfg_row:
                    if not seed_if_missing:
                        with self.lock:
                            self.supabase_last_error = "Supabase stoud tables have no rows yet."
                        return False
                    with self.lock:
                        initial_config = copy.deepcopy(self.config)
                    return self._write_supabase_snapshot(initial_config)

                merged_settings = dict((cfg_row or {}).get("settings") or {})
                if live_row and isinstance(live_row.get("destinations"), list) and live_row["destinations"]:
                    merged_settings["destinations"] = live_row["destinations"]
                with self.lock:
                    existing_oauth = copy.deepcopy(self.config.get("settings", {}).get("google_oauth", {}))
                if existing_oauth:
                    merged_settings["google_oauth"] = existing_oauth

                live_stream = (live_row or {}).get("active_stream")
                cfg_stream = (cfg_row or {}).get("active_stream")
                chosen_stream = self._idle_stream()
                if isinstance(live_stream, dict) and live_stream.get("status") == "streaming":
                    chosen_stream = copy.deepcopy(live_stream)
                elif isinstance(cfg_stream, dict) and cfg_stream.get("status") == "streaming":
                    chosen_stream = copy.deepcopy(cfg_stream)
                chosen_stream["pid"] = None
                chosen_stream["log_file"] = None
                saved_queue = (cfg_row or {}).get("queue") if isinstance((cfg_row or {}).get("queue"), list) else []

                remote_config = self._normalize_config({
                    "settings": merged_settings,
                    "schedules": (cfg_row or {}).get("schedules") or [],
                    "playlists": (cfg_row or {}).get("playlists") or [],
                    "queue": saved_queue,
                    "saved_videos": (live_row or {}).get("saved_videos") or [],
                    "active_stream": self._idle_stream(),
                })
                with self.lock:
                    self._resume_active_stream = chosen_stream
                    self.config = remote_config
                    if not self._write_local(copy.deepcopy(remote_config)):
                        self.supabase_last_error = "Supabase tables loaded but local cache save failed."
                        return False
                    self.supabase_last_sync = int(time.time())
                    self.supabase_last_error = ""
                    self.supabase_ready = True
                return True
            except Exception as exc:
                with self.lock:
                    self.supabase_last_error = f"Supabase sync failed: {type(exc).__name__}"
                print(f"Supabase config sync failed: {type(exc).__name__}")
                return False

    def sync_from_github(self, force=True):
        """Pull the configured backup once at startup or on an explicit user request."""
        del force
        with self._backup_lock:
            with self.lock:
                github = copy.deepcopy(self.config.get("settings", {}).get("github_backup", {}))
            repo = (github.get("repo") or "").strip()
            token = (github.get("token") or "").strip()
            branch = (github.get("branch") or "main").strip()
            path = (github.get("path") or "stoud-config.json").strip()
            if not repo or not token:
                return False

            encoded_path = urllib.parse.quote(path, safe="/")
            url = f"https://api.github.com/repos/{repo}/contents/{encoded_path}?ref={urllib.parse.quote(branch)}"
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "Stoud-Config-Backup",
            }
            try:
                request = urllib.request.Request(url, headers=headers, method="GET")
                with urllib.request.urlopen(request, timeout=10) as response:
                    remote_data = json.loads(response.read().decode("utf-8"))
                content = remote_data.get("content", "")
                remote_config = json.loads(base64.b64decode(content).decode("utf-8"))
                remote_config = self._normalize_config(remote_config)
                with self.lock:
                    current_settings = self.config.get("settings", {})
                    remote_settings = remote_config.setdefault("settings", {})
                    old_backup = current_settings.get("github_backup", {})
                    new_backup = remote_settings.setdefault("github_backup", {})
                    if not new_backup.get("token"):
                        new_backup["token"] = old_backup.get("token", "")
                    old_destinations = {
                        item.get("id"): item for item in current_settings.get("destinations", [])
                    }
                    for destination in remote_settings.get("destinations", []):
                        previous = old_destinations.get(destination.get("id"), {})
                        if not destination.get("stream_key"):
                            destination["stream_key"] = previous.get("stream_key", "")
                    remote_config["active_stream"] = self._idle_stream()
                    self.config = remote_config
                    return self._write_local(copy.deepcopy(remote_config))
            except Exception as exc:
                print(f"GitHub config sync failed: {exc}")
                return False

    def _backup_to_github(self):
        with self._backup_lock:
            with self.lock:
                config_snapshot = copy.deepcopy(self.config)
            github = config_snapshot.get("settings", {}).get("github_backup", {})
            repo = (github.get("repo") or "").strip()
            token = (github.get("token") or "").strip()
            branch = (github.get("branch") or "main").strip()
            path = (github.get("path") or "stoud-config.json").strip()
            if not repo or not token:
                return False

            config_snapshot["active_stream"] = self._idle_stream()
            backup_settings = config_snapshot.setdefault("settings", {}).setdefault("github_backup", {})
            backup_settings["token"] = ""
            backup_oauth = config_snapshot.setdefault("settings", {}).setdefault("google_oauth", {})
            backup_oauth["client_secret"] = ""
            backup_oauth["refresh_token"] = ""
            for destination in config_snapshot.get("settings", {}).get("destinations", []):
                destination["stream_key"] = ""
            encoded_path = urllib.parse.quote(path, safe="/")
            api_root = f"https://api.github.com/repos/{repo}/contents/{encoded_path}"
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "Stoud-Config-Backup",
            }
            existing_sha = None
            try:
                get_request = urllib.request.Request(
                    f"{api_root}?ref={urllib.parse.quote(branch)}",
                    headers=headers,
                    method="GET",
                )
                with urllib.request.urlopen(get_request, timeout=10) as response:
                    existing_sha = json.loads(response.read().decode("utf-8")).get("sha")
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    print(f"GitHub backup lookup failed: {exc}")
                    return False
            except Exception as exc:
                print(f"GitHub backup lookup failed: {exc}")
                return False

            payload = {
                "message": "Update Stoud configuration backup",
                "content": base64.b64encode(
                    json.dumps(config_snapshot, indent=2).encode("utf-8")
                ).decode("ascii"),
                "branch": branch,
            }
            if existing_sha:
                payload["sha"] = existing_sha
            headers["Content-Type"] = "application/json"
            put_request = urllib.request.Request(
                api_root,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="PUT",
            )
            try:
                with urllib.request.urlopen(put_request, timeout=10):
                    return True
            except Exception as exc:
                print(f"GitHub config backup failed: {exc}")
                return False

    def update_settings(self, settings_dict):
        if not isinstance(settings_dict, dict):
            return False
        with self.lock:
            current_settings = self.config.setdefault("settings", {})
            incoming = copy.deepcopy(settings_dict)
            incoming_backup = incoming.get("github_backup")
            current_backup = current_settings.get("github_backup", {})
            if isinstance(incoming_backup, dict) and not incoming_backup.get("token"):
                incoming_backup["token"] = current_backup.get("token", "")
            incoming_oauth = incoming.get("google_oauth")
            current_oauth = current_settings.get("google_oauth", {})
            if isinstance(incoming_oauth, dict):
                incoming_oauth.pop("connected", None)
                incoming_oauth.pop("client_secret_configured", None)
                if not incoming_oauth.get("refresh_token"):
                    incoming_oauth["refresh_token"] = current_oauth.get("refresh_token", "")
                if not incoming_oauth.get("client_secret"):
                    incoming_oauth["client_secret"] = current_oauth.get("client_secret", "")
                incoming_oauth["email"] = incoming_oauth.get("email") or current_oauth.get("email", "")
            incoming_destinations = incoming.get("destinations")
            if isinstance(incoming_destinations, list):
                previous_destinations = {
                    item.get("id"): item for item in current_settings.get("destinations", [])
                }
                for destination in incoming_destinations:
                    destination.pop("stream_key_configured", None)
                    if not (destination.get("rtmp_url") or "").strip() and "twitch" in (destination.get("name") or "").lower():
                        destination["rtmp_url"] = "rtmp://live.twitch.tv/app"
                    previous = previous_destinations.get(destination.get("id"), {})
                    if not destination.get("stream_key"):
                        destination["stream_key"] = previous.get("stream_key", "")
            current_settings.update(incoming)
        return self.save()

    def _supabase_rest_request(self, method, path, body=None, headers=None):
        request_headers = {
            "apikey": self.supabase_key,
            "User-Agent": "Stoud-Config-Sync",
            "Accept": "application/json",
        }
        if self.supabase_key.startswith("eyJ"):
            request_headers["Authorization"] = f"Bearer {self.supabase_key}"
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(
            f"{self.supabase_url}/rest/v1{path}",
            data=body,
            headers=request_headers,
            method=method,
        )
        with urllib.request.urlopen(request, timeout=12) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else None

    def load_gcloud_from_supabase(self):
        """Load Google OAuth credentials from public.stoud_gcloud if enabled and available."""
        if not self.supabase_enabled:
            return False
        try:
            rows = self._supabase_rest_request(
                "GET",
                "/stoud_gcloud?id=eq.default&select=id,client_id,client_secret,redirect_uri,refresh_token,email",
            )
            with self.lock:
                self.gcloud_table_error = ""
                if isinstance(rows, list) and rows:
                    row = rows[0]
                    self._gcloud_row = {
                        "client_id": (row.get("client_id") or "").strip(),
                        "client_secret": (row.get("client_secret") or "").strip(),
                        "redirect_uri": (row.get("redirect_uri") or "").strip(),
                        "refresh_token": (row.get("refresh_token") or "").strip(),
                        "email": (row.get("email") or "").strip(),
                    }
                    oauth = self.config.setdefault("settings", {}).setdefault("google_oauth", {})
                    for k in ("client_id", "client_secret", "redirect_uri", "refresh_token", "email"):
                        if self._gcloud_row[k]:
                            oauth[k] = self._gcloud_row[k]
            return True
        except urllib.error.HTTPError as exc:
            err_text = exc.read().decode("utf-8", errors="replace")
            with self.lock:
                self.gcloud_table_error = f"stoud_gcloud unavailable (HTTP {exc.code}). Run supabase_gcloud_schema.sql in Supabase SQL Editor."
            print(f"stoud_gcloud load error ({exc.code}): {err_text[:200]}")
            return False
        except Exception as exc:
            with self.lock:
                self.gcloud_table_error = f"stoud_gcloud load failed: {type(exc).__name__}"
            return False

    def _upsert_gcloud_to_supabase(self, payload):
        if not self.supabase_enabled:
            return False
        body = json.dumps({
            "id": "default",
            "client_id": payload.get("client_id", ""),
            "client_secret": payload.get("client_secret", ""),
            "redirect_uri": payload.get("redirect_uri", ""),
            "refresh_token": payload.get("refresh_token", ""),
            "email": payload.get("email", ""),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }).encode("utf-8")
        try:
            self._supabase_rest_request(
                "POST",
                "/stoud_gcloud?on_conflict=id",
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Prefer": "resolution=merge-duplicates,return=minimal",
                },
            )
            with self.lock:
                self.gcloud_table_error = ""
            return True
        except urllib.error.HTTPError as exc:
            with self.lock:
                self.gcloud_table_error = f"stoud_gcloud save failed (HTTP {exc.code}). Run supabase_gcloud_schema.sql in Supabase SQL Editor."
            return False
        except Exception as exc:
            with self.lock:
                self.gcloud_table_error = f"stoud_gcloud save failed: {type(exc).__name__}"
            return False

    def get_google_gcloud_credentials(self):
        with self.lock:
            oauth = self.config.get("settings", {}).get("google_oauth", {})
            g = self._gcloud_row
            from_table = bool(self.supabase_enabled and (g.get("client_id") or "").strip() and (g.get("client_secret") or "").strip())
            return {
                "client_id": (g.get("client_id") or oauth.get("client_id") or "").strip(),
                "client_secret": (g.get("client_secret") or oauth.get("client_secret") or "").strip(),
                "redirect_uri": (g.get("redirect_uri") or oauth.get("redirect_uri") or "").strip(),
                "source": "stoud_gcloud" if from_table else "local",
            }

    def save_google_oauth_credentials(self, client_id, client_secret="", redirect_uri=""):
        with self.lock:
            oauth = self.config.setdefault("settings", {}).setdefault("google_oauth", {})
            g = self._gcloud_row
            oauth["client_id"] = (client_id or "").strip()
            if (client_secret or "").strip():
                oauth["client_secret"] = client_secret.strip()
            elif not oauth.get("client_secret") and g.get("client_secret"):
                oauth["client_secret"] = g["client_secret"]
            if (redirect_uri or "").strip():
                oauth["redirect_uri"] = redirect_uri.strip()
            elif not oauth.get("redirect_uri") and g.get("redirect_uri"):
                oauth["redirect_uri"] = g["redirect_uri"]
            if not oauth.get("refresh_token") and g.get("refresh_token"):
                oauth["refresh_token"] = g["refresh_token"]
            if not oauth.get("email") and g.get("email"):
                oauth["email"] = g["email"]
            self._gcloud_row.update({
                "client_id": oauth["client_id"],
                "client_secret": oauth.get("client_secret", ""),
                "redirect_uri": oauth.get("redirect_uri", ""),
                "refresh_token": oauth.get("refresh_token", ""),
                "email": oauth.get("email", ""),
            })
            snapshot = copy.deepcopy(self._gcloud_row)
        table_ok = self._upsert_gcloud_to_supabase(snapshot) if self.supabase_enabled else False
        local_ok = self.save()
        return table_ok or local_ok

    def get_google_oauth_refresh_token(self):
        with self.lock:
            return (
                self._gcloud_row.get("refresh_token")
                or self.config.get("settings", {}).get("google_oauth", {}).get("refresh_token")
                or ""
            ).strip()

    def set_google_oauth(self, refresh_token, email=""):
        with self.lock:
            oauth = self.config.setdefault("settings", {}).setdefault("google_oauth", {})
            if refresh_token:
                oauth["refresh_token"] = refresh_token.strip()
            if email is not None:
                oauth["email"] = email.strip()
            self._gcloud_row.update({
                "client_id": self._gcloud_row.get("client_id") or oauth.get("client_id", ""),
                "client_secret": self._gcloud_row.get("client_secret") or oauth.get("client_secret", ""),
                "redirect_uri": self._gcloud_row.get("redirect_uri") or oauth.get("redirect_uri", ""),
                "refresh_token": oauth.get("refresh_token", ""),
                "email": oauth.get("email", ""),
            })
            snapshot = copy.deepcopy(self._gcloud_row)
        table_ok = self._upsert_gcloud_to_supabase(snapshot) if self.supabase_enabled else False
        local_ok = self.save()
        return table_ok or local_ok

    def clear_google_oauth(self):
        with self.lock:
            oauth = self.config.setdefault("settings", {}).setdefault("google_oauth", {})
            oauth["refresh_token"] = ""
            oauth["email"] = ""
            self._gcloud_row["refresh_token"] = ""
            self._gcloud_row["email"] = ""
            snapshot = copy.deepcopy(self._gcloud_row)
        if self.supabase_enabled:
            self._upsert_gcloud_to_supabase(snapshot)
        return self.save()

    def get_settings(self):
        with self.lock:
            return copy.deepcopy(self.config.get("settings", {}))

    def get_schedules(self):
        with self.lock:
            return copy.deepcopy(self.config.get("schedules", []))

    def add_schedule(self, schedule_dict):
        with self.lock:
            self.config.setdefault("schedules", []).append(copy.deepcopy(schedule_dict))
        return self.save()

    def delete_schedule(self, schedule_id):
        with self.lock:
            schedules = self.config.setdefault("schedules", [])
            original_count = len(schedules)
            self.config["schedules"] = [item for item in schedules if item.get("id") != schedule_id]
            changed = len(self.config["schedules"]) != original_count
        return self.save() if changed else False

    def update_schedule_status(self, schedule_id, status):
        with self.lock:
            schedule = next(
                (item for item in self.config.setdefault("schedules", []) if item.get("id") == schedule_id),
                None,
            )
            if schedule is None:
                return False
            schedule["status"] = status
        return self.save()

    def update_schedule(self, schedule_id, updates):
        if not isinstance(updates, dict):
            return None
        with self.lock:
            schedule = next(
                (item for item in self.config.setdefault("schedules", []) if item.get("id") == schedule_id),
                None,
            )
            if schedule is None:
                return None
            for field in ("name", "url", "time", "repeat", "status"):
                if field in updates and updates[field] is not None:
                    schedule[field] = updates[field]
            saved_copy = copy.deepcopy(schedule)
        return saved_copy if self.save() else False

    def get_playlists(self):
        with self.lock:
            return copy.deepcopy(self.config.get("playlists", []))

    def add_playlist(self, playlist_dict):
        with self.lock:
            self.config.setdefault("playlists", []).append(copy.deepcopy(playlist_dict))
        return self.save()

    def delete_playlist(self, playlist_id):
        with self.lock:
            playlists = self.config.setdefault("playlists", [])
            original_count = len(playlists)
            self.config["playlists"] = [item for item in playlists if item.get("id") != playlist_id]
            changed = len(self.config["playlists"]) != original_count
        return self.save() if changed else False

    def update_playlist(self, playlist_id, playlist_dict):
        with self.lock:
            playlists = self.config.setdefault("playlists", [])
            index = next(
                (idx for idx, item in enumerate(playlists) if item.get("id") == playlist_id),
                None,
            )
            if index is None:
                return False
            playlists[index] = copy.deepcopy(playlist_dict)
        return self.save()

    def get_saved_videos(self):
        with self.lock:
            return copy.deepcopy(self.config.get("saved_videos", []))

    def add_saved_video(self, video_dict):
        with self.lock:
            self.config.setdefault("saved_videos", []).append(copy.deepcopy(video_dict))
        return self.save()

    def delete_saved_video(self, video_id):
        with self.lock:
            videos = self.config.setdefault("saved_videos", [])
            original_count = len(videos)
            self.config["saved_videos"] = [item for item in videos if item.get("id") != video_id]
            changed = len(self.config["saved_videos"]) != original_count
        return self.save() if changed else False

    def get_active_stream(self):
        with self.lock:
            return copy.deepcopy(self.config.get("active_stream", {}))

    def get_resume_snapshot(self):
        with self.lock:
            stream = copy.deepcopy(self._resume_active_stream)
            queue = copy.deepcopy(self.config.get("queue", []))
            if not isinstance(queue, list):
                queue = []
            return stream, queue

    def persist_runtime_state(self, active_stream=None, queue=None):
        with self.lock:
            if isinstance(active_stream, dict):
                cleaned = copy.deepcopy(active_stream)
                cleaned["pid"] = None
                cleaned["log_file"] = None
                self.config["active_stream"] = copy.deepcopy(cleaned)
                self._resume_active_stream = copy.deepcopy(cleaned)
            if isinstance(queue, list):
                self.config["queue"] = copy.deepcopy(queue)
        return self.save()

    def update_active_stream(self, active_dict, persist=False):
        """Runtime stream state stays in memory by default; persist=True syncs state transitions to Supabase."""
        if not isinstance(active_dict, dict):
            return False
        with self.lock:
            current = self.config.setdefault("active_stream", self._idle_stream())
            current.update(copy.deepcopy(active_dict))
            snapshot = copy.deepcopy(current)
        if persist:
            return self.persist_runtime_state(active_stream=snapshot)
        return True
