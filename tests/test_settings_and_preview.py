import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class FakeRangeResponse:
    def __init__(self, chunks, status=206, headers=None):
        self._chunks = list(chunks)
        self.status = status
        self.headers = headers or {}
        self.closed = False

    def read(self, size=-1):
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def close(self):
        self.closed = True


class SettingsHintsAndPersistenceTests(unittest.TestCase):
    def test_config_exposes_secret_hints_and_supabase_env_flags_without_leaking_secrets(self):
        from settings import SettingsManager

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = os.path.join(tmpdir, "config.json")
            mgr = SettingsManager(
                filepath=cfg,
                supabase_url="https://example.supabase.co",
                supabase_key="",
                supabase_enabled=False,
            )
            mgr.update_settings({
                "destinations": [
                    {
                        "id": "yt",
                        "name": "YouTube Live",
                        "rtmp_url": "rtmp://a.rtmp.youtube.com/live2",
                        "stream_key": "abcd-1234-efgh-5678-WXYZ",
                        "enabled": True,
                    },
                    {
                        "id": "short",
                        "name": "Short Key",
                        "rtmp_url": "rtmp://example.com/live",
                        "stream_key": "123456",
                        "enabled": False,
                    },
                ],
                "github_backup": {
                    "enabled": False,
                    "repo": "owner/repo",
                    "branch": "main",
                    "path": "cfg.json",
                    "token": "ghp_supersecretTOKEN9",
                },
            })
            mgr.save_google_oauth_credentials("cid-123", "GOCSPX-secretValue1234", "")

            pub = mgr.get_config(include_secrets=False)
            dests = pub["settings"]["destinations"]
            self.assertEqual(dests[0]["stream_key"], "")
            self.assertTrue(dests[0]["stream_key_configured"])
            self.assertEqual(dests[0].get("stream_key_hint"), "••••WXYZ")
            self.assertEqual(dests[1].get("stream_key_hint"), "••••")
            self.assertEqual(pub["settings"]["github_backup"].get("token_hint"), "••••KEN9")
            self.assertEqual(pub["settings"]["google_oauth"].get("client_secret_hint"), "••••1234")
            status = pub["storage_status"]
            self.assertIs(status.get("supabase_url_set"), True)
            self.assertIs(status.get("supabase_key_set"), False)

    def test_save_google_oauth_credentials_preserves_existing_redirect_uri_and_refresh_token(self):
        from settings import SettingsManager

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = os.path.join(tmpdir, "config.json")
            mgr = SettingsManager(filepath=cfg, supabase_enabled=False)
            mgr.save_google_oauth_credentials(
                "cid-old",
                "sec-old-12345",
                "https://stoud-7714.onrender.com/api/auth/google/callback",
            )
            mgr.set_google_oauth("rt-keep-me", "owner@example.com")

            # UI sends only client_id and blank client_secret/redirect_uri
            mgr.save_google_oauth_credentials("cid-updated", "", "")
            creds = mgr.get_google_gcloud_credentials()
            self.assertEqual(creds["client_id"], "cid-updated")
            self.assertEqual(creds["client_secret"], "sec-old-12345")
            self.assertEqual(creds["redirect_uri"], "https://stoud-7714.onrender.com/api/auth/google/callback")
            self.assertEqual(mgr.get_google_oauth_refresh_token(), "rt-keep-me")

    def test_get_google_gcloud_credentials_reports_local_when_supabase_disabled(self):
        from settings import SettingsManager

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = os.path.join(tmpdir, "config.json")
            mgr = SettingsManager(filepath=cfg, supabase_enabled=False)
            mgr.save_google_oauth_credentials("cid-local", "sec-local-123", "")
            creds = mgr.get_google_gcloud_credentials()
            self.assertEqual(creds["source"], "local")

    def test_api_settings_returns_supabase_error_message_on_failure(self):
        import main

        client = main.app.test_client()
        prev_err = main.settings_mgr.supabase_last_error
        try:
            with patch.object(main.settings_mgr, "update_settings", return_value=False):
                main.settings_mgr.supabase_last_error = "Load the Supabase config before saving."
                resp = client.post("/api/settings", json={"quality": "copy"})
        finally:
            main.settings_mgr.supabase_last_error = prev_err

        self.assertEqual(resp.status_code, 500)
        data = resp.get_json()
        self.assertFalse(data["success"])
        self.assertIn("Supabase", data.get("error", ""))


class DrivePreviewProxyTests(unittest.TestCase):
    def test_drive_preview_endpoint_validates_file_id_and_proxies_range_with_oauth(self):
        import drive_source
        import main

        client = main.app.test_client()

        bad = client.get("/api/media/drive-preview/not..valid")
        self.assertEqual(bad.status_code, 400)

        fake_resp = FakeRangeResponse(
            [b"0123", b"4567"],
            status=206,
            headers={
                "Content-Type": "video/mp4",
                "Content-Range": "bytes 0-7/100",
                "Content-Length": "8",
                "Accept-Ranges": "bytes",
            },
        )
        with patch.object(drive_source, "open_file", return_value=fake_resp) as open_file:
            resp = client.get("/api/media/drive-preview/abc123_XYZ", headers={"Range": "bytes=0-7"})
            body = resp.get_data()

        self.assertEqual(resp.status_code, 206)
        self.assertEqual(body, b"01234567")
        self.assertEqual(resp.headers.get("Content-Range"), "bytes 0-7/100")
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertTrue(fake_resp.closed)
        open_file.assert_called_once_with(
            "https://drive.google.com/file/d/abc123_XYZ/view",
            "bytes=0-7",
        )

        with patch.object(drive_source, "open_file", side_effect=drive_source.DriveUnavailable("Rate limited", retry_after=45)):
            limited = client.get("/api/media/drive-preview/abc123_XYZ")
        self.assertEqual(limited.status_code, 503)
        self.assertEqual(limited.headers.get("Retry-After"), "45")


class VisibleInputsAndPreviewUITests(unittest.TestCase):
    def test_settings_ui_uses_visible_text_inputs_without_password_masking(self):
        settings_html = (REPO_ROOT / "pages" / "settings.html").read_text(encoding="utf-8")
        settings_js = (REPO_ROOT / "js" / "settings.js").read_text(encoding="utf-8")

        self.assertNotIn('type="password"', settings_html)
        self.assertNotIn('type="password"', settings_js)
        self.assertIn('data-lpignore="true"', settings_js)
        self.assertIn('data-lpignore="true"', settings_html)
        self.assertIn("stream_key_hint", settings_js)
        self.assertIn("client_secret_hint", settings_js)

    def test_dashboard_preview_uses_local_drive_proxy_instead_of_anonymous_iframe(self):
        dashboard_js = (REPO_ROOT / "js" / "dashboard.js").read_text(encoding="utf-8")
        self.assertNotIn("drive.google.com/file/d/${gdId}/preview", dashboard_js)
        self.assertIn("/api/media/drive-preview/", dashboard_js)
        self.assertIn("<video", dashboard_js)


if __name__ == "__main__":
    unittest.main()
