import pathlib
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class KeepAliveSelfPingTests(unittest.TestCase):
    def test_build_keepalive_url_targets_health_endpoint_for_bare_render_url(self):
        import runner
        self.assertEqual(
            runner.build_keepalive_url("https://stoud-7714.onrender.com", "", "10000"),
            "https://stoud-7714.onrender.com/api/health",
        )
        self.assertEqual(
            runner.build_keepalive_url("", "https://stoud-7714.onrender.com/", "10000"),
            "https://stoud-7714.onrender.com/api/health",
        )
        self.assertEqual(
            runner.build_keepalive_url("https://stoud-7714.onrender.com/custom-ping", "", "10000"),
            "https://stoud-7714.onrender.com/custom-ping",
        )
        self.assertEqual(
            runner.build_keepalive_url("", "", "5000"),
            "http://127.0.0.1:5000/api/health",
        )

    def test_api_health_exposes_keep_alive_status(self):
        import main
        client = main.app.test_client()
        resp = client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("keep_alive", data)
        self.assertIn("interval_seconds", data["keep_alive"])
        self.assertEqual(data["keep_alive"]["interval_seconds"], 300)


if __name__ == "__main__":
    unittest.main()
