import json
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock
from unittest.mock import patch

import player
import runner
from settings import SettingsManager


class TestSettingsPersistence(unittest.TestCase):
    def test_runtime_stream_updates_do_not_write_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            manager = SettingsManager(str(config_path))

            self.assertTrue(manager.update_active_stream({"status": "streaming"}))

            self.assertFalse(config_path.exists())

    def test_public_config_redacts_keys_and_blank_updates_keep_server_values(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            manager = SettingsManager(str(config_path))
            with patch.object(manager, "_backup_to_github"):
                manager.update_settings({
                    "destinations": [{
                        "id": "youtube-main",
                        "name": "YouTube",
                        "rtmp_url": "rtmp://a.rtmp.youtube.com/live2",
                        "stream_key": "stream-secret",
                        "enabled": True,
                    }],
                    "github_backup": {
                        "enabled": True,
                        "repo": "owner/private-config",
                        "branch": "main",
                        "path": "config.json",
                        "token": "github-secret",
                    },
                })

            public_config = manager.get_config()
            self.assertEqual(public_config["settings"]["destinations"][0]["stream_key"], "")
            self.assertTrue(public_config["settings"]["destinations"][0]["stream_key_configured"])
            self.assertEqual(public_config["settings"]["github_backup"]["token"], "")
            self.assertTrue(public_config["settings"]["github_backup"]["token_configured"])

            with patch.object(manager, "_backup_to_github"):
                manager.update_settings({
                    "destinations": [{
                        "id": "youtube-main",
                        "name": "YouTube",
                        "rtmp_url": "rtmp://a.rtmp.youtube.com/live2",
                        "stream_key": "",
                        "enabled": True,
                    }],
                    "github_backup": {
                        "enabled": True,
                        "repo": "owner/private-config",
                        "branch": "main",
                        "path": "config.json",
                        "token": "",
                    },
                })
            stored = manager.get_config(include_secrets=True)
            self.assertEqual(stored["settings"]["destinations"][0]["stream_key"], "stream-secret")
            self.assertEqual(stored["settings"]["github_backup"]["token"], "github-secret")
            json.loads(config_path.read_text(encoding="utf-8"))

    def test_github_backup_does_not_upload_access_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SettingsManager(str(Path(directory) / "config.json"))
            self._assert_backup_redacts_secrets(manager)

    def _assert_backup_redacts_secrets(self, manager):
        manager.config["settings"]["github_backup"].update({
            "enabled": True,
            "repo": "owner/private-config",
            "branch": "main",
            "path": "config.json",
            "token": "github-secret",
        })
        manager.config["settings"]["destinations"] = [{
            "id": "youtube-main",
            "name": "YouTube",
            "rtmp_url": "rtmp://a.rtmp.youtube.com/live2",
            "stream_key": "stream-secret",
            "enabled": True,
        }]

        lookup_response = MagicMock()
        lookup_response.__enter__.return_value.read.return_value = b'{"sha":"abc123"}'
        put_response = MagicMock()
        put_response.__enter__.return_value = put_response
        with patch("settings.urllib.request.urlopen", side_effect=[lookup_response, put_response]) as urlopen:
            self.assertTrue(manager._backup_to_github())

        request_body = json.loads(urlopen.call_args_list[1].args[0].data.decode("utf-8"))
        backup = json.loads(base64.b64decode(request_body["content"]).decode("utf-8"))
        self.assertEqual(backup["settings"]["github_backup"]["token"], "")
        self.assertEqual(backup["settings"]["destinations"][0]["stream_key"], "")


class TestVideoSharding(unittest.TestCase):
    def setUp(self):
        self.original_queue = runner.current_queue
        runner.current_queue = []

    def tearDown(self):
        runner.current_queue = self.original_queue

    def test_known_duration_is_split_into_video_segments(self):
        with patch.object(player, "inspect_media", return_value={
            "duration": 3901,
            "filesize_gb": 4.2,
            "title": "Long video",
            "duration_formatted": "01:05:01",
        }):
            success, total = runner.add_sharded_to_queue(
                "https://drive.google.com/file/d/example/view",
                "Long video",
                shard_duration_minutes=30,
            )

        self.assertTrue(success)
        self.assertEqual(total, 3)
        self.assertEqual([item["start_offset"] for item in runner.current_queue], [0, 1800, 3600])
        self.assertEqual([item["duration"] for item in runner.current_queue], [1800, 1800, 301])
        self.assertTrue(all(item["is_shard"] for item in runner.current_queue))

    def test_large_file_without_confirmed_duration_is_rejected(self):
        with patch.object(player, "inspect_media", return_value={
            "duration": None,
            "filesize_gb": 50,
            "title": "Large video",
        }):
            success, total = runner.add_sharded_to_queue(
                "https://drive.google.com/file/d/example/view",
                "Large video",
                shard_duration_minutes=30,
            )

        self.assertFalse(success)
        self.assertEqual(total, 0)
        self.assertEqual(runner.current_queue, [])

    def test_segments_feed_a_single_continuous_rtmp_relay(self):
        destination = [{
            "rtmp_url": "rtmp://example.invalid/live",
            "stream_key": "key",
            "enabled": True,
        }]
        source_cmd = player.build_ffmpeg_cmd(
            "ffmpeg", "https://example.invalid/video.mp4", None, destination,
            start_offset=1800, duration=1800, pipe_output=True,
        )
        relay_cmd = player.build_rtmp_relay_cmd("ffmpeg", destination)

        self.assertLess(source_cmd.index("-ss"), source_cmd.index("-i"))
        self.assertIn("-t", source_cmd)
        self.assertIn("pipe:1", source_cmd)
        self.assertIn("rtmp://example.invalid/live/key", relay_cmd)

    def test_relay_can_be_closed_after_the_final_segment(self):
        class FakeRelay:
            pid = 123

            def __init__(self):
                self.stopped = False

            def poll(self):
                return 0 if self.stopped else None

            def terminate(self):
                self.stopped = True

            def wait(self, timeout=None):
                return 0

        relay = FakeRelay()
        with patch.object(player, "rtmp_relay_process", relay):
            self.assertTrue(player.stop_rtmp_relay())
        self.assertTrue(relay.stopped)


if __name__ == "__main__":
    unittest.main()
