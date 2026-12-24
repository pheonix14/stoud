import io
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestYouTubeDownloadAndCookies(unittest.TestCase):
    def test_cookiefile_applied_only_to_youtube_urls(self):
        import player

        sample = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tvalue"
        with patch.dict(os.environ, {"YOUTUBE_COOKIES": sample}, clear=False):
            yt_opts = {}
            player._apply_youtube_cookie_opt(yt_opts, "https://www.youtube.com/watch?v=i1fkc7opPp0")
            self.assertIsInstance(yt_opts.get("cookiefile"), io.StringIO)
            self.assertIn("SID\tvalue", yt_opts["cookiefile"].getvalue())

            drive_opts = {}
            player._apply_youtube_cookie_opt(drive_opts, "https://drive.google.com/file/d/abc/view")
            self.assertNotIn("cookiefile", drive_opts)

    def test_download_youtube_to_temp_checks_disk_space(self):
        import player

        with patch.object(player, "get_available_disk_mb", return_value=50):
            with self.assertRaises(Exception) as ctx:
                player.download_youtube_to_temp("https://youtu.be/test123")
            self.assertIn("Insufficient disk space", str(ctx.exception))

    def test_download_youtube_to_temp_returns_downloaded_file(self):
        import player

        with tempfile.TemporaryDirectory() as tmpdir:
            fake_file = os.path.join(tmpdir, "yt_test.mp4")
            with open(fake_file, "wb") as f:
                f.write(b"fake-mp4")

            fake_ydl = MagicMock()
            fake_ydl.__enter__.return_value = fake_ydl
            fake_ydl.extract_info.return_value = {"title": "Sample Video", "vcodec": "avc1.640028"}
            fake_ydl.prepare_filename.return_value = fake_file

            with (
                patch.object(player, "get_available_disk_mb", return_value=500),
                patch.dict(os.environ, {"YOUTUBE_COOKIES": ""}, clear=False),
                patch("yt_dlp.YoutubeDL", return_value=fake_ydl),
            ):
                filepath, title, copy_ok = player.download_youtube_to_temp("https://youtu.be/test123")

            self.assertEqual(filepath, fake_file)
            self.assertEqual(title, "Sample Video")
            self.assertTrue(copy_ok)

    def test_api_stream_start_forwards_download_first(self):
        import main

        captured = {}

        def fake_start(url, dests, quality, **kwargs):
            captured["kwargs"] = kwargs
            return {"title": "Test", "start_time": 1.0}

        client = main.app.test_client()
        with (
            patch.object(main.player, "start_stream", side_effect=fake_start),
            patch.object(main.settings_mgr, "update_active_stream", return_value=True),
        ):
            resp = client.post(
                "/api/stream/start",
                json={
                    "url": "https://www.youtube.com/watch?v=i1fkc7opPp0",
                    "rtmp_url": "rtmp://a.rtmp.youtube.com/live2/test-key",
                    "download_first": True,
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(captured["kwargs"].get("download_first"))


if __name__ == "__main__":
    unittest.main()
