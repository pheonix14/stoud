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


class SupabaseCrashResumeTests(unittest.TestCase):
    def test_sync_loads_active_stream_and_queue_and_save_preserves_them(self):
        from settings import SettingsManager

        calls = []

        def fake_rest(self_mgr, method, path, body=None, headers=None):
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, payload))
            if method == "GET" and path.startswith("/stoud_live"):
                return [{
                    "id": "default",
                    "destinations": [{"id": "yt", "name": "YouTube Live", "rtmp_url": "rtmp://a.rtmp.youtube.com/live2", "stream_key": "yt-k", "enabled": True}],
                    "saved_videos": [],
                    "active_stream": {
                        "status": "streaming",
                        "current_video": {"title": "Live Show", "url": "https://drive.google.com/file/d/abc123/view"},
                        "start_time": 1700000000.0,
                    },
                }]
            if method == "GET" and path.startswith("/stoud_config"):
                return [{
                    "id": "default",
                    "settings": {"quality": "copy", "budget_mode": True},
                    "schedules": [],
                    "playlists": [],
                    "queue": [{"title": "Next Up", "url": "https://drive.google.com/file/d/def456/view", "type": "gdrive"}],
                    "active_stream": {
                        "status": "streaming",
                        "current_video": {"title": "Live Show", "url": "https://drive.google.com/file/d/abc123/view"},
                        "start_time": 1700000000.0,
                    },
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
                resume_stream, resume_queue = mgr.get_resume_snapshot()
                self.assertEqual(resume_stream["status"], "streaming")
                self.assertEqual(resume_stream["current_video"]["title"], "Live Show")
                self.assertEqual(len(resume_queue), 1)
                self.assertEqual(resume_queue[0]["title"], "Next Up")

                calls.clear()
                self.assertTrue(mgr.update_settings({"quality": "copy"}))
                live_post = next(p for m, path, p in calls if m == "POST" and path.startswith("/stoud_live"))
                cfg_post = next(p for m, path, p in calls if m == "POST" and path.startswith("/stoud_config"))
                self.assertEqual(live_post["active_stream"]["status"], "streaming")
                self.assertEqual(len(cfg_post["queue"]), 1)

    def test_persist_runtime_state_writes_active_stream_and_queue_to_supabase(self):
        from settings import SettingsManager

        calls = []

        def fake_rest(self_mgr, method, path, body=None, headers=None):
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, payload))
            if method == "GET" and path.startswith("/stoud_live"):
                return [{"id": "default", "destinations": [], "saved_videos": [], "active_stream": {"status": "idle"}}]
            if method == "GET" and path.startswith("/stoud_config"):
                return [{"id": "default", "settings": {}, "schedules": [], "playlists": [], "queue": [], "active_stream": {"status": "idle"}}]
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
                calls.clear()
                ok = mgr.persist_runtime_state(
                    active_stream={
                        "status": "streaming",
                        "current_video": {"title": "Boss Fight", "url": "https://drive.google.com/file/d/boss123/view"},
                        "start_time": 12345.0,
                    },
                    queue=[{"title": "Part 2", "url": "https://drive.google.com/file/d/part2/view"}],
                )
                self.assertTrue(ok)
                live_post = next(p for m, path, p in calls if m == "POST" and path.startswith("/stoud_live"))
                cfg_post = next(p for m, path, p in calls if m == "POST" and path.startswith("/stoud_config"))
                self.assertEqual(live_post["active_stream"]["current_video"]["title"], "Boss Fight")
                self.assertEqual(cfg_post["queue"][0]["title"], "Part 2")

    def test_runner_restore_state_requeues_interrupted_stream_and_saved_queue(self):
        import runner

        orig_queue = list(runner.current_queue)
        try:
            runner.current_queue = []
            with patch.object(
                runner.settings_mgr,
                "get_resume_snapshot",
                return_value=(
                    {
                        "status": "streaming",
                        "current_video": {"title": "Interrupted Stream", "url": "https://drive.google.com/file/d/int123/view"},
                    },
                    [{"title": "Queued Next", "url": "https://drive.google.com/file/d/nxt456/view", "type": "gdrive"}],
                ),
            ):
                restored = runner.restore_runtime_state()
            self.assertTrue(restored)
            self.assertEqual(len(runner.current_queue), 2)
            self.assertEqual(runner.current_queue[0]["title"], "Interrupted Stream")
            self.assertEqual(runner.current_queue[1]["title"], "Queued Next")
        finally:
            runner.current_queue = orig_queue


if __name__ == "__main__":
    unittest.main()
