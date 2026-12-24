"""Stream a Drive video (including 10GB+ files) through a local HTTP range reader with auto-resume."""

import http.client
import http.server
import re
import threading
import time
import urllib.error
import drive_source

_MAX_STREAM_RETRIES = 5


def _parse_start_and_end(byte_range):
    if not byte_range:
        return 0, None
    match = re.fullmatch(r"bytes=(\d+)-(\d*)", byte_range)
    if not match:
        return None, None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else None
    return start, end


def _parse_expected_end(headers, status, start_offset, end_offset):
    if end_offset is not None:
        return end_offset
    content_range = headers.get("Content-Range", "")
    if "/" in content_range:
        total = content_range.rsplit("/", 1)[-1].strip()
        if total.isdigit():
            return int(total) - 1
    content_length = headers.get("Content-Length", "")
    if content_length.isdigit():
        length = int(content_length)
        base = start_offset if status == 206 else 0
        return base + length - 1
    return None


class DriveStream:
    def __init__(self, resolve, on_error=None):
        self.on_error = on_error or (lambda message: None)
        self.resolve = resolve
        self.lock = threading.Lock()
        self.source = None
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}/video"

    def _source(self, refresh=False):
        with self.lock:
            if refresh or self.source is None:
                self.source = self.resolve()[:2]
            return self.source

    def _handler(self):
        stream = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path != "/video":
                    self.send_error(404)
                    return
                byte_range = self.headers.get("Range")
                start_offset, end_offset = _parse_start_and_end(byte_range)
                if start_offset is None:
                    self.send_error(416)
                    return
                upstream = None
                try:
                    url, _ = stream._source()
                    upstream = drive_source.open_file(url, byte_range)
                except drive_source.DriveUnavailable as exc:
                    stream.on_error(str(exc))
                    self.send_response(503 if exc.retry_after else 502)
                    if exc.retry_after:
                        self.send_header("Retry-After", str(exc.retry_after))
                    self.end_headers()
                    return
                except urllib.error.HTTPError as exc:
                    self.send_error(416 if exc.code == 416 else 502)
                    return
                except OSError:
                    self.send_error(502, "Video source unavailable")
                    return

                expected_end = _parse_expected_end(upstream.headers, upstream.status, start_offset, end_offset)
                current_pos = start_offset
                retries = 0
                headers_sent = False

                while True:
                    progress = False
                    if upstream is not None:
                        try:
                            with upstream:
                                if not headers_sent:
                                    try:
                                        self.send_response(upstream.status)
                                        for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                                            if upstream.headers.get(name):
                                                self.send_header(name, upstream.headers[name])
                                        self.end_headers()
                                    except OSError:
                                        return
                                    headers_sent = True
                                while True:
                                    chunk = upstream.read(256 * 1024)
                                    if not chunk:
                                        break
                                    try:
                                        self.wfile.write(chunk)
                                    except OSError:
                                        # Downstream FFmpeg client disconnected or stalled.
                                        return
                                    current_pos += len(chunk)
                                    progress = True
                        except (OSError, http.client.IncompleteRead, http.client.HTTPException):
                            pass
                        finally:
                            upstream = None

                    if expected_end is None or current_pos > expected_end:
                        return
                    if progress:
                        retries = 0
                    retries += 1
                    if retries > _MAX_STREAM_RETRIES:
                        stream.on_error("Google Drive connection dropped too many times; stopping stream.")
                        return
                    resume_range = f"bytes={current_pos}-{expected_end}" if end_offset is not None else f"bytes={current_pos}-"
                    stream.on_error(f"Google Drive stream interrupted at {current_pos // (1024 * 1024)}MB; resuming ({retries}/{_MAX_STREAM_RETRIES})...")
                    time.sleep(min(10, retries))
                    try:
                        upstream = drive_source.open_file(url, resume_range)
                    except drive_source.DriveUnavailable as exc:
                        stream.on_error(str(exc))
                        return
                    except (urllib.error.HTTPError, OSError):
                        upstream = None
                        continue

        return Handler

    def close(self):
        self.server.shutdown()
        self.server.server_close()
