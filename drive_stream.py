"""Stream a public Drive video through a local HTTP range reader."""

import http.server
import re
import threading
import time
import urllib.error
import urllib.request


class DriveStream:
    def __init__(self, resolve):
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
                if byte_range and not re.fullmatch(r"bytes=\d+-\d*", byte_range):
                    self.send_error(416)
                    return
                upstream = None
                for attempt in range(4):
                    try:
                        url, agent = stream._source(refresh=attempt == 1)
                        headers = {"User-Agent": agent or "Stoud-Video-Reader"}
                        if byte_range:
                            headers["Range"] = byte_range
                        upstream = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30)
                        if "text/html" in upstream.headers.get("Content-Type", "").lower():
                            upstream.close()
                            upstream = None
                            if attempt == 0:
                                continue
                            break
                        break
                    except urllib.error.HTTPError as exc:
                        if exc.code == 416:
                            self.send_error(416)
                            return
                        if exc.code == 403 and attempt == 0:
                            continue
                        if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                            try:
                                delay = min(60, max(1, int(exc.headers.get("Retry-After", 2 ** (attempt + 1)))))
                            except (ValueError, TypeError):
                                delay = 2 ** (attempt + 1)
                            time.sleep(delay)
                            continue
                        break
                    except OSError:
                        if attempt < 3:
                            time.sleep(2 ** attempt)
                            continue
                        break
                if upstream is None:
                    self.send_error(502, "Video source unavailable")
                    return
                try:
                    with upstream:
                        self.send_response(upstream.status)
                        for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                            if upstream.headers.get(name):
                                self.send_header(name, upstream.headers[name])
                        self.end_headers()
                        while chunk := upstream.read(256 * 1024):
                            self.wfile.write(chunk)
                except (OSError, BrokenPipeError):
                    pass

        return Handler

    def close(self):
        self.server.shutdown()
        self.server.server_close()
