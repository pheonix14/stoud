import os
import re
import sys
import time
import math
import subprocess
import threading
import urllib.request
import urllib.parse
import http.cookiejar
import tempfile
import zipfile
import shutil
import gc
from drive_stream import DriveStream

active_process = None
rtmp_relay_process = None
active_thread = None
stream_launch_lock = threading.Lock()
log_messages = []
log_entries = []
log_sequence = 0
log_lock = threading.Lock()
active_stream_info = {
    "status": "idle",
    "title": None,
    "url": None,
    "start_time": None,
    "pid": None,
    "quality": None,
    "metrics": {
        "bitrate": "N/A",
        "speed": "N/A",
        "fps": "N/A",
        "frame": "0",
        "time": "00:00:00"
    },
    "health": "Unknown",
    "is_sharded": False,
    "shard_info": None,
    "filesize_gb": None
}

FFMPEG_STATUS = "Not Checked"
download_progress_message = ""

# ============================================================
# RENDER FREE-TIER TUNING CONSTANTS
# ============================================================
RENDER_RAM_MB = int(os.environ.get("STOUD_RAM_LIMIT_MB", "450"))
BUDGET_BUFSIZE_KB = "512k"
BUDGET_MAXRATE_KB = "1200k"
BUDGET_BITRATE_KB = "1000k"
TEMP_CACHE_DIR = os.path.join(tempfile.gettempdir(), "stoud_cache")
os.makedirs(TEMP_CACHE_DIR, exist_ok=True)

