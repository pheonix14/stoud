import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestGoogleOAuthAndDriveAuth(unittest.TestCase):
    def test_oauth_state_is_single_use_and_auth_url_requests_drive_readonly(self):
        import google_oauth

        with patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "cid-123", "GOOGLE_CLIENT_SECRET": "sec-456"}, clear=False):
            self.assertTrue(google_oauth.is_configured())
            state = google_oauth.create_state()
            auth_url = google_oauth.build_auth_url("https://stoud.onrender.com/api/auth/google/callback", state)
            self.assertIn("client_id=cid-123", auth_url)
            self.assertIn("drive.readonly", auth_url)
            self.assertIn("access_type=offline", auth_url)
            self.assertTrue(google_oauth.consume_state(state))
            self.assertFalse(google_oauth.consume_state(state))

    def test_settings_redacts_and_preserves_google_oauth_refresh_token(self):
        from settings import SettingsManager

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = os.path.join(tmpdir, "config.json")
            mgr = SettingsManager(filepath=cfg, supabase_enabled=False)
            self.assertTrue(mgr.set_google_oauth("rt-secret-999", "user@example.com"))

            pub = mgr.get_config(include_secrets=False)
            oauth = pub["settings"]["google_oauth"]
            self.assertTrue(oauth["connected"])
            self.assertEqual(oauth["refresh_token"], "")
            self.assertEqual(oauth["email"], "user@example.com")

            # Unrelated update with blank google_oauth must keep stored refresh token
            mgr.update_settings({"quality": "transcode", "google_oauth": {"refresh_token": "", "email": ""}})
            self.assertEqual(mgr.get_google_oauth_refresh_token(), "rt-secret-999")

            mgr.clear_google_oauth()
            self.assertEqual(mgr.get_google_oauth_refresh_token(), "")
            self.assertFalse(mgr.get_config(include_secrets=False)["settings"]["google_oauth"]["connected"])

    def test_drive_source_uses_bearer_token_when_oauth_connected(self):
        import drive_source

        fake_resp = MagicMock()
        fake_resp.status = 206
        fake_resp.headers = {"Content-Type": "video/mp4", "Content-Range": "bytes 0-10/100"}
        captured = {}

        def fake_urlopen(req, timeout=25):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            captured["range"] = req.get_header("Range")
            return fake_resp

        prev_provider = drive_source._auth_provider
        try:
            drive_source.set_auth_provider(lambda: "ya29.test-token")
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                drive_source.open_file("https://drive.google.com/file/d/abc123_XYZ/view", "bytes=0-10")
            self.assertIn("https://www.googleapis.com/drive/v3/files/abc123_XYZ", captured["url"])
            self.assertIn("alt=media", captured["url"])
            self.assertEqual(captured["auth"], "Bearer ya29.test-token")
            self.assertEqual(captured["range"], "bytes=0-10")

            # Without token, falls back to public drive.usercontent.google.com
            drive_source.set_auth_provider(None)
            captured.clear()
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                drive_source.open_file("https://drive.google.com/file/d/abc123_XYZ/view", "bytes=0-10")
            self.assertIn("drive.usercontent.google.com/download", captured["url"])
            self.assertIsNone(captured["auth"])
        finally:
            drive_source.set_auth_provider(prev_provider)

    def test_oauth_endpoints_status_start_callback_and_disconnect(self):
        import google_oauth
        import main

        client = main.app.test_client()
        with patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": ""}, clear=False):
            r = client.get("/api/auth/google/start")
            self.assertEqual(r.status_code, 400)
            st = client.get("/api/auth/google/status").get_json()
            self.assertFalse(st["configured"])

        with (
            patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "sec"}, clear=False),
            patch.object(main.settings_mgr, "set_google_oauth", return_value=True) as save_mock,
            patch.object(main.settings_mgr, "clear_google_oauth", return_value=True) as clear_mock,
            patch.object(google_oauth, "exchange_code_for_tokens", return_value={"refresh_token": "rt-1", "access_token": "at-1"}),
            patch.object(google_oauth, "fetch_user_email", return_value="streamer@example.com"),
        ):
            r_start = client.get("/api/auth/google/start")
            self.assertEqual(r_start.status_code, 302)
            self.assertIn("accounts.google.com/o/oauth2/v2/auth", r_start.headers["Location"])

            # Invalid CSRF state rejected
            r_bad = client.get("/api/auth/google/callback?code=abc&state=wrong")
            self.assertEqual(r_bad.status_code, 302)
            self.assertIn("reason=invalid_state", r_bad.headers["Location"])

            # Valid state exchanges code and stores refresh token
            valid_state = google_oauth.create_state()
            r_ok = client.get(f"/api/auth/google/callback?code=valid-code&state={valid_state}")
            self.assertEqual(r_ok.status_code, 302)
            self.assertIn("google_oauth=connected", r_ok.headers["Location"])
            save_mock.assert_called_once_with("rt-1", "streamer@example.com")

            r_disc = client.post("/api/auth/google/disconnect")
            self.assertEqual(r_disc.status_code, 200)
            self.assertTrue(r_disc.get_json()["success"])
            clear_mock.assert_called_once()

    def test_google_oauth_falls_back_to_stoud_gcloud_provider_and_credentials_endpoint(self):
        import google_oauth
        import main

        prev = google_oauth._credentials_provider
        try:
            google_oauth.set_credentials_provider(lambda: {
                "client_id": "table-cid.apps.googleusercontent.com",
                "client_secret": "table-secret",
                "redirect_uri": "https://stoud.onrender.com/api/auth/google/callback",
                "source": "stoud_gcloud",
            })
            with patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": "", "GOOGLE_REDIRECT_URI": ""}, clear=False):
                self.assertTrue(google_oauth.is_configured())
                self.assertEqual(google_oauth.get_client_id(), "table-cid.apps.googleusercontent.com")
                self.assertEqual(google_oauth.get_credentials_source(), "stoud_gcloud")
                self.assertEqual(
                    google_oauth.resolve_redirect_uri("http://127.0.0.1:5000/"),
                    "https://stoud.onrender.com/api/auth/google/callback",
                )
        finally:
            google_oauth.set_credentials_provider(prev)

        client = main.app.test_client()
        with patch.object(main.settings_mgr, "save_google_oauth_credentials", return_value=True) as save_creds:
            resp = client.post("/api/auth/google/credentials", json={
                "client_id": "cid-from-ui",
                "client_secret": "sec-from-ui",
            })
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.get_json()["success"])
            save_creds.assert_called_once_with("cid-from-ui", "sec-from-ui", "")


if __name__ == "__main__":
    unittest.main()
