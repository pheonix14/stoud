"""Stream a public Drive video through a local HTTP range reader."""

import http.server
import re
import threading
import time
import urllib.error
import urllib.request
import drive_source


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
                if byte_range and not re.fullmatch(r"bytes=\d+-\d*", byte_range):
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
