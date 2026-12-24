import os
import re
import uuid
import time
import gc
import urllib.error
from flask import Flask, Response, jsonify, redirect, request, render_template, send_from_directory, stream_with_context
from werkzeug.utils import secure_filename
import drive_source
import google_oauth
import player
import runner

app = Flask(__name__, template_folder='pages')
settings_mgr = runner.settings_mgr
google_oauth.set_credentials_provider(settings_mgr.get_google_gcloud_credentials)
drive_source.set_auth_provider(
    lambda: google_oauth.get_valid_access_token(settings_mgr.get_google_oauth_refresh_token)
)
drive_source.set_auth_refresh_provider(google_oauth.clear_cache)
APP_VERSION = "3.9.1"

UPLOAD_FOLDER = os.path.join(os.getcwd(), 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
# Limit max content length to 60MB to protect Render ephemeral disk
app.config['MAX_CONTENT_LENGTH'] = 60 * 1024 * 1024

# ============================================================
# STATIC ASSET & HTML PAGE ROUTES
# ============================================================
@app.route('/css/<path:filename>')
def serve_css(filename):
    return send_from_directory('css', filename)

@app.route('/js/<path:filename>')
def serve_js(filename):
    return send_from_directory('js', filename)

@app.route('/uploads/<path:filename>')
def serve_uploads(filename):
    return send_from_directory('uploads', filename)

@app.route('/')
def index_route():
    return render_template('index.html')

@app.route('/scheduled')
def scheduled_route():
    return render_template('scheduled.html')

@app.route('/playlists')
def playlists_route():
    return render_template('playlists.html')

@app.route('/saved')
def saved_route():
    return render_template('saved.html')

@app.route('/settings')
def settings_route():
    return render_template('settings.html')


# ============================================================
# REST API ENDPOINTS
# ============================================================

# 1. Player Status & Health
@app.route('/api/status', methods=['GET'])
def get_status():
    status = player.get_live_status(request.args.get("after_log_id", type=int))
    status["queue"] = [item for item in runner.current_queue]
    status["active_schedule_id"] = runner.active_schedule_id
    config = settings_mgr.get_config()
    settings = config.get("settings", {})
    status["loop_current_video"] = settings.get("loop_current_video", False)
    status["break_mode"] = settings.get("break_mode", False)
    status["budget_mode"] = settings.get("budget_mode", True)
    status["auto_shard_drive"] = settings.get("auto_shard_drive", True)
    status["shard_duration_minutes"] = settings.get("shard_duration_minutes", 30)
    return jsonify(status)

# 2. Media Inspection (for 50GB file detection & auto-shard suggestions)
@app.route('/api/media/inspect', methods=['POST'])
def api_inspect_media():
    data = request.json or {}
    url = data.get("url")
    if not url:
        return jsonify({"success": False, "error": "URL parameter is required"}), 400
    try:
        info = player.inspect_media(url)
        return jsonify({"success": True, "info": info})
    except player.drive_source.DriveUnavailable as e:
        response = jsonify({"success": False, "error": str(e), "retry_after": e.retry_after})
        if e.retry_after:
            response.headers["Retry-After"] = str(e.retry_after)
        return response, 503 if e.retry_after else 502
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# 2b. Authenticated Google Drive Preview Proxy (uses backend OAuth, 0MB disk)
@app.route('/api/media/drive-preview/<file_id>', methods=['GET'])
def api_drive_preview(file_id):
    if not file_id or not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        return jsonify({"success": False, "error": "Invalid Google Drive file ID."}), 400
    drive_url = f"https://drive.google.com/file/d/{file_id}/view"
    if drive_source.file_id(drive_url) != file_id:
        return jsonify({"success": False, "error": "Invalid Google Drive file ID."}), 400

    byte_range = request.headers.get("Range")
    if byte_range and not re.fullmatch(r"bytes=\d*-\d*", byte_range.strip()):
        return jsonify({"success": False, "error": "Invalid Range header."}), 416
    byte_range = byte_range.strip() if byte_range else None

    try:
        upstream = drive_source.open_file(drive_url, byte_range)
    except drive_source.DriveUnavailable as exc:
        resp = jsonify({"success": False, "error": str(exc), "retry_after": exc.retry_after})
        if exc.retry_after:
            resp.headers["Retry-After"] = str(exc.retry_after)
        return resp, 503 if exc.retry_after else 502
    except urllib.error.HTTPError as exc:
        exc.close()
        return jsonify({"success": False, "error": "Drive preview request failed."}), 416 if exc.code == 416 else 502
    except OSError:
        return jsonify({"success": False, "error": "Google Drive preview unavailable."}), 502

    headers = {"X-Content-Type-Options": "nosniff", "Accept-Ranges": "bytes"}
    for name in ("Content-Type", "Content-Length", "Content-Range"):
        val = upstream.headers.get(name)
        if val:
            headers[name] = val

    def generate():
        try:
            while True:
                chunk = upstream.read(256 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            upstream.close()

    return Response(stream_with_context(generate()), status=upstream.status, headers=headers, direct_passthrough=True)


# 3. File Uploads (Protected for Render free disk)
@app.route('/api/upload', methods=['POST'])
def upload_file():
    if 'file' not in request.files:
        return jsonify({"success": False, "error": "No file part in the request"}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({"success": False, "error": "No selected file"}), 400
        
    if file:
        filename = secure_filename(file.filename)
        file.seek(0, os.SEEK_END)
        size = file.tell()
        file.seek(0)
        
        if size > 60 * 1024 * 1024:
            return jsonify({"success": False, "error": "File exceeds 60MB limit. For large or 50GB files, paste a Google Drive link!"}), 400
            
        disk_mb = player.get_available_disk_mb()
        file_mb = size // (1024 * 1024)
        if file_mb > disk_mb - 50:
            return jsonify({"success": False, "error": f"Insufficient disk space ({disk_mb}MB free)."}), 400
            
        file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(file_path)
        return jsonify({"success": True, "url": f"/uploads/{filename}", "filename": filename})

# 4. Stream Controls (With 50GB Google Drive Sharding Support)
@app.route('/api/stream/start', methods=['POST'])
def api_start_stream():
    data = request.json or {}
    url = data.get("url")
    quality = data.get("quality", "copy")
    custom_rtmp = data.get("rtmp_url")
    destination_id = data.get("destination_id")
    force_shard = data.get("shard", None)
    shard_mins = data.get("shard_minutes", None)
    
    if not url:
        return jsonify({"success": False, "error": "URL parameter is required"}), 400
        
    config = settings_mgr.get_config(include_secrets=True)
    settings = config.get("settings", {})
    budget_mode = settings.get("budget_mode", True)
    portrait_mode = bool(data.get("portrait_mode", settings.get("portrait_mode", False)))
    download_first = bool(data.get("download_first", False))
    
    if shard_mins is None:
        shard_mins = settings.get("shard_duration_minutes", 30)
    else:
        try:
            shard_mins = int(shard_mins)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Shard length must be a whole number of minutes."}), 400
    if not 1 <= shard_mins <= 180:
        return jsonify({"success": False, "error": "Shard length must be between 1 and 180 minutes."}), 400
        
    if custom_rtmp:
        destinations = [{
            "id": "custom",
            "name": "Custom Platform",
            "rtmp_url": custom_rtmp,
            "stream_key": "",
            "enabled": True
        }]
    elif destination_id and destination_id not in ("custom", "all"):
        destinations = [
            destination for destination in settings.get("destinations", [])
            if destination.get("id") == destination_id and destination.get("enabled")
        ]
        if not destinations:
            return jsonify({"success": False, "error": "Selected destination is missing or disabled."}), 400
    else:
        destinations = settings.get("destinations", [])
        
    enabled_dests = [d for d in destinations if d.get("enabled")]
    if not enabled_dests:
        return jsonify({"success": False, "error": "No stream destinations enabled. Configure in Settings or enter direct RTMP link."}), 400
        
    for d in enabled_dests:
        if d.get("rtmp_url") == "rtmp://a.rtmp.youtube.com/live2" and not d.get("stream_key"):
            return jsonify({"success": False, "error": f"Stream key missing for '{d.get('name')}'. Configure it in Settings."}), 400
            
    gc.collect()
    
    try:
        # A: YouTube Playlist
        if "list=" in url or "playlist" in url:
            items = player.extract_playlist_items(url)
            if not items:
                return jsonify({"success": False, "error": "Playlist is empty or invalid."}), 400
            first_item = items.pop(0)
            runner.current_queue = items
            runner.active_schedule_id = None
            info = player.start_stream(
                first_item["url"], enabled_dests, quality,
                budget_mode=budget_mode, portrait_mode=portrait_mode,
                keep_rtmp_alive=bool(items), download_first=download_first
            )
            runner.persist_runtime_state(active_stream={
                "status": "streaming",
                "current_video": {"title": first_item.get("title", info.get("title")), "url": first_item["url"]},
                "start_time": info.get("start_time")
            })
            return jsonify({"success": True, "stream": info, "sharded": False})
            
        # C: Standard Single Stream
        intro_enabled = settings.get("intro_enabled", False)
        outro_enabled = settings.get("outro_enabled", False)
        intro_url = settings.get("intro_video_url", "")
        ending_url = settings.get("ending_video_url", "")
        
        final_queue = []
        if intro_enabled and intro_url:
            intro_media = player.get_media_from_path(intro_url)
            if intro_media:
                final_queue.append({"url": intro_media, "title": "Intro Presentation"})
                
        final_queue.append({"url": url, "title": data.get("title", "Main Stream Video")})
        
        if outro_enabled and ending_url:
            outro_media = player.get_media_from_path(ending_url)
            if outro_media:
                final_queue.append({"url": outro_media, "title": "Ending Credits"})
                
        first_item = final_queue.pop(0)
        runner.current_queue = final_queue
        runner.active_schedule_id = None
        
        info = player.start_stream(
            first_item["url"], enabled_dests, quality,
            budget_mode=budget_mode, portrait_mode=portrait_mode,
            keep_rtmp_alive=bool(final_queue), download_first=download_first
        )
        runner.persist_runtime_state(active_stream={
            "status": "streaming",
            "current_video": {"title": first_item.get("title", info.get("title")), "url": first_item["url"]},
            "start_time": info.get("start_time")
        })
        return jsonify({"success": True, "stream": info, "sharded": False})
        
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route('/api/stream/stop', methods=['POST'])
def api_stop_stream():
    runner.current_queue = []
    runner.active_schedule_id = None
    success = player.stop_stream()
    gc.collect()
    runner.persist_runtime_state(active_stream={
        "status": "idle",
        "current_video": None,
        "start_time": None
    })
    return jsonify({"success": success})

# 5. Live Queue Management
@app.route('/api/queue/add', methods=['POST'])
def api_add_queue():
    data = request.json or {}
    url = data.get("url")
    title = data.get("title", "Dynamic Queue Item")
    auto_shard = data.get("auto_shard", None)
    
    if not url:
        return jsonify({"success": False, "error": "URL is required"}), 400
        
    success = runner.add_to_queue(url, title, auto_shard=auto_shard)
    return jsonify({"success": success})

@app.route('/api/queue/shard_video', methods=['POST'])
def api_shard_video_queue():
    return jsonify({"success": False, "error": "Video splitting is disabled. Add the full video to the queue."}), 400

@app.route('/api/queue/<int:idx>', methods=['DELETE'])
def api_remove_queue(idx):
    success = runner.remove_from_queue(idx)
    return jsonify({"success": success})

@app.route('/api/queue/clear', methods=['POST'])
def api_clear_queue():
    runner.current_queue = []
    runner.persist_runtime_state()
    player.add_log("Active playback queue cleared.")
    return jsonify({"success": True})

# 6. Config & Settings
@app.route('/api/config', methods=['GET'])
def get_config():
    return jsonify(settings_mgr.get_config())

@app.route('/api/config/sync', methods=['POST'])
def sync_config():
    if settings_mgr.supabase_enabled:
        success = settings_mgr.sync_from_supabase(seed_if_missing=True)
        if not success:
            return jsonify({"success": False, "error": "Supabase config sync failed."}), 503
        return jsonify({"success": True})
    success = settings_mgr.sync_from_github()
    if not success:
        return jsonify({"success": False, "error": "GitHub sync failed. Check the repository, branch, file path, and token."}), 400
    return jsonify({"success": True})

@app.route('/api/settings', methods=['POST'])
def api_update_settings():
    data = request.json or {}
    success = settings_mgr.update_settings(data)
    if not success:
        err = settings_mgr.supabase_last_error or "Failed to save settings."
        return jsonify({"success": False, "error": err}), 500
    return jsonify({"success": True})

# 7. Schedule Endpoints
_VALID_REPEATS = {"once", "daily", "weekly"}
_VALID_SCHED_STATUSES = {"scheduled", "running", "completed", "failed"}


@app.route('/api/schedules', methods=['GET'])
def get_schedules():
    return jsonify(settings_mgr.get_schedules())


@app.route('/api/schedules', methods=['POST'])
def add_schedule():
    data = request.json or {}
    name = (data.get("name") or "").strip()
    url = (data.get("url") or "").strip()
    time_str = (data.get("time") or "").strip()
    repeat = (data.get("repeat") or "once").strip().lower()

    if not name or not url or not time_str:
        return jsonify({"success": False, "error": "Name, URL, and Time are required"}), 400
    if repeat not in _VALID_REPEATS:
        return jsonify({"success": False, "error": "Repeat must be once, daily, or weekly."}), 400

    new_schedule = {
        "id": str(uuid.uuid4()),
        "name": name,
        "url": url,
        "time": time_str,
        "repeat": repeat,
        "status": "scheduled",
    }
    success = settings_mgr.add_schedule(new_schedule)
    if not success:
        err = settings_mgr.supabase_last_error or "Failed to save schedule."
        return jsonify({"success": False, "error": err}), 500
    return jsonify({"success": True, "schedule": new_schedule})


@app.route('/api/schedules/<schedule_id>', methods=['PUT'])
def update_schedule(schedule_id):
    data = request.json or {}
    updates = {}
    for field in ("name", "url", "time"):
        if field in data:
            val = (data.get(field) or "").strip()
            if not val:
                return jsonify({"success": False, "error": f"{field.title()} cannot be empty."}), 400
            updates[field] = val
    if "repeat" in data:
        repeat = (data.get("repeat") or "").strip().lower()
        if repeat not in _VALID_REPEATS:
            return jsonify({"success": False, "error": "Repeat must be once, daily, or weekly."}), 400
        updates["repeat"] = repeat
    if "status" in data:
        status = (data.get("status") or "").strip().lower()
        if status not in _VALID_SCHED_STATUSES:
            return jsonify({"success": False, "error": "Invalid schedule status."}), 400
        updates["status"] = status
    result = settings_mgr.update_schedule(schedule_id, updates)
    if result is None:
        return jsonify({"success": False, "error": "Schedule not found."}), 404
    if result is False:
        err = settings_mgr.supabase_last_error or "Failed to update schedule."
        return jsonify({"success": False, "error": err}), 500
    return jsonify({"success": True, "schedule": result})


@app.route('/api/schedules/<schedule_id>', methods=['DELETE'])
def delete_schedule(schedule_id):
    success = settings_mgr.delete_schedule(schedule_id)
    if not success:
        err = settings_mgr.supabase_last_error or "Schedule not found or failed to delete."
        return jsonify({"success": False, "error": err}), 404 if not settings_mgr.supabase_last_error else 500
    return jsonify({"success": True})


@app.route('/api/schedules/<schedule_id>/run', methods=['POST'])
def run_schedule_now(schedule_id):
    config = settings_mgr.get_config(include_secrets=True)
    schedules = config.get("schedules", [])
    schedule = next((s for s in schedules if s.get("id") == schedule_id), None)

    if not schedule:
        return jsonify({"success": False, "error": "Schedule not found."}), 404

    if player.active_process is not None:
        return jsonify({"success": False, "error": "Cannot stream now: another stream is active."}), 400

    target_url = schedule.get("url") or ""
    items_to_queue = []
    if target_url.startswith("playlist:"):
        playlist_id = target_url.split(":", 1)[1]
        playlist = next((p for p in config.get("playlists", []) if p.get("id") == playlist_id), None)
        if not playlist or not playlist.get("items"):
            return jsonify({"success": False, "error": "Scheduled playlist is missing or empty."}), 400
        items_to_queue.extend(dict(item) for item in playlist.get("items", []))
    else:
        items_to_queue.append({
            "url": target_url,
            "title": schedule.get("name"),
            "type": "gdrive" if "drive.google.com" in target_url else "direct",
            "is_shard": False,
        })

    runner.active_schedule_id = schedule_id
    settings_mgr.update_schedule_status(schedule_id, "running")
    runner.current_queue = items_to_queue
    runner.persist_runtime_state()

    player.add_log(f"Manual override: Initiated schedule '{schedule.get('name')}' immediately.")
    return jsonify({"success": True})

# 8. Playlists & Saved
@app.route('/api/playlists', methods=['GET'])
def get_playlists():
    return jsonify(settings_mgr.get_playlists())

@app.route('/api/playlists', methods=['POST'])
def add_playlist():
    data = request.json or {}
    playlist_id = data.get("id")
    name = data.get("name")
    items = data.get("items", [])
    
    if not name:
        return jsonify({"success": False, "error": "Playlist name is required"}), 400
        
    if playlist_id:
        playlist = {"id": playlist_id, "name": name, "items": items}
        success = settings_mgr.update_playlist(playlist_id, playlist)
    else:
        playlist = {"id": str(uuid.uuid4()), "name": name, "items": items}
        success = settings_mgr.add_playlist(playlist)
    return jsonify({"success": success, "playlist": playlist})

@app.route('/api/playlists/<playlist_id>', methods=['DELETE'])
def delete_playlist(playlist_id):
    success = settings_mgr.delete_playlist(playlist_id)
    return jsonify({"success": success})

@app.route('/api/saved', methods=['GET'])
def get_saved():
    return jsonify(settings_mgr.get_saved_videos())

@app.route('/api/saved', methods=['POST'])
def add_saved():
    data = request.json or {}
    title = data.get("title")
    url = data.get("url")
    
    if not title or not url:
        return jsonify({"success": False, "error": "Title and URL are required"}), 400
        
    video_type = "youtube" if ("youtube.com" in url or "youtu.be" in url) else ("gdrive" if "drive.google.com" in url else "direct")
    new_video = {
        "id": str(uuid.uuid4()),
        "title": title,
        "url": url,
        "type": video_type
    }
    success = settings_mgr.add_saved_video(new_video)
    return jsonify({"success": success, "video": new_video})

@app.route('/api/saved/<video_id>', methods=['DELETE'])
def delete_saved(video_id):
    success = settings_mgr.delete_saved_video(video_id)
    return jsonify({"success": success})

# 9. FFmpeg Setup
@app.route('/api/ffmpeg/download', methods=['POST'])
def api_download_ffmpeg():
    status = player.get_ffmpeg_status()
    if "Installed" in status:
        return jsonify({"success": True, "message": "FFmpeg is already installed."})
    player.download_ffmpeg_background()
    return jsonify({"success": True, "message": "Download started in background."})

# 9b. Optional Google OAuth 2.0 (Google Drive read-only access, stored in stoud_gcloud)
@app.route('/api/auth/google/status', methods=['GET'])
def api_google_oauth_status():
    cfg = settings_mgr.get_config(include_secrets=False)
    oauth = cfg.get("settings", {}).get("google_oauth", {})
    creds = settings_mgr.get_google_gcloud_credentials()
    return jsonify({
        "configured": google_oauth.is_configured(),
        "source": google_oauth.get_credentials_source(),
        "supabase_enabled": settings_mgr.supabase_enabled,
        "client_id": creds.get("client_id", ""),
        "client_secret_configured": bool(creds.get("client_secret")),
        "client_secret_hint": oauth.get("client_secret_hint", ""),
        "connected": bool(oauth.get("connected")),
        "email": oauth.get("email", ""),
        "redirect_uri": google_oauth.resolve_redirect_uri(request.url_root),
        "gcloud_table_error": settings_mgr.gcloud_table_error,
    })

@app.route('/api/auth/google/credentials', methods=['POST'])
def api_google_oauth_save_credentials():
    data = request.json or {}
    client_id = (data.get("client_id") or "").strip()
    client_secret = (data.get("client_secret") or "").strip()
    redirect_uri = (data.get("redirect_uri") or "").strip()
    if not client_id:
        return jsonify({"success": False, "error": "Google Client ID is required."}), 400
    google_oauth.clear_cache()
    ok = settings_mgr.save_google_oauth_credentials(client_id, client_secret, redirect_uri)
    return jsonify({
        "success": ok,
        "configured": google_oauth.is_configured(),
        "supabase_enabled": settings_mgr.supabase_enabled,
        "gcloud_table_error": settings_mgr.gcloud_table_error,
    })

@app.route('/api/auth/google/start', methods=['GET'])
def api_google_oauth_start():
    if not google_oauth.is_configured():
        return jsonify({
            "success": False,
            "error": "Google OAuth is not configured. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in Render environment variables."
        }), 400
    redirect_uri = google_oauth.resolve_redirect_uri(request.url_root)
    state = google_oauth.create_state()
    return redirect(google_oauth.build_auth_url(redirect_uri, state))

@app.route('/api/auth/google/callback', methods=['GET'])
def api_google_oauth_callback():
    error = request.args.get("error")
    if error:
        import urllib.parse
        return redirect(f"/settings?google_oauth=error&reason={urllib.parse.quote(error, safe='')}")
    state = request.args.get("state", "")
    code = request.args.get("code", "")
    if not code or not google_oauth.consume_state(state):
        return redirect("/settings?google_oauth=error&reason=invalid_state")
    redirect_uri = google_oauth.resolve_redirect_uri(request.url_root)
    try:
        tokens = google_oauth.exchange_code_for_tokens(code, redirect_uri)
        refresh_token = (tokens.get("refresh_token") or "").strip()
        access_token = (tokens.get("access_token") or "").strip()
        if not refresh_token and not settings_mgr.get_google_oauth_refresh_token():
            return redirect("/settings?google_oauth=error&reason=no_refresh_token")
        email = google_oauth.fetch_user_email(access_token)
        google_oauth.clear_cache()
        if not settings_mgr.set_google_oauth(refresh_token, email):
            return redirect("/settings?google_oauth=error&reason=save_failed")
        return redirect("/settings?google_oauth=connected")
    except Exception:
        return redirect("/settings?google_oauth=error&reason=exchange_failed")

@app.route('/api/auth/google/disconnect', methods=['POST'])
def api_google_oauth_disconnect():
    google_oauth.clear_cache()
    success = settings_mgr.clear_google_oauth()
    return jsonify({"success": success})

# 10. Render Free-Tier Health & Diagnostic Check
@app.route('/api/health', methods=['GET'])
def api_health():
    """Endpoint for Render health checks and uptime pingers."""
    return jsonify({
        "status": "healthy",
        "app": f"Stoud v{APP_VERSION}",
        "ram_available_mb": player.get_available_memory_mb(),
        "disk_available_mb": player.get_available_disk_mb(),
        "is_streaming": player.active_process is not None,
        "queue_length": len(runner.current_queue),
        "is_sharded": player.active_stream_info.get("is_sharded", False),
        "shard_info": player.active_stream_info.get("shard_info"),
        "render_url": os.environ.get("RENDER_EXTERNAL_URL", "local"),
        "keep_alive": dict(runner.keep_alive_status),
        "config_sync": {
            "enabled": settings_mgr.supabase_enabled,
            "ready": settings_mgr.supabase_ready,
            "last_sync": settings_mgr.supabase_last_sync
        }
    })

# ============================================================
# APP INITIALIZATION
# ============================================================
def init_app():
    os.makedirs(os.path.join(os.getcwd(), "logs"), exist_ok=True)
    status = player.get_ffmpeg_status()
    if status == "Not Installed":
        player.download_ffmpeg_background()

# Initialize immediately so Gunicorn starts runner automatically
init_app()
runner.start_runner()

def run_dev_server():
    """Start the built-in Flask server safely even if WERKZEUG_RUN_MAIN leaked into env."""
    # Werkzeug treats WERKZEUG_RUN_MAIN=true without WERKZEUG_SERVER_FD as a reloader child and crashes.
    if os.environ.get("WERKZEUG_RUN_MAIN") and "WERKZEUG_SERVER_FD" not in os.environ:
        os.environ.pop("WERKZEUG_RUN_MAIN", None)
    port = int(os.environ.get("PORT", 5000))
    print(f"Stoud {APP_VERSION} running at http://0.0.0.0:{port}")
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)


if __name__ == '__main__':
    run_dev_server()