# ============================================================
# SYSTEM HEALTH & RESOURCE MONITORING
# ============================================================
def get_available_memory_mb():
    """Get available memory in MB (Linux /proc/meminfo or Windows fallback)."""
    try:
        if sys.platform == "linux" and os.path.exists("/proc/meminfo"):
            with open("/proc/meminfo", "r") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) // 1024
        elif sys.platform == "win32":
            import ctypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return int(stat.ullAvailPhys // (1024 * 1024))
    except Exception:
        pass
    return RENDER_RAM_MB

def get_available_disk_mb():
    """Get free disk space in MB."""
    try:
        total, used, free = shutil.disk_usage("/")
        return free // (1024 * 1024)
    except Exception:
        return 500

def cleanup_temp_cache():
    """Clean up old temp files and invoke garbage collector to reclaim RAM."""
    try:
        if os.path.exists(TEMP_CACHE_DIR):
            for f in os.listdir(TEMP_CACHE_DIR):
                filepath = os.path.join(TEMP_CACHE_DIR, f)
                try:
                    if os.path.isfile(filepath) and (time.time() - os.path.getmtime(filepath) > 180):
                        os.remove(filepath)
                except Exception:
                    pass
    except Exception:
        pass
    gc.collect()

# ============================================================
# FFMPEG EXECUTABLE DISCOVERY & SETUP
# ============================================================
def get_ffmpeg_status():
    global FFMPEG_STATUS, download_progress_message
    if download_progress_message:
        return download_progress_message
        
    if sys.platform == "win32":
        local_ffmpeg = os.path.join(os.getcwd(), "ffmpeg.exe")
        local_ffprobe = os.path.join(os.getcwd(), "ffprobe.exe")
        if os.path.exists(local_ffmpeg) and os.path.exists(local_ffprobe):
            FFMPEG_STATUS = "Installed Locally"
            return "Installed Locally"
            
    try:
        subprocess.run(["ffmpeg", "-version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        FFMPEG_STATUS = "Installed in System PATH"
        return "Installed in System PATH"
    except FileNotFoundError:
        pass
        
    FFMPEG_STATUS = "Not Installed"
    return "Not Installed"

def download_ffmpeg_background():
    global download_progress_message
    if sys.platform != "win32":
        download_progress_message = "Platform is Linux/Docker. FFmpeg is installed via apt-get."
        return
        
    def update_progress(msg):
        global download_progress_message
        download_progress_message = msg
        print(f"FFmpeg Downloader: {msg}")
        
    def worker():
        global download_progress_message, FFMPEG_STATUS
        try:
            update_progress("Starting download of FFmpeg release archive...")
            zip_url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
            temp_zip = os.path.join(os.getcwd(), "ffmpeg_temp.zip")
            
            req = urllib.request.Request(zip_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req) as resp:
                total_size = int(resp.headers.get('content-length', 0))
                downloaded = 0
                with open(temp_zip, "wb") as f:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_size > 0:
                            percent = int((downloaded / total_size) * 100)
                            update_progress(f"Downloading FFmpeg: {percent}% ({downloaded // (1024*1024)}MB / {total_size // (1024*1024)}MB)")
            
            update_progress("Extracting binaries...")
            with zipfile.ZipFile(temp_zip) as z:
                for file_info in z.infolist():
                    filename = file_info.filename
                    if filename.endswith("ffmpeg.exe") and not os.path.basename(filename).startswith("._"):
                        with z.open(file_info) as source, open(os.path.join(os.getcwd(), "ffmpeg.exe"), "wb") as target:
                            target.write(source.read())
                    elif filename.endswith("ffprobe.exe") and not os.path.basename(filename).startswith("._"):
                        with z.open(file_info) as source, open(os.path.join(os.getcwd(), "ffprobe.exe"), "wb") as target:
                            target.write(source.read())
            try:
                os.remove(temp_zip)
            except Exception:
                pass
            FFMPEG_STATUS = "Installed Locally"
            update_progress("")
        except Exception as e:
            update_progress(f"Failed: {str(e)}")
            FFMPEG_STATUS = "Download Failed"
            
    threading.Thread(target=worker, daemon=True).start()

def get_ffmpeg_executable():
    if sys.platform == "win32":
        local_ffmpeg = os.path.join(os.getcwd(), "ffmpeg.exe")
        if os.path.exists(local_ffmpeg):
            return local_ffmpeg
    return "ffmpeg"

# ============================================================
# LOGGING
# ============================================================
def add_log(message):
    global log_messages, log_entries, log_sequence
    timestamp = time.strftime("[%Y-%m-%d %H:%M:%S]")
    formatted = f"{timestamp} {message}"
    with log_lock:
        log_sequence += 1
        log_messages.append(formatted)
        log_entries.append({"id": log_sequence, "message": formatted})
        if len(log_messages) > 300:
            log_messages.pop(0)
            log_entries.pop(0)

# ============================================================
# MEDIA HELPERS & GOOGLE DRIVE SHARD ENGINE
# ============================================================
def extract_gdrive_id(url):
    """Extract Google Drive file ID from various URL patterns."""
    if not url:
        return None
    patterns = [
        r'/file/d/([a-zA-Z0-9_-]+)',
        r'id=([a-zA-Z0-9_-]+)',
        r'/open\?id=([a-zA-Z0-9_-]+)',
        r'/uc\?id=([a-zA-Z0-9_-]+)'
    ]
    for p in patterns:
        m = re.search(p, url)
        if m:
            return m.group(1)
    return None

def resolve_gdrive_url(url):
    """
    Resolve Google Drive link (even 50GB+) to direct streaming URL.
    Handles Google's large-file virus confirmation tokens and Range capability.
    """
    import yt_dlp
    add_log(f"Resolving Google Drive URL: {url}")
    file_id = extract_gdrive_id(url)
    
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
    }
    
    video_url = None
    user_agent = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
    title = f'GDrive Video ({file_id})' if file_id else 'GDrive Video'
    
    # 1. First attempt with yt-dlp
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info:
                video_url = info.get('url')
                title = info.get('title') or title
                user_agent = info.get('http_headers', {}).get('User-Agent', user_agent)
    except Exception as e:
        add_log(f"yt-dlp GDrive resolution note: {e}")
        
    # 2. Fallback to direct download URL with confirm=t
    if not video_url and file_id:
        add_log(f"Using direct Google Drive API endpoint for ID: {file_id}")
        video_url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
        
    if not video_url:
        raise Exception("Could not resolve Google Drive stream URL.")
        
    add_log(f"Google Drive stream link ready for Range-Sharded engine.")
    return video_url, user_agent, title

def query_gdrive_file_size(direct_url, user_agent=None):
    """
    Fast query for file size using a 100-byte Range request.
    Downloads only 100 bytes, returns total size in bytes (e.g. 50GB = ~53,687,091,200).
    """
    try:
        headers = {"Range": "bytes=0-99"}
        if user_agent:
            headers["User-Agent"] = user_agent
        req = urllib.request.Request(direct_url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            cr = resp.headers.get("Content-Range")
            if cr and "/" in cr:
                total_str = cr.split("/")[1].strip()
                if total_str.isdigit():
                    return int(total_str)
    except Exception as e:
        add_log(f"Range size probe note: {e}")
    return None


def probe_remote_duration(direct_url, user_agent=None):
    """Read remote container metadata with FFprobe without downloading the file."""
    cmd = [
        get_ffmpeg_executable().replace("ffmpeg", "ffprobe"),
        "-v", "error",
        "-rw_timeout", "15000000",
        "-probesize", "10000000",
        "-analyzeduration", "10000000",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
    ]
    if user_agent:
        cmd.extend(["-user_agent", user_agent])
    cmd.append(direct_url)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
        if result.returncode == 0:
            duration = float(result.stdout.strip())
            return duration if math.isfinite(duration) and duration > 0 else None
        add_log(f"Remote duration probe note: {result.stderr.strip()[:240]}")
    except Exception as exc:
        add_log(f"Remote duration probe note: {exc}")
    return None

def get_local_mp4_duration(filepath):
    """Parse MP4 mvhd box to extract exact duration and timescale without external tools."""
    import struct
    try:
        if not os.path.isfile(filepath):
            return None
        with open(filepath, 'rb') as f:
            while True:
                header = f.read(8)
                if len(header) < 8:
                    break
                size, box_type = struct.unpack('>I4s', header)
                if size == 1:
                    size = struct.unpack('>Q', f.read(8))[0]
                    content_size = size - 16
                else:
                    content_size = size - 8
                
                if box_type == b'moov':
                    moov_data = f.read(min(content_size, 10 * 1024 * 1024))
                    idx = moov_data.find(b'mvhd')
                    if idx != -1:
                        version = moov_data[idx + 4]
                        if version == 0:
                            timescale, duration = struct.unpack('>II', moov_data[idx + 8 + 8 : idx + 8 + 8 + 8])
                        else:
                            timescale, duration = struct.unpack('>IQ', moov_data[idx + 8 + 16 : idx + 8 + 16 + 12])
                        if timescale > 0:
                            return duration / timescale
                    break
                else:
                    if content_size > 0:
                        f.seek(content_size, os.SEEK_CUR)
    except Exception:
        pass
    return None

def inspect_media(url):
    """
    Inspect a media link and return metadata including duration, filesize,
    whether it's a large 50GB file, and recommended shard plan.
    Supports Google Drive links, YouTube links, and local video captures.
    """
    import yt_dlp
    is_gdrive = "drive.google.com" in url
    is_youtube = "youtube.com" in url or "youtu.be" in url
    is_local = os.path.exists(url)
    
    info_dict = {
        "url": url,
        "is_gdrive": is_gdrive,
        "is_youtube": is_youtube,
        "is_local": is_local,
        "title": os.path.basename(url) if is_local else "Unknown Media",
        "duration": None,
        "duration_formatted": "Unknown",
        "filesize_bytes": None,
        "filesize_gb": None,
        "is_large": False,
        "recommended_shard_minutes": 30,
        "recommended_shards": 1
    }
    
    # 1. Local file inspection
    if is_local:
        try:
            size_bytes = os.path.getsize(url)
            info_dict["filesize_bytes"] = size_bytes
            info_dict["filesize_gb"] = round(size_bytes / (1024 ** 3), 2)
            info_dict["title"] = os.path.basename(url)
            
            dur = get_local_mp4_duration(url)
            if dur:
                info_dict["duration"] = dur
                secs = int(dur)
                info_dict["duration_formatted"] = time.strftime('%H:%M:%S', time.gmtime(secs))
        except Exception as e:
            add_log(f"Local file inspect error: {e}")
            
    # 2. Remote inspection via yt-dlp
    elif not is_local:
        try:
            ydl_opts = {'quiet': True, 'no_warnings': True, 'js_runtimes': {'node': {}}}
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                data = ydl.extract_info(url, download=False)
                if data:
                    info_dict["title"] = data.get("title", info_dict["title"])
                    info_dict["duration"] = data.get("duration")
                    if info_dict["duration"]:
                        secs = int(info_dict["duration"])
                        info_dict["duration_formatted"] = time.strftime('%H:%M:%S', time.gmtime(secs))
                    
                    direct_url = data.get("url")
                    if direct_url and is_gdrive:
                        ua = data.get('http_headers', {}).get('User-Agent')
                        size = query_gdrive_file_size(direct_url, ua)
                        if size:
                            info_dict["filesize_bytes"] = size
                            info_dict["filesize_gb"] = round(size / (1024 ** 3), 2)
                        if not info_dict["duration"]:
                            info_dict["duration"] = probe_remote_duration(direct_url, ua)
                            if info_dict["duration"]:
                                secs = int(info_dict["duration"])
                                info_dict["duration_formatted"] = time.strftime('%H:%M:%S', time.gmtime(secs))
        except Exception as e:
            add_log(f"Inspect error: {e}")
            if is_gdrive:
                fid = extract_gdrive_id(url)
                if fid:
                    info_dict["title"] = f"Google Drive Video ({fid})"
                    direct_url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
                    size = query_gdrive_file_size(direct_url)
                    if size:
                        info_dict["filesize_bytes"] = size
                        info_dict["filesize_gb"] = round(size / (1024 ** 3), 2)
                    if not info_dict["duration"]:
                        info_dict["duration"] = probe_remote_duration(direct_url)
                        if info_dict["duration"]:
                            secs = int(info_dict["duration"])
                            info_dict["duration_formatted"] = time.strftime('%H:%M:%S', time.gmtime(secs))
                        
    # Determine if large file
    size_gb = info_dict.get("filesize_gb") or 0
    duration_secs = info_dict.get("duration") or 0
    if size_gb >= 1.0 or duration_secs >= 1800 or is_gdrive:
        info_dict["is_large"] = True
        
    shard_secs = 30 * 60
    if duration_secs > 0:
        info_dict["recommended_shards"] = max(1, math.ceil(duration_secs / shard_secs))
    elif size_gb >= 50.0:
        info_dict["recommended_shards"] = max(1, math.ceil((size_gb * 8000 / 10) / shard_secs))
        
    return info_dict

def get_media_from_path(path):
    if not path:
        return ""
    if path.startswith("http://") or path.startswith("https://") or path.startswith("rtmp://"):
        return path
    
    if os.path.isdir(path):
        valid_exts = {".mp4", ".mkv", ".mov", ".avi", ".jpg", ".jpeg", ".png"}
        files = [os.path.join(path, f) for f in os.listdir(path) if any(f.lower().endswith(ext) for ext in valid_exts)]
        if files:
            import random
            selected = random.choice(files)
            add_log(f"Selected media '{os.path.basename(selected)}' from folder '{path}'")
            return selected
        add_log(f"No valid media files in folder: {path}")
        return ""
    return path

def extract_playlist_items(url):
    import yt_dlp
    add_log(f"Extracting playlist items for: {url}")
    ydl_opts = {'extract_flat': True, 'quiet': True, 'no_warnings': True, 'js_runtimes': {'node': {}}}
    items = []
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
            if 'entries' in info:
                for entry in info['entries']:
                    if entry and entry.get('url'):
                        vid_url = entry.get('url')
                        if not vid_url.startswith('http'):
                            vid_url = f"https://www.youtube.com/watch?v={entry.get('id')}"
                        items.append({
                            "title": entry.get('title', 'Unknown Video'),
                            "url": vid_url,
                            "type": "youtube"
                        })
            else:
                items.append({
                    "title": info.get('title', 'Unknown Video'),
                    "url": info.get('url', url),
                    "type": "youtube"
                })
        except Exception as e:
            add_log(f"Playlist extraction failed: {str(e)}")
            raise Exception(f"Failed to extract playlist: {str(e)}")
    return items

def resolve_youtube_url(url):
    import yt_dlp
    add_log(f"Resolving YouTube URL (Public/Unlisted): {url}")
    ydl_opts = {
        'format': 'bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[acodec^=mp4a]/bestvideo[vcodec^=avc1]+bestaudio/best[vcodec^=avc1]/bestvideo+bestaudio/best',
        'quiet': True,
        'no_warnings': True,
        'noplaylist': True,
        'js_runtimes': {'node': {}},
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except Exception as e:
            add_log(f"yt-dlp extraction failed: {str(e)}")
            raise Exception(f"yt-dlp extraction failed: {str(e)}")
            
        title = info.get('title', 'YouTube Video')
        requested_formats = info.get('requested_formats')
        if requested_formats and len(requested_formats) >= 2:
            return requested_formats[0].get('url'), requested_formats[1].get('url'), title, False
        else:
            return info.get('url'), None, title, True

# ============================================================
# FFMPEG STATS PARSER
# ============================================================
stats_regex = re.compile(
    r'frame=\s*(?P<frame>\d+)\s+fps=\s*(?P<fps>[\d\.]+)\s+q=.*size=\s*(?P<size>\d+\w*)\s+time=\s*(?P<time>[\d\:\.]+)\s+bitrate=\s*(?P<bitrate>[\d\.]+kbits/s|N/A)\s+speed=\s*(?P<speed>[\d\.]+x)'
)

def log_reader_thread(process, drive_stream=None):
    global active_stream_info, active_process
    try:
        while True:
            line = process.stderr.readline()
            if not line:
                break
            if isinstance(line, bytes):
                line = line.decode("utf-8", errors="replace")
            line_str = line.strip()
            if line_str:
                add_log(f"[FFmpeg] {line_str}")
                match = stats_regex.search(line_str)
                if match:
                    gd = match.groupdict()
                    active_stream_info["metrics"] = {
                        "bitrate": gd.get("bitrate", "N/A"),
                        "speed": gd.get("speed", "N/A"),
                        "fps": gd.get("fps", "N/A"),
                        "frame": gd.get("frame", "0"),
                        "time": gd.get("time", "00:00:00")
                    }
                    active_stream_info["health"] = "Active"
    except Exception as e:
        add_log(f"Error reading FFmpeg log: {str(e)}")
    finally:
        rc = process.wait()
        if drive_stream is not None:
            drive_stream.close()
        add_log(f"FFmpeg process exited with code {rc}")
        if active_process and active_process.pid == process.pid:
            active_process = None
            active_stream_info["status"] = "idle"
            active_stream_info["title"] = None
            active_stream_info["url"] = None
            active_stream_info["start_time"] = None
            active_stream_info["pid"] = None
            active_stream_info["quality"] = None
            active_stream_info["health"] = "Disconnected"
            active_stream_info["is_sharded"] = False
            active_stream_info["shard_info"] = None
            active_stream_info["metrics"] = {
                "bitrate": "N/A",
                "speed": "N/A",
                "fps": "N/A",
                "frame": "0",
                "time": "00:00:00"
            }
        cleanup_temp_cache()

def memory_watchdog_thread(process):
    """Keep memory under control on Render's 512MB RAM free dyno."""
    while process.poll() is None:
        try:
            avail_mb = get_available_memory_mb()
            if avail_mb < 60:
                add_log(f"[CRITICAL RAM ALERT] Available memory down to {avail_mb}MB! Triggering emergency GC.")
                gc.collect()
            elif avail_mb < 120:
                gc.collect()
        except Exception:
            pass
        time.sleep(20)

# ============================================================
# SHARDED STREAMING BUILDER
# ============================================================
def build_rtmp_relay_cmd(ffmpeg_exe, destinations, budget_mode=True):
    """
    Persistent RTMP relay that reads MPEG-TS from stdin and pushes one
    continuous, unbroken stream to all enabled RTMP destinations.
    """
    cmd = [ffmpeg_exe, "-y", "-f", "mpegts", "-i", "pipe:0"]
    for dest in destinations:
        full_rtmp_url = dest['rtmp_url']
        if dest.get('stream_key'):
            full_rtmp_url = f"{full_rtmp_url.rstrip('/')}/{dest['stream_key']}"
        cmd.extend(["-c", "copy"])
        if budget_mode:
            cmd.extend(["-max_muxing_queue_size", "256", "-flush_packets", "1"])
        cmd.extend(["-f", "flv", full_rtmp_url])
    return cmd

def build_ffmpeg_cmd(ffmpeg_exe, video_input, audio_input, destinations, quality="copy",
                     budget_mode=True, user_agent_str=None, is_image=False,
                     start_offset=None, duration=None, portrait_mode=False, pipe_output=False):
    """
    Constructs an ultra-optimized, memory-bounded FFmpeg command.
    
    Key Features for 50GB Google Drive files on Render:
    1. HTTP Range Request Streaming: Never downloads the file to disk.
    2. Input Fast Seeking: `-ss <offset>` before `-i` skips directly via Range headers.
    3. Strict RAM ceiling: Single thread, tiny mux queue, small bufsize.
    4. HTTP Reconnect resilience: Automatically survives network stutters.
    """
    cmd = [ffmpeg_exe]
    
    if user_agent_str:
        cmd.extend(["-user_agent", user_agent_str])
        
    cmd.extend(["-nostdin", "-y"])
    
    # === FAST INPUT SEEK (CRITICAL FOR SHARDING 50GB FILES) ===
    # Placed BEFORE -i so FFmpeg uses HTTP Range request to seek directly
    # without downloading any earlier parts of the 50GB file!
    if start_offset is not None and start_offset > 0:
        cmd.extend(["-ss", str(start_offset)])
        
    cmd.extend(["-re"])
    
    # === RENDER FREE TIER MEMORY CONSTRAINTS ===
    if budget_mode:
        cmd.extend([
            "-threads", "1",
            "-probesize", "10000000",       # 10MB probe limit (supports 13-50GB MP4/MKV moov atoms)
            "-analyzeduration", "10000000",  # 10s analyze limit
        ])
    
    # === HTTP RANGE & RECONNECT FLAGS ===
    is_http_input = video_input.startswith("http://") or video_input.startswith("https://")
    if is_http_input:
        cmd.extend([
            "-rw_timeout", "15000000",       # 15s socket read/write timeout
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", "30",
            "-reconnect_on_network_error", "1",
            "-reconnect_on_http_error", "4xx,5xx",
        ])
        
    if is_image:
        cmd.extend(["-loop", "1", "-framerate", "30"])
        
    cmd.extend(["-i", video_input])
    
    if audio_input:
        if audio_input.startswith("http"):
            cmd.extend([
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_delay_max", "30",
            ])
        if start_offset is not None and start_offset > 0:
            cmd.extend(["-ss", str(start_offset)])
        cmd.extend(["-i", audio_input])
        
    # === SHARD DURATION LIMIT ===
    if duration is not None and duration > 0:
        cmd.extend(["-t", str(duration)])
        
    # === OUTPUT ENCODING (PIPE OR DIRECT RTMP) ===
    effective_quality = "transcode" if portrait_mode else quality

    def append_encoding_args(target_cmd, output_fmt, output_target):
        if effective_quality == "copy":
            copy_args = [
                "-c:v", "copy",
                "-c:a", "aac",
                "-strict", "experimental"
            ]
            if budget_mode:
                copy_args.extend([
                    "-max_muxing_queue_size", "128",
                    "-flush_packets", "1"
                ])
            if audio_input:
                target_cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
            target_cmd.extend(copy_args)
            target_cmd.extend(["-f", output_fmt, output_target])
        else:
            if audio_input:
                target_cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
            transcode_args = [
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-tune", "zerolatency",
                "-pix_fmt", "yuv420p",
                "-g", "60",
                "-sc_threshold", "0",
                "-refs", "1",
                "-bf", "0",
                "-c:a", "aac",
                "-b:a", "96k",
                "-ar", "44100",
                "-ac", "2"
            ]
            if portrait_mode:
                w, h = ("720", "1280") if budget_mode else ("1080", "1920")
                transcode_args.extend([
                    "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"
                ])
            if budget_mode:
                transcode_args.extend([
                    "-b:v", BUDGET_BITRATE_KB,
                    "-maxrate", BUDGET_MAXRATE_KB,
                    "-bufsize", BUDGET_BUFSIZE_KB,
                    "-max_muxing_queue_size", "128",
                    "-flush_packets", "1"
                ])
            else:
                transcode_args.extend([
                    "-b:v", "2500k",
                    "-maxrate", "2500k",
                    "-bufsize", "5000k"
                ])
            target_cmd.extend(transcode_args)
            target_cmd.extend(["-f", output_fmt, output_target])

    if pipe_output:
        append_encoding_args(cmd, "mpegts", "pipe:1")
    else:
        for dest in destinations:
            full_rtmp_url = dest['rtmp_url']
            if dest.get('stream_key'):
                full_rtmp_url = f"{full_rtmp_url.rstrip('/')}/{dest['stream_key']}"
            append_encoding_args(cmd, "flv", full_rtmp_url)
            
    return cmd

# ============================================================
# STREAM CONTROL
# ============================================================
def _start_stream_impl(video_url, destinations, quality="copy", budget_mode=True,
                       start_offset=None, duration=None, shard_info=None,
                       portrait_mode=False, keep_rtmp_alive=False):
    """
    Launch streaming with sharding support and Render free tier safeguards.
    When keep_rtmp_alive=True (for sharded/queued streams), uses a single persistent
    RTMP relay process so YouTube/Twitch sees one continuous unbroken stream.
    """
    global active_process, rtmp_relay_process, active_thread, active_stream_info
    
    if active_process is not None:
        raise Exception("A stream is already active. Stop it first.")
        
    ffmpeg_exe = get_ffmpeg_executable()
    if get_ffmpeg_status() == "Not Installed":
        raise Exception("FFmpeg is not installed.")
        
    enabled_dests = [d for d in destinations if d.get("enabled")]
    if not enabled_dests:
        raise Exception("No active stream destinations configured/enabled.")
        
    cleanup_temp_cache()
    
    # System check
    avail_mb = get_available_memory_mb()
    disk_mb = get_available_disk_mb()
    add_log(f"[System Health] RAM: ~{avail_mb}MB | Disk: ~{disk_mb}MB | Budget Mode: {budget_mode}")
    
    is_youtube = "youtube.com" in video_url or "youtu.be" in video_url
    is_gdrive = "drive.google.com" in video_url
    
    video_input = None
    audio_input = None
    title = "Live Stream"
    is_combined = True
    user_agent_str = None
    filesize_gb = None
    drive_stream = None
    
    try:
        if is_youtube:
            video_input, audio_input, title, is_combined = resolve_youtube_url(video_url)
        elif is_gdrive:
            video_input, user_agent_str, title = resolve_gdrive_url(video_url)
            # Probe file size for metrics
            size_bytes = query_gdrive_file_size(video_input, user_agent_str)
            if size_bytes:
                filesize_gb = round(size_bytes / (1024 ** 3), 2)
                add_log(f"[GDrive Range Sharder] Stream target size: {filesize_gb} GB. Direct Range-streaming enabled.")
            drive_stream = DriveStream(lambda: resolve_gdrive_url(video_url))
            drive_stream.source = (video_input, user_agent_str)
            video_input = drive_stream.url
            user_agent_str = None
        else:
            video_input = video_url
            title = "Direct Video Stream"
    except Exception as e:
        add_log(f"Stream resolution error: {str(e)}")
        raise e
        
    is_image = video_input.lower().endswith(('.jpg', '.jpeg', '.png'))
    
    # Log shard progress if active
    if shard_info:
        add_log(f"[Shard Engine] Starting Shard {shard_info.get('index')} of {shard_info.get('total')} | "
                f"Offset: {start_offset or 0}s | Duration: {duration or 'Full'}s")
        title = f"[Shard {shard_info.get('index')}/{shard_info.get('total')}] {title}"
        
    use_relay = bool(keep_rtmp_alive or shard_info)
    if not use_relay and rtmp_relay_process is not None:
        stop_rtmp_relay()
    cmd = build_ffmpeg_cmd(
        ffmpeg_exe, video_input, audio_input, enabled_dests,
        quality=quality, budget_mode=budget_mode, user_agent_str=user_agent_str,
        is_image=is_image, start_offset=start_offset, duration=duration,
        portrait_mode=portrait_mode, pipe_output=use_relay
    )
    
    add_log(f"Launching FFmpeg streaming subprocess to {len(enabled_dests)} platforms...")
    
    startupinfo = None
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        
    env = os.environ.copy()
    if sys.platform == "linux" and budget_mode:
        env["MALLOC_ARENA_MAX"] = "2"
        
    try:
        if use_relay:
            if rtmp_relay_process is None or rtmp_relay_process.poll() is not None:
                relay_cmd = build_rtmp_relay_cmd(ffmpeg_exe, enabled_dests, budget_mode=budget_mode)
                rtmp_relay_process = subprocess.Popen(
                    relay_cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    startupinfo=startupinfo,
                    env=env
                )
                add_log(f"[Continuous Stream] Persistent RTMP relay started (PID: {rtmp_relay_process.pid}).")
            active_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                startupinfo=startupinfo,
                env=env
            )
            def _pipe_feeder(src_proc, dst_proc):
                try:
                    while True:
                        chunk = src_proc.stdout.read(65536)
                        if not chunk:
                            break
                        if dst_proc and dst_proc.stdin and dst_proc.poll() is None:
                            dst_proc.stdin.write(chunk)
                            dst_proc.stdin.flush()
                        else:
                            break
                except Exception:
                    pass
                finally:
                    try:
                        src_proc.stdout.close()
                    except Exception:
                        pass
            threading.Thread(target=_pipe_feeder, args=(active_process, rtmp_relay_process), daemon=True).start()
        else:
            active_process = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                startupinfo=startupinfo,
                env=env
            )
    except Exception as e:
        if drive_stream is not None:
            drive_stream.close()
        add_log(f"Failed to start FFmpeg subprocess: {str(e)}")
        raise Exception(f"Failed to start FFmpeg subprocess: {str(e)}")
        
    active_stream_info = {
        "status": "streaming",
        "title": title,
        "url": video_url,
        "start_time": time.time(),
        "pid": active_process.pid,
        "quality": quality,
        "metrics": {
            "bitrate": "N/A",
            "speed": "N/A",
            "fps": "N/A",
            "frame": "0",
            "time": "00:00:00"
        },
        "health": "Active",
        "is_sharded": bool(shard_info),
        "shard_info": shard_info,
        "filesize_gb": filesize_gb
    }
    
    add_log(f"Stream online! PID: {active_process.pid}. Broadcasting live.")
    
    active_thread = threading.Thread(target=log_reader_thread, args=(active_process, drive_stream), daemon=True)
    active_thread.start()
    
    if budget_mode:
        mem_thread = threading.Thread(target=memory_watchdog_thread, args=(active_process,), daemon=True)
        mem_thread.start()
        
    return active_stream_info


def start_stream(video_url, destinations, quality="copy", budget_mode=True,
                 start_offset=None, duration=None, shard_info=None,
                 portrait_mode=False, keep_rtmp_alive=False):
    if not stream_launch_lock.acquire(blocking=False):
        raise Exception("A stream is already starting. Please wait for the current request to finish.")
    try:
        return _start_stream_impl(
            video_url,
            destinations,
            quality=quality,
            budget_mode=budget_mode,
            start_offset=start_offset,
            duration=duration,
            shard_info=shard_info,
            portrait_mode=portrait_mode,
            keep_rtmp_alive=keep_rtmp_alive,
        )
    finally:
        stream_launch_lock.release()

def stop_rtmp_relay():
    global rtmp_relay_process
    relay = rtmp_relay_process
    rtmp_relay_process = None
    if relay is None:
        return False
    add_log(f"Closing persistent RTMP relay (PID: {relay.pid}).")
    try:
        if relay.poll() is None:
            relay.terminate()
            try:
                relay.wait(timeout=3)
            except subprocess.TimeoutExpired:
                relay.kill()
                relay.wait(timeout=3)
    except Exception as exc:
        add_log(f"Error closing RTMP relay: {exc}")
    return True


def stop_stream():
    global active_process, rtmp_relay_process, active_stream_info
    if active_process is None and rtmp_relay_process is None:
        add_log("Stop Stream: No active stream is running.")
        return False
        
    for label, proc in [("active stream", active_process), ("RTMP relay", rtmp_relay_process)]:
        if proc is None:
            continue
        add_log(f"Stopping {label} (PID: {proc.pid})...")
        try:
            proc.terminate()
            for _ in range(10):
                if proc.poll() is not None:
                    break
                time.sleep(0.2)
            else:
                proc.kill()
                proc.wait()
        except Exception as e:
            add_log(f"Error stopping {label} process: {str(e)}")
        
    active_process = None
    rtmp_relay_process = None
    active_stream_info["status"] = "idle"
    active_stream_info["title"] = None
    active_stream_info["url"] = None
    active_stream_info["start_time"] = None
    active_stream_info["pid"] = None
    active_stream_info["quality"] = None
    active_stream_info["health"] = "Disconnected"
    active_stream_info["is_sharded"] = False
    active_stream_info["shard_info"] = None
    active_stream_info["filesize_gb"] = None
    active_stream_info["metrics"] = {
        "bitrate": "N/A",
        "speed": "N/A",
        "fps": "N/A",
        "frame": "0",
        "time": "00:00:00"
    }
    cleanup_temp_cache()
    add_log("Stream stopped successfully.")
    return True

def get_live_status(after_log_id=None):
    global active_stream_info, log_messages, log_entries, log_sequence
    status = dict(active_stream_info)
    with log_lock:
        if after_log_id is None:
            entries = list(log_entries)
        else:
            entries = [entry for entry in log_entries if entry["id"] > after_log_id]
        status["logs"] = [entry["message"] for entry in entries]
        status["log_entries"] = entries
        status["last_log_id"] = log_sequence
    status["ffmpeg"] = get_ffmpeg_status()
    status["system"] = {
        "ram_available_mb": get_available_memory_mb(),
        "disk_available_mb": get_available_disk_mb(),
        "is_render": bool(os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_URL")),
    }
    return status
