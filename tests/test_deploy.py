import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_health(proc: subprocess.Popen, port: int, timeout_s: float = 15.0) -> dict:
    """Poll /api/health until the server responds or the process exits."""
    import json

    deadline = time.monotonic() + timeout_s
    url = f"http://127.0.0.1:{port}/api/health"
    last_err = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stdout, stderr = proc.communicate(timeout=2)
            raise AssertionError(
                f"Server exited prematurely with code {proc.returncode}.\n"
                f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
            )
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError) as exc:
            last_err = exc
        time.sleep(0.15)
    raise AssertionError(f"Server did not become healthy within {timeout_s}s: {last_err}")


class TestDockerDeployAndServer(unittest.TestCase):
    def test_main_entrypoint_survives_werkzeug_run_main_without_server_fd(self):
        """Running main.py with WERKZEUG_RUN_MAIN=true and no WERKZEUG_SERVER_FD must not raise KeyError."""
        port = _find_free_port()
        env = os.environ.copy()
        env["PORT"] = str(port)
        env["WERKZEUG_RUN_MAIN"] = "true"
        env.pop("WERKZEUG_SERVER_FD", None)

        with subprocess.Popen(
            [sys.executable, "main.py"],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as proc:
            try:
                payload = _wait_for_health(proc, port)
                self.assertEqual(payload.get("status"), "healthy")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)

    def test_docker_and_render_configs_avoid_werkzeug_run_main_trap(self):
        """Dockerfile and render.yaml must not inject WERKZEUG_RUN_MAIN and must run Gunicorn properly."""
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        render_yaml = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
        dockerignore_path = REPO_ROOT / ".dockerignore"

        self.assertNotIn("WERKZEUG_RUN_MAIN", dockerfile)
        self.assertNotIn("WERKZEUG_RUN_MAIN", render_yaml)
        self.assertIn("ca-certificates", dockerfile)
        self.assertIn("exec gunicorn", dockerfile)
        self.assertIn("0.0.0.0:${PORT:-5000}", dockerfile)
        self.assertIn("--workers 1", dockerfile)
        self.assertIn("main:app", dockerfile)
        self.assertIn("ENV SUPABASE_ENABLED=true", dockerfile)
        self.assertNotIn("sb_secret_", dockerfile)
        self.assertNotIn("sbp_", dockerfile)

        self.assertTrue(dockerignore_path.exists(), ".dockerignore must exist to exclude Windows binaries and caches")
        dockerignore = dockerignore_path.read_text(encoding="utf-8")
        for pattern in ("ffmpeg.exe", "ffprobe.exe", ".git", "logs/", "uploads/"):
            self.assertIn(pattern, dockerignore)

    def test_supabase_auto_enables_from_runtime_env_without_dotenv(self):
        import tempfile
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from settings import SettingsManager

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = os.path.join(tmpdir, "config.json")
            env_auto = {
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_KEY": "sb_secret_test",
            }
            with patch.dict(os.environ, env_auto, clear=False), patch.object(SettingsManager, "sync_from_supabase", return_value=False):
                os.environ.pop("SUPABASE_ENABLED", None)
                mgr = SettingsManager(filepath=cfg)
                self.assertTrue(mgr.supabase_enabled)

            env_off = {
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_KEY": "sb_secret_test",
                "SUPABASE_ENABLED": "false",
            }
            with patch.dict(os.environ, env_off, clear=False):
                mgr_off = SettingsManager(filepath=cfg)
                self.assertFalse(mgr_off.supabase_enabled)

    def test_youtube_playlist_start_stream_sets_keep_rtmp_alive(self):
        """Starting a multi-item YouTube playlist must not raise NameError on final_queue."""
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        import main

        playlist_items = [
            {"title": "Track 1", "url": "https://youtube.com/watch?v=vid1", "type": "youtube"},
            {"title": "Track 2", "url": "https://youtube.com/watch?v=vid2", "type": "youtube"},
        ]
        captured = {}

        def fake_start_stream(url, dests, quality, **kwargs):
            captured["url"] = url
            captured["kwargs"] = kwargs
            return {"title": "Track 1", "start_time": 123.0}

        client = main.app.test_client()
        prev_queue = list(main.runner.current_queue)
        try:
            with (
                patch.object(main.player, "extract_playlist_items", return_value=list(playlist_items)),
                patch.object(main.player, "start_stream", side_effect=fake_start_stream),
                patch.object(main.settings_mgr, "update_active_stream", return_value=True),
            ):
                resp = client.post(
                    "/api/stream/start",
                    json={
                        "url": "https://www.youtube.com/playlist?list=PLtest123",
                        "rtmp_url": "rtmp://a.rtmp.youtube.com/live2/test-key",
                    },
                )
        finally:
            main.runner.current_queue = prev_queue
            main.runner.active_schedule_id = None

        data = resp.get_json()
        self.assertEqual(resp.status_code, 200, msg=f"Unexpected error: {data}")
        self.assertTrue(data.get("success"))
        self.assertEqual(captured["url"], "https://youtube.com/watch?v=vid1")
        self.assertTrue(captured["kwargs"].get("keep_rtmp_alive"))


if __name__ == "__main__":
    unittest.main()
