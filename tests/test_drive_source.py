import io
import time
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

import drive_source
import player


class DriveSourceTests(unittest.TestCase):
    def setUp(self):
        drive_source._cooldowns.clear()
        drive_source._failures.clear()
        drive_source._metadata.clear()
        self.url = "https://drive.google.com/file/d/example_id/view"

    def test_only_drive_hosts_are_recognized(self):
        self.assertEqual(drive_source.file_id(self.url), "example_id")
        self.assertIsNone(drive_source.file_id("https://example.com/?id=example_id"))
        self.assertIn("resourcekey=abc", drive_source.direct_url(self.url + "?resourcekey=abc"))

    @patch("drive_source.urllib.request.urlopen")
    def test_rate_limit_cooldown_prevents_repeated_requests(self, urlopen):
        urlopen.side_effect = urllib.error.HTTPError(
            self.url, 429, "Too Many Requests", {"Retry-After": "120"}, io.BytesIO()
        )
        with self.assertRaises(drive_source.DriveUnavailable) as first:
            drive_source.inspect(self.url)
        self.assertEqual(first.exception.retry_after, 120)
        with self.assertRaises(drive_source.DriveUnavailable):
            drive_source.open_file(self.url, "bytes=0-")
        self.assertEqual(urlopen.call_count, 1)

    @patch("drive_source.urllib.request.urlopen")
    def test_inspection_is_cached_and_does_not_read_video(self, urlopen):
        response = MagicMock()
        response.status = 206
        response.headers = {"Content-Type": "video/mp4", "Content-Range": "bytes 0-0/50000000000"}
        response.__enter__.return_value = response
        urlopen.return_value = response
        self.assertEqual(drive_source.inspect(self.url)["filesize_bytes"], 50000000000)
        drive_source.inspect(self.url)
        self.assertEqual(urlopen.call_count, 1)
        response.read.assert_not_called()

    @patch("drive_source.urllib.request.urlopen")
    def test_html_is_not_passed_to_ffmpeg(self, urlopen):
        response = MagicMock(status=200, headers={"Content-Type": "text/html"})
        urlopen.return_value = response
        with self.assertRaises(drive_source.DriveUnavailable):
            drive_source.open_file(self.url)
        response.close.assert_called_once()

    def test_drive_inspection_never_uses_ytdlp(self):
        with patch.object(drive_source, "inspect", return_value={"filesize_bytes": 1024}):
            with patch("yt_dlp.YoutubeDL") as extractor:
                result = player.inspect_media(self.url)
        self.assertTrue(result["is_gdrive"])
        extractor.assert_not_called()

    def test_youtube_separate_formats_and_codec(self):
        with patch("yt_dlp.YoutubeDL") as extractor:
            extractor.return_value.__enter__.return_value.extract_info.return_value = {
                "title": "Example",
                "requested_formats": [
                    {"url": "https://example.com/video", "vcodec": "avc1.640028", "acodec": "none"},
                    {"url": "https://example.com/audio", "vcodec": "none", "acodec": "mp4a.40.2"},
                ],
            }
            video, audio, title, compatible = player.resolve_youtube_url("https://youtu.be/example")
        self.assertEqual((video, audio, title, compatible),
                         ("https://example.com/video", "https://example.com/audio", "Example", True))

    def test_ffmpeg_does_not_retry_rate_limits(self):
        command = player.build_ffmpeg_cmd("ffmpeg", "http://127.0.0.1/video", None,
                                          [{"rtmp_url": "rtmp://example.invalid/live"}])
        self.assertEqual(command[command.index("-reconnect_on_http_error") + 1], "500,502,504")


if __name__ == "__main__":
    unittest.main()
