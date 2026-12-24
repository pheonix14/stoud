import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class BackupBaseFallbackTests(unittest.TestCase):
    def test_backupbase_is_tracked_has_public_url_and_no_secrets(self):
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertNotIn("backupbase.py", gitignore)

        backup_path = REPO_ROOT / "backupbase.py"
        self.assertTrue(backup_path.is_file(), "backupbase.py must exist in repo root")
        text = backup_path.read_text(encoding="utf-8")
        self.assertIn("https://tqokmuqqxypatwhmgzgx.supabase.co", text)
        self.assertNotIn("sb_secret_", text)
        self.assertNotIn("sbp_", text)
        self.assertNotIn("GOCSPX-", text)

        import backupbase
        self.assertEqual(backupbase.SUPABASE_URL, "https://tqokmuqqxypatwhmgzgx.supabase.co")
        self.assertEqual(backupbase.SUPABASE_PUBLISHABLE_KEY, "sb_publishable_0fnAT-XgDdYG8yMax3_rSw__ejXc1WX")
        self.assertEqual(backupbase.SUPABASE_KEY, "")

    def test_settings_uses_backupbase_url_when_env_missing_and_stays_disabled_without_key(self):
        from settings import SettingsManager

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = os.path.join(tmpdir, "config.json")
            env_clean = {k: v for k, v in os.environ.items() if k not in ("SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_ENABLED")}
            with patch.dict(os.environ, env_clean, clear=True):
                mgr = SettingsManager(filepath=cfg)
                self.assertEqual(mgr.supabase_url, "https://tqokmuqqxypatwhmgzgx.supabase.co")
                self.assertEqual(mgr.supabase_key, "")
                self.assertFalse(mgr.supabase_enabled)

            env_key_only = dict(env_clean, SUPABASE_KEY="sb_secret_unit_test_only")
            with patch.dict(os.environ, env_key_only, clear=True), \
                 patch.object(SettingsManager, "sync_from_supabase", return_value=False), \
                 patch.object(SettingsManager, "load_gcloud_from_supabase", return_value=False):
                mgr_key = SettingsManager(filepath=cfg)
                self.assertEqual(mgr_key.supabase_url, "https://tqokmuqqxypatwhmgzgx.supabase.co")
                self.assertTrue(mgr_key.supabase_enabled)

            env_override = dict(env_clean, SUPABASE_URL="https://override.supabase.co", SUPABASE_KEY="sb_secret_override")
            with patch.dict(os.environ, env_override, clear=True), \
                 patch.object(SettingsManager, "sync_from_supabase", return_value=False), \
                 patch.object(SettingsManager, "load_gcloud_from_supabase", return_value=False):
                mgr_ov = SettingsManager(filepath=cfg)
                self.assertEqual(mgr_ov.supabase_url, "https://override.supabase.co")
                self.assertTrue(mgr_ov.supabase_enabled)

    def test_release_version_is_3_9_2_everywhere(self):
        import main
        self.assertEqual(main.APP_VERSION, "3.9.2")
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# Stoud 3.9.2", readme)
        self.assertNotIn("3.9.1", readme)
        for page in ("index.html", "scheduled.html", "playlists.html", "saved.html", "settings.html"):
            html = (REPO_ROOT / "pages" / page).read_text(encoding="utf-8")
            self.assertIn("Stoud 3.9.2", html, f"Missing 3.9.2 in {page}")
            self.assertNotIn("3.9.1", html, f"Stale 3.9.1 in {page}")


if __name__ == "__main__":
    unittest.main()
