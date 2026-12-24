import json
import pathlib
import sys
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class LargeDriveApiTests(unittest.TestCase):
    def setUp(self):
        import drive_source
        drive_source._cooldowns.clear()
        drive_source._failures.clear()
        drive_source._metadata.clear()
        self._prev_auth = drive_source._auth_provider

    def tearDown(self):
        import drive_source
        drive_source.set_auth_provider(self._prev_auth)

    def test_drive_api_urls_enable_shared_drives_for_large_files(self):
        import drive_source
        url = "https://drive.google.com/file/d/shared_100gb_id/view"
        self.assertIn("supportsAllDrives=true", drive_source._api_meta_url(url))
        self.assertIn("supportsAllDrives=true", drive_source._api_media_url(url))

    def test_drive_inspect_supports_100gb_file_metadata(self):
        import drive_source
        url = "https://drive.google.com/file/d/hundred_gb_id/view"
        drive_source.set_auth_provider(lambda: "valid-token")
        resp = MagicMock()
        resp.read.return_value = json.dumps({
            "name": "UltraStream100GB.mp4",
            "size": "107374182400",
            "mimeType": "video/mp4",
        }).encode("utf-8")
        resp.__enter__.return_value = resp
        with patch("drive_source.urllib.request.urlopen", return_value=resp):
            info = drive_source.inspect(url)
        self.assertEqual(info["filesize_bytes"], 107374182400)
        self.assertEqual(info["title"], "UltraStream100GB.mp4")

    def test_drive_stream_allows_at_least_eight_consecutive_resume_retries(self):
        import drive_stream
        self.assertGreaterEqual(drive_stream._MAX_STREAM_RETRIES, 8)

    def test_ffmpeg_uses_larger_probe_and_rw_timeout_for_very_large_drive_files(self):
        import player
        cmd = player.build_ffmpeg_cmd(
            "ffmpeg",
            "http://127.0.0.1:5000/video",
            None,
            [{"rtmp_url": "rtmp://a.rtmp.youtube.com/live2", "stream_key": "k", "enabled": True}],
            budget_mode=True,
        )
        self.assertEqual(cmd[cmd.index("-probesize") + 1], "32000000")
        self.assertEqual(cmd[cmd.index("-rw_timeout") + 1], "30000000")


class ReleaseVersionAndMobilePortraitTests(unittest.TestCase):
    def test_version_bumped_to_3_9_0_across_app_pages_and_readme(self):
        import main
        self.assertEqual(main.APP_VERSION, "3.9.0")
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Stoud 3.9.0", readme)
        self.assertNotIn("3.8.0", readme)
        for page in ("index.html", "scheduled.html", "playlists.html", "saved.html", "settings.html"):
            html = (REPO_ROOT / "pages" / page).read_text(encoding="utf-8")
            self.assertIn("Stoud 3.9.0", html, f"Missing 3.9.0 in {page}")
            self.assertNotIn("Stoud 3.5", html, f"Stale Stoud 3.5 in {page}")
            self.assertNotIn("3.8.0", html, f"Stale 3.8.0 in {page}")

    def test_mobile_portrait_css_has_5col_nav_and_stacked_destinations(self):
        css = (REPO_ROOT / "css" / "style.css").read_text(encoding="utf-8")
        settings_html = (REPO_ROOT / "pages" / "settings.html").read_text(encoding="utf-8")
        settings_js = (REPO_ROOT / "js" / "settings.js").read_text(encoding="utf-8")
        self.assertIn("grid-template-columns: repeat(5, minmax(0, 1fr))", css)
        self.assertIn(".destinations-table", css)
        self.assertIn("destinations-table", settings_html)
        self.assertIn('data-label="Stream Key"', settings_js)


if __name__ == "__main__":
    unittest.main()
