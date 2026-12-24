import http.client
import io
import json
import pathlib
import sys
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import drive_source
from drive_stream import DriveStream, _MAX_STREAM_RETRIES


class FakeUpstreamResponse:
    def __init__(self, chunks, status=206, headers=None):
        self._chunks = list(chunks)
        self.status = status
        self.headers = headers or {}
        self.closed = False
        self.entered = False

    def __enter__(self):
        if self.closed:
            raise ValueError("I/O operation on closed file")
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        return False

    def read(self, size=-1):
        if self.closed:
            raise ValueError("I/O operation on closed file")
        if not self._chunks:
            return b""
        item = self._chunks.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self):
        self.closed = True


class DriveOAuthRefreshAndInspectTests(unittest.TestCase):
    def setUp(self):
        drive_source._cooldowns.clear()
        drive_source._failures.clear()
        drive_source._metadata.clear()
        self._prev_auth = drive_source._auth_provider
        self._prev_refresh = drive_source._auth_refresh_provider
        self.url = "https://drive.google.com/file/d/ten_gb_video_id/view"

    def tearDown(self):
        drive_source.set_auth_provider(self._prev_auth)
        drive_source.set_auth_refresh_provider(self._prev_refresh)

    def test_open_file_refreshes_token_once_on_401_and_retries(self):
        tokens = ["expired-token", "fresh-token"]
        refresh_calls = []
        seen_auth = []

        drive_source.set_auth_provider(lambda: tokens[0])
        drive_source.set_auth_refresh_provider(lambda: (refresh_calls.append(True), tokens.pop(0)))

        ok_resp = FakeUpstreamResponse([b"video-bytes"], status=206, headers={"Content-Type": "video/mp4"})

        def fake_urlopen(req, timeout=25):
            seen_auth.append(req.get_header("Authorization"))
            if len(seen_auth) == 1:
                raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO())
            return ok_resp

        with patch("drive_source.urllib.request.urlopen", side_effect=fake_urlopen):
            resp = drive_source.open_file(self.url, "bytes=0-10")

        self.assertIs(resp, ok_resp)
        self.assertEqual(len(refresh_calls), 1)
        self.assertEqual(seen_auth, ["Bearer expired-token", "Bearer fresh-token"])

    def test_open_file_stops_after_second_401_without_looping(self):
        refresh_calls = []
        drive_source.set_auth_provider(lambda: "still-bad-token")
        drive_source.set_auth_refresh_provider(lambda: refresh_calls.append(True))

        def fake_urlopen(req, timeout=25):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO())

        with patch("drive_source.urllib.request.urlopen", side_effect=fake_urlopen) as mocked:
            with self.assertRaises(drive_source.DriveUnavailable):
                drive_source.open_file(self.url, "bytes=0-10")

        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(len(refresh_calls), 1)

    def test_inspect_uses_drive_v3_metadata_for_10gb_file(self):
        drive_source.set_auth_provider(lambda: "valid-token")
        payload = json.dumps({
            "name": "BigStream.mp4",
            "size": "10737418240",
            "mimeType": "video/mp4",
        }).encode("utf-8")
        meta_resp = MagicMock()
        meta_resp.read.return_value = payload
        meta_resp.__enter__.return_value = meta_resp
        captured = {}

        def fake_urlopen(req, timeout=15):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            return meta_resp

        with patch("drive_source.urllib.request.urlopen", side_effect=fake_urlopen):
            info = drive_source.inspect(self.url)

        self.assertEqual(info["filesize_bytes"], 10737418240)
        self.assertEqual(info["title"], "BigStream.mp4")
        self.assertIn("fields=name%2Csize%2CmimeType", captured["url"])
        self.assertEqual(captured["auth"], "Bearer valid-token")

    def test_inspect_falls_back_to_range_probe_when_metadata_lacks_size(self):
        drive_source.set_auth_provider(lambda: "valid-token")
        meta_resp = MagicMock()
        meta_resp.read.return_value = json.dumps({"name": "NoSize.mp4"}).encode("utf-8")
        meta_resp.__enter__.return_value = meta_resp

        range_resp = FakeUpstreamResponse(
            [],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-0/12000000000"},
        )

        with patch("drive_source.urllib.request.urlopen", side_effect=[meta_resp, range_resp]) as mocked:
            info = drive_source.inspect(self.url)

        self.assertEqual(info["filesize_bytes"], 12000000000)
        self.assertEqual(info["title"], "NoSize.mp4")
        self.assertEqual(mocked.call_count, 2)


