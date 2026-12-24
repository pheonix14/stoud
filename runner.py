import os
import time
import math
import datetime
import threading
import urllib.parse
import urllib.request
from settings import SettingsManager
import player

# Shared state for the background runner
runner_thread = None
runner_running = False
current_queue = []
active_schedule_id = None
auto_ping_thread = None
cleanup_thread = None
keep_alive_status = {
    "target_url": "",
    "interval_seconds": 300,
    "last_ping_ok": None,
    "last_ping_time": None,
    "last_error": "",
}
settings_mgr = SettingsManager()


def build_keepalive_url(configured_url, render_url, port="5000"):
    base = (configured_url or "").strip() or (render_url or "").strip()
    if not base:
        return f"http://127.0.0.1:{port}/api/health"
    parsed = urllib.parse.urlsplit(base)
    if parsed.path in ("", "/"):
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/api/health", parsed.query, ""))
    return base

def get_current_time():
    return datetime.datetime.now(datetime.timezone.utc)


def parse_schedule_time(time_str):
    if not time_str:
        return None
    raw = str(time_str).strip()
    try:
        iso_candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        parsed = datetime.datetime.fromisoformat(iso_candidate)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=datetime.timezone.utc)
        return parsed.astimezone(datetime.timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(raw, fmt).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    print(f"Error parsing schedule time '{time_str}'")
    return None


def next_schedule_run(schedule):
    repeat = (schedule.get("repeat") or "once").lower()
    if repeat not in ("daily", "weekly"):
        return None
    current = parse_schedule_time(schedule.get("time"))
    if current is None:
        current = get_current_time()
    delta = datetime.timedelta(days=1 if repeat == "daily" else 7)
    now_utc = get_current_time()
    next_dt = current + delta
    while next_dt <= now_utc:
        next_dt += delta
    return {
        "time": next_dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "scheduled",
    }

def persist_runtime_state(active_stream=None):
    """Persist queue and stream transitions to Supabase tables without breaking playback."""
    try:
        settings_mgr.persist_runtime_state(active_stream=active_stream, queue=list(current_queue))
    except Exception as exc:
        print(f"Runtime state persist warning: {exc}")


def restore_runtime_state():
    """Restore saved queue and any interrupted stream after a restart or redeploy."""
    global current_queue
    try:
        resume_stream, resume_queue = settings_mgr.get_resume_snapshot()
    except Exception as exc:
        print(f"Runtime state restore warning: {exc}")
        return False

    restored = list(resume_queue) if isinstance(resume_queue, list) else []
    did_restore = bool(restored)
    video = (resume_stream or {}).get("current_video") or {}
    if isinstance(resume_stream, dict) and resume_stream.get("status") == "streaming" and video.get("url"):
        if not restored or restored[0].get("url") != video.get("url"):
            restored.insert(0, {
                "url": video.get("url"),
                "title": video.get("title") or "Resumed Stream",
                "type": "gdrive" if "drive.google.com" in video.get("url", "") else "direct",
                "is_shard": False,
            })
        did_restore = True
        player.add_log(f"Recovered interrupted stream after restart: '{video.get('title') or video.get('url')}'")

    if did_restore:
        current_queue = restored
    return did_restore


def add_sharded_to_queue(url, title, shard_duration_minutes=30, info=None):
    """Queue one source without splitting its playback."""
    if not url:
        return False, 0
    current_queue.append({
        "url": url,
        "title": title or "Video",
        "type": "gdrive" if "drive.google.com" in url else "direct",
        "is_shard": False,
    })
    persist_runtime_state()
    return True, 1

def add_to_queue(url, title, auto_shard=None):
    if not url:
        return False
    if "list=" in url or "playlist" in url:
        try:
            items = player.extract_playlist_items(url)
            current_queue.extend(items)
            if items:
                persist_runtime_state()
            return bool(items)
        except Exception as exc:
            player.add_log(f"Playlist could not be loaded: {exc}")
            return False
    success, _ = add_sharded_to_queue(url, title)
    return success

def remove_from_queue(idx):
    global current_queue
    if 0 <= idx < len(current_queue):
        removed = current_queue.pop(idx)
        player.add_log(f"Removed video from active queue: '{removed.get('title')}'")
        persist_runtime_state()
        return True
    return False

def pinger_loop():
    """
    Render Free-Tier Keep-Alive Pinger.
    Pings its own public Render /api/health URL every 5 minutes to reset the 15-minute idle timer.
    """
    print("Auto-pinger thread started.")
    # Give Gunicorn a brief window to bind before the first self-ping.
    time.sleep(15)
    while runner_running:
        ping_url = ""
        target_url = ""
        try:
            config = settings_mgr.get_config(include_secrets=True)
            configured = config.get("settings", {}).get("auto_ping_url", "").strip()
            render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
            ping_url = configured or render_url
            port = os.environ.get("PORT", "5000")
            target_url = build_keepalive_url(configured, render_url, port)
            keep_alive_status["target_url"] = target_url
            keep_alive_status["interval_seconds"] = 300 if ping_url else 60

            req = urllib.request.Request(target_url, headers={"User-Agent": "Stoud-Render-KeepAlive"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read()
                keep_alive_status["last_ping_ok"] = True
                keep_alive_status["last_ping_time"] = int(time.time())
                keep_alive_status["last_error"] = ""
                if ping_url:
                    print(f"[Keep-Alive] Pinged own service: {target_url}")
        except Exception as e:
            keep_alive_status["last_ping_ok"] = False
            keep_alive_status["last_ping_time"] = int(time.time())
            keep_alive_status["last_error"] = f"{type(e).__name__}: {e}"
            if ping_url:
                print(f"[Keep-Alive Error] Could not ping {target_url}: {e}")

        # Ping every 5 minutes (300s) to stay well within Render's 15-min idle spin-down window
        sleep_secs = 300 if ping_url else 60
        time.sleep(sleep_secs)

def disk_cleanup_loop():
    """Periodic disk & RAM hygiene loop for Render 512MB RAM environment."""
    while runner_running:
        try:
            player.cleanup_temp_cache()
            ram_mb = player.get_available_memory_mb()
            disk_mb = player.get_available_disk_mb()
            if ram_mb < 70:
                player.add_log(f"[WATCHDOG] Free RAM tight: {ram_mb}MB. Cache purged.")
            if disk_mb < 50:
                player.add_log(f"[WATCHDOG] Free Disk tight: {disk_mb}MB.")
        except Exception:
            pass
        time.sleep(60)

def runner_loop():
    global runner_running, current_queue, active_schedule_id
    print("Background runner and watchdog loop started.")
    
    while runner_running:
        try:
            config = settings_mgr.get_config(include_secrets=True)
            schedules = config.get("schedules", [])
            settings = config.get("settings", {})
            active_stream = config.get("active_stream", {})
            
            destinations = settings.get("destinations", [])
            quality = settings.get("quality", "copy")
            budget_mode = settings.get("budget_mode", True)
            
            break_mode = settings.get("break_mode", False)
            break_video_url = settings.get("break_video_url", "")
            break_image_url = settings.get("break_image_url", "")
            intro_enabled = settings.get("intro_enabled", False)
            outro_enabled = settings.get("outro_enabled", False)
            intro_url = settings.get("intro_video_url", "")
            ending_url = settings.get("ending_video_url", "")
            
            now = get_current_time()
            
            # 1. Watchdog & Active Stream Monitor
            if player.active_process is None:
                # Loop video support
                was_streaming = (active_stream.get("status") == "streaming")
                last_video = active_stream.get("current_video") or {}
                if was_streaming and last_video and settings.get("loop_current_video", False) and not break_mode:
                    if last_video.get("is_shard") and last_video.get("original_url"):
                        success, _ = add_sharded_to_queue(
                            last_video["original_url"],
                            last_video.get("base_title") or last_video.get("title"),
                            shard_duration_minutes=last_video.get("shard_duration_minutes", 30),
                        )
                        if not success:
                            player.add_log("Loop skipped: could not rebuild the video shard queue.")
                    else:
                        current_queue.insert(0, {"url": last_video.get("url"), "title": last_video.get("title")})
                    player.add_log(f"Loop Active: Re-queuing '{last_video.get('title')}'")
                
                # A: Break Mode Active
                if break_mode:
                    break_media = player.get_media_from_path(break_video_url) or player.get_media_from_path(break_image_url)
                    if break_media:
                        try:
                            player.add_log(f"Watchdog: Break Mode is Active. Starting Break Stream: {break_media}")
                            player.start_stream(break_media, destinations, quality, budget_mode=budget_mode, portrait_mode=settings.get("portrait_mode", False))
                            settings_mgr.update_active_stream({
                                "status": "streaming",
                                "current_video": {"title": "Break Stream", "url": break_media},
                                "start_time": time.time()
                            })
                        except Exception as e:
                            player.add_log(f"Watchdog: Failed to start break stream: {e}")
                    else:
                        player.add_log("Watchdog: Break Mode is Active, but no media configured.")
                        
                # B: Advance Queue (Supports Shards seamlessly)
                elif current_queue:
                    next_item = current_queue.pop(0)
                    url = next_item.get("url")
                    title = next_item.get("title", "Queue Item")
                    start_offset = next_item.get("start_offset")
                    duration = next_item.get("duration")
                    shard_info = None
                    if next_item.get("is_shard"):
                        shard_info = {
                            "index": next_item.get("shard_index"),
                            "total": next_item.get("shard_total")
                        }
                    
                    try:
                        player.add_log(f"Queue: Launching '{title}'")
                        info = player.start_stream(
                            url, destinations, quality,
                            budget_mode=budget_mode,
                            start_offset=start_offset,
                            duration=duration,
                            shard_info=shard_info,
                            portrait_mode=settings.get("portrait_mode", False),
                            keep_rtmp_alive=bool(next_item.get("is_shard") or current_queue)
                        )
                        persist_runtime_state(active_stream={
                            "status": "streaming",
                            "current_video": {
                                "title": title,
                                "url": url,
                                "is_shard": bool(next_item.get("is_shard")),
                                "original_url": next_item.get("original_url"),
                                "base_title": next_item.get("base_title"),
                                "shard_duration_minutes": next_item.get("shard_duration_minutes"),
                            },
                            "start_time": time.time(),
                        })
                    except Exception as e:
                        player.add_log(f"Queue error on '{title}': {str(e)}")
                        if "drive.google.com" in url:
                            time.sleep(5)
                else:
                    player.stop_rtmp_relay()
                    if active_schedule_id:
                        finished = next((s for s in schedules if s.get("id") == active_schedule_id), None)
                        next_run = next_schedule_run(finished) if finished else None
                        if next_run:
                            print(f"Schedule {active_schedule_id} rescheduled to {next_run['time']}.")
                            settings_mgr.update_schedule(active_schedule_id, next_run)
                        else:
                            print(f"Schedule {active_schedule_id} completed.")
                            settings_mgr.update_schedule_status(active_schedule_id, "completed")
                        active_schedule_id = None
                        
                    if active_stream.get("status") != "idle":
                        persist_runtime_state(active_stream={
                            "status": "idle",
                            "current_video": None,
                            "start_time": None,
                        })
            else:
                # Active streaming checks
                if break_mode and active_stream.get("current_video", {}).get("title") != "Break Stream":
                    player.add_log("Watchdog: Break Mode turned ON. Terminating active content...")
                    player.stop_stream()
                elif not break_mode and active_stream.get("current_video", {}).get("title") == "Break Stream":
                    player.add_log("Watchdog: Break Mode turned OFF. Returning to normal queue...")
                    player.stop_stream()
                else:
                    live_status = player.get_live_status()
                    settings_mgr.update_active_stream({
                        "status": "streaming",
                        "current_video": {"title": live_status.get("title"), "url": live_status.get("url")},
                        "start_time": live_status.get("start_time")
                    })
                    
            # 2. Check and trigger scheduled events
            if not break_mode:
                for s in schedules:
                    if s.get("status") == "scheduled":
                        sched_time = parse_schedule_time(s.get("time"))
                        if sched_time and sched_time <= now:
                            print(f"Schedule '{s.get('name')}' is due.")
                            if player.active_process is not None:
                                player.add_log(f"Schedule skipped: '{s.get('name')}' — another stream is active.")
                                settings_mgr.update_schedule_status(s.get("id"), "failed")
                                continue
                                
                            active_schedule_id = s.get("id")
                            settings_mgr.update_schedule_status(active_schedule_id, "running")
                            target_url = s.get("url")
                            
                            items_to_queue = []
                            if intro_enabled and intro_url:
                                intro_media = player.get_media_from_path(intro_url)
                                if intro_media:
                                    items_to_queue.append({"url": intro_media, "title": "Intro Presentation"})
                                
                            if target_url.startswith("playlist:"):
                                playlist_id = target_url.split(":")[1]
                                playlists = config.get("playlists", [])
                                playlist = next((p for p in playlists if p.get("id") == playlist_id), None)
                                if playlist and playlist.get("items"):
                                    items_to_queue.extend(playlist.get("items"))
                                else:
                                    settings_mgr.update_schedule_status(active_schedule_id, "failed")
                                    active_schedule_id = None
                                    continue
                            else:
                                items_to_queue.append({"url": target_url, "title": s.get("name"), "is_shard": False})
                                    
                            if outro_enabled and ending_url:
                                outro_media = player.get_media_from_path(ending_url)
                                if outro_media:
                                    items_to_queue.append({"url": outro_media, "title": "Ending Credits"})
                                    
                            current_queue = items_to_queue
                            
        except Exception as e:
            print(f"Error in runner loop iteration: {e}")
            
        time.sleep(3)

def start_runner():
    global runner_thread, runner_running, auto_ping_thread, cleanup_thread
    if runner_running:
        return
    runner_running = True
    restore_runtime_state()
    
    runner_thread = threading.Thread(target=runner_loop, daemon=True)
    runner_thread.start()
    
    auto_ping_thread = threading.Thread(target=pinger_loop, daemon=True)
    auto_ping_thread.start()
    
    cleanup_thread = threading.Thread(target=disk_cleanup_loop, daemon=True)
    cleanup_thread.start()
    
    print("Background runner, keep-alive pinger, and memory watchdog started.")

def stop_runner():
    global runner_running
    runner_running = False
    print("Background runner stopped.")
