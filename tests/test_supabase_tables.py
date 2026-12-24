import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestSupabaseStoudTables(unittest.TestCase):
    def test_sync_and_write_split_stoud_live_and_stoud_config(self):
        from settings import SettingsManager

        calls = []

        def fake_rest(self_mgr, method, path, body=None, headers=None):
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, payload))
            if method == "GET" and path.startswith("/stoud_live"):
                return [{
                    "id": "default",
                    "destinations": [{"id": "yt", "name": "YouTube Live", "rtmp_url": "rtmp://a.rtmp.youtube.com/live2", "stream_key": "yt-key", "enabled": True}],
                    "saved_videos": [{"id": "v1", "title": "Loop", "url": "https://example.com/v.mp4", "type": "direct"}],
                }]
            if method == "GET" and path.startswith("/stoud_config"):
                return [{
                    "id": "default",
                    "settings": {"quality": "copy", "budget_mode": True},
                    "schedules": [{"id": "s1", "name": "Show", "url": "https://example.com/v.mp4", "time": "2026-12-25T10:00", "status": "scheduled"}],
                    "playlists": [],
                    "queue": [],
                }]
            return None

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = os.path.join(tmpdir, "config.json")
            with patch.object(SettingsManager, "_supabase_rest_request", new=fake_rest):
                mgr = SettingsManager(
                    filepath=cfg,
                    supabase_url="https://example.supabase.co",
                    supabase_key="sb_secret_test",
                    supabase_enabled=True,
                )
                self.assertTrue(mgr.supabase_ready)
                full = mgr.get_config(include_secrets=True)
                self.assertEqual(full["settings"]["destinations"][0]["stream_key"], "yt-key")
                self.assertEqual(full["saved_videos"][0]["id"], "v1")
                self.assertEqual(full["schedules"][0]["id"], "s1")

                calls.clear()
                self.assertTrue(mgr.add_saved_video({"id": "v2", "title": "Clip 2", "url": "https://example.com/2.mp4", "type": "direct"}))
                post_paths = [path for method, path, _ in calls if method == "POST"]
                self.assertEqual(post_paths, ["/stoud_live?on_conflict=id", "/stoud_config?on_conflict=id"])
                live_body = calls[0][2]
                cfg_body = calls[1][2]
                self.assertEqual(len(live_body["saved_videos"]), 2)
                self.assertIn("destinations", live_body)
                self.assertNotIn("destinations", cfg_body["settings"])
                self.assertNotIn("google_oauth", cfg_body["settings"])
                self.assertEqual(len(cfg_body["schedules"]), 1)


if __name__ == "__main__":
    unittest.main()