class DriveStreamResumeTests(unittest.TestCase):
    def setUp(self):
        self.url = "https://drive.google.com/file/d/resume_test_id/view"
        self.errors = []
        self.stream = DriveStream(lambda: (self.url, "agent"), on_error=self.errors.append)

    def tearDown(self):
        self.stream.close()

    def _get(self, byte_range=None):
        headers = {"Range": byte_range} if byte_range else {}
        req = urllib.request.Request(self.stream.url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read()

    @patch("drive_stream.time.sleep")
    @patch("drive_stream.drive_source.open_file")
    def test_resumes_mid_stream_after_incomplete_read(self, open_file, _sleep):
        first = FakeUpstreamResponse(
            [b"0123", http.client.IncompleteRead(b"45", 6)],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-9/10", "Content-Length": "10"},
        )
        second = FakeUpstreamResponse(
            [b"456789"],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 4-9/10", "Content-Length": "6"},
        )
        open_file.side_effect = [first, second]

        status, _, body = self._get("bytes=0-")
        self.assertEqual(status, 206)
        self.assertEqual(body, b"0123456789")
        self.assertEqual(open_file.call_args_list[1].args, (self.url, "bytes=4-"))
        self.assertTrue(any("resuming (1/" in msg for msg in self.errors))

    @patch("drive_stream.time.sleep")
    @patch("drive_stream.drive_source.open_file")
    def test_resumes_bounded_range_preserving_end_offset(self, open_file, _sleep):
        first = FakeUpstreamResponse(
            [b"abc", b""],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 10-15/100", "Content-Length": "6"},
        )
        second = FakeUpstreamResponse(
            [b"def"],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 13-15/100", "Content-Length": "3"},
        )
        open_file.side_effect = [first, second]

        status, _, body = self._get("bytes=10-15")
        self.assertEqual(status, 206)
        self.assertEqual(body, b"abcdef")
        self.assertEqual(open_file.call_args_list[1].args, (self.url, "bytes=13-15"))

    @patch("drive_stream.time.sleep")
    @patch("drive_stream.drive_source.open_file")
    def test_transient_open_file_failure_during_resume_does_not_reuse_closed_upstream(self, open_file, _sleep):
        first = FakeUpstreamResponse(
            [b"0123", OSError("network blip")],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-7/8", "Content-Length": "8"},
        )
        third = FakeUpstreamResponse(
            [b"4567"],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 4-7/8", "Content-Length": "4"},
        )
        open_file.side_effect = [first, OSError("dns hiccup"), third]

        status, _, body = self._get("bytes=0-")
        self.assertEqual(status, 206)
        self.assertEqual(body, b"01234567")
        self.assertEqual(open_file.call_count, 3)
        self.assertEqual(open_file.call_args_list[2].args, (self.url, "bytes=4-"))

    @patch("drive_stream.time.sleep")
    @patch("drive_stream.drive_source.open_file")
    def test_stops_after_max_retries(self, open_file, _sleep):
        first = FakeUpstreamResponse(
            [b"01", OSError("drop")],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-9/10", "Content-Length": "10"},
        )
        open_file.side_effect = [first] + [OSError("still down")] * _MAX_STREAM_RETRIES

        with self.assertRaises(http.client.IncompleteRead) as exc_ctx:
            self._get("bytes=0-")
        self.assertEqual(exc_ctx.exception.partial, b"01")
        self.assertEqual(open_file.call_count, 1 + _MAX_STREAM_RETRIES)
        self.assertTrue(any("dropped too many times" in msg for msg in self.errors))

    @patch("drive_stream.time.sleep")
    @patch("drive_stream.drive_source.open_file")
    def test_stops_on_drive_unavailable_during_resume(self, open_file, _sleep):
        first = FakeUpstreamResponse(
            [b"01", OSError("drop")],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-9/10", "Content-Length": "10"},
        )
        open_file.side_effect = [first, drive_source.DriveUnavailable("Rate limited", retry_after=30)]

        with self.assertRaises(http.client.IncompleteRead) as exc_ctx:
            self._get("bytes=0-")
        self.assertEqual(exc_ctx.exception.partial, b"01")
        self.assertEqual(open_file.call_count, 2)
        self.assertTrue(any("Rate limited" in msg for msg in self.errors))

    @patch("drive_stream.time.sleep")
    @patch("drive_stream.drive_source.open_file")
    def test_resumes_206_without_content_range_using_start_offset_plus_content_length(self, open_file, _sleep):
        first = FakeUpstreamResponse(
            [b"abcd", b""],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Length": "8"},
        )
        second = FakeUpstreamResponse(
            [b"efgh"],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Length": "4"},
        )
        open_file.side_effect = [first, second]

        status, _, body = self._get("bytes=100-")
        self.assertEqual(status, 206)
        self.assertEqual(body, b"abcdefgh")
        self.assertEqual(open_file.call_args_list[1].args, (self.url, "bytes=104-"))

    def test_downstream_write_oserror_does_not_reconnect_upstream(self):
        handler_cls = self.stream._handler()
        handler = object.__new__(handler_cls)
        handler.path = "/video"
        handler.headers = {"Range": "bytes=0-"}
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        handler.send_error = MagicMock()
        handler.wfile = MagicMock()
        handler.wfile.write.side_effect = TimeoutError("downstream client stalled")

        first = FakeUpstreamResponse(
            [b"0123", b"4567"],
            status=206,
            headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-7/8", "Content-Length": "8"},
        )
        with patch("drive_stream.drive_source.open_file", return_value=first) as open_file:
            handler.do_GET()

        self.assertEqual(open_file.call_count, 1)


if __name__ == "__main__":
    unittest.main()
