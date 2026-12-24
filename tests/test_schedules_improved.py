import datetime
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class ScheduleImprovementsTests(unittest.TestCase):
    def test_parse_schedule_time_handles_utc_iso_and_legacy_naive(self):
        import runner

        utc_dt = runner.parse_schedule_time("2026-12-25T04:30:00.000Z")
        self.assertEqual(utc_dt.tzinfo, datetime.timezone.utc)
        self.assertEqual((utc_dt.year, utc_dt.month, utc_dt.day, utc_dt.hour, utc_dt.minute), (2026, 12, 25, 4, 30))

        offset_dt = runner.parse_schedule_time("2026-12-25T10:00:00+05:30")
        self.assertEqual(offset_dt.tzinfo, datetime.timezone.utc)
        self.assertEqual((offset_dt.hour, offset_dt.minute), (4, 30))

        legacy_dt = runner.parse_schedule_time("2026-12-25T10:00")
        self.assertEqual(legacy_dt.tzinfo, datetime.timezone.utc)
        self.assertEqual((legacy_dt.hour, legacy_dt.minute), (10, 0))

    def test_advance_repeating_schedule_rolls_daily_and_weekly(self):
        import runner

        daily = {"id": "s1", "time": "2026-12-25T04:30:00Z", "repeat": "daily", "status": "running"}
        next_daily = runner.next_schedule_run(daily)
        self.assertEqual(next_daily["status"], "scheduled")
        self.assertEqual(next_daily["time"], "2026-12-26T04:30:00Z")

        weekly = {"id": "s2", "time": "2026-12-25T04:30:00Z", "repeat": "weekly", "status": "running"}
        next_weekly = runner.next_schedule_run(weekly)
        self.assertEqual(next_weekly["status"], "scheduled")
        self.assertEqual(next_weekly["time"], "2027-01-01T04:30:00Z")

        once = {"id": "s3", "time": "2026-12-25T04:30:00Z", "repeat": "once", "status": "running"}
        self.assertIsNone(runner.next_schedule_run(once))

    def test_schedule_crud_update_and_repeat_validation(self):
        import main

        client = main.app.test_client()
        orig_schedules = list(main.settings_mgr.config.get("schedules", []))
        try:
            with patch.object(main.settings_mgr, "save", return_value=True):
                created = client.post("/api/schedules", json={
                    "name": "Morning Stream",
                    "url": "https://drive.google.com/file/d/abc123/view",
                    "time": "2026-12-25T04:30:00.000Z",
                    "repeat": "daily",
                })
                self.assertEqual(created.status_code, 200)
                sched = created.get_json()["schedule"]
                self.assertEqual(sched["repeat"], "daily")

                bad_repeat = client.post("/api/schedules", json={
                    "name": "Bad",
                    "url": "https://example.com/v.mp4",
                    "time": "2026-12-25T04:30:00.000Z",
                    "repeat": "yearly",
                })
                self.assertEqual(bad_repeat.status_code, 400)

                updated = client.put(f"/api/schedules/{sched['id']}", json={
                    "name": "Evening Stream",
                    "repeat": "weekly",
                    "status": "scheduled",
                })
                self.assertEqual(updated.status_code, 200)
                up_sched = updated.get_json()["schedule"]
                self.assertEqual(up_sched["name"], "Evening Stream")
                self.assertEqual(up_sched["repeat"], "weekly")
                self.assertEqual(up_sched["status"], "scheduled")
        finally:
            main.settings_mgr.config["schedules"] = orig_schedules

    def test_run_schedule_now_expands_playlist_and_persists_queue(self):
        import main

        client = main.app.test_client()
        orig_queue = list(main.runner.current_queue)
        orig_schedules = list(main.settings_mgr.config.get("schedules", []))
        orig_playlists = list(main.settings_mgr.config.get("playlists", []))
        try:
            main.settings_mgr.config["playlists"] = [{
                "id": "pl-1",
                "name": "Night Mix",
                "items": [
                    {"title": "Part 1", "url": "https://drive.google.com/file/d/p1/view"},
                    {"title": "Part 2", "url": "https://drive.google.com/file/d/p2/view"},
                ],
            }]
            main.settings_mgr.config["schedules"] = [{
                "id": "sch-1",
                "name": "Playlist Show",
                "url": "playlist:pl-1",
                "time": "2026-12-25T04:30:00Z",
                "repeat": "once",
                "status": "scheduled",
            }]
            with (
                patch.object(main.player, "active_process", None),
                patch.object(main.settings_mgr, "save", return_value=True),
                patch.object(main.runner, "persist_runtime_state") as persist_mock,
            ):
                resp = client.post("/api/schedules/sch-1/run")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual([i["title"] for i in main.runner.current_queue], ["Part 1", "Part 2"])
            persist_mock.assert_called_once()
        finally:
            main.runner.current_queue = orig_queue
            main.runner.active_schedule_id = None
            main.settings_mgr.config["schedules"] = orig_schedules
            main.settings_mgr.config["playlists"] = orig_playlists

    def test_readme_includes_direct_google_cloud_console_links(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for url in (
            "https://console.cloud.google.com/projectcreate",
            "https://console.cloud.google.com/apis/library/drive.googleapis.com",
            "https://console.cloud.google.com/auth/audience",
            "https://console.cloud.google.com/auth/clients",
            "https://dashboard.render.com",
        ):
            self.assertIn(url, readme)

    def test_scheduled_ui_escapes_html_and_supports_repeat_and_edit(self):
        html = (REPO_ROOT / "pages" / "scheduled.html").read_text(encoding="utf-8")
        js = (REPO_ROOT / "js" / "scheduled.js").read_text(encoding="utf-8")
        self.assertIn("sched-repeat", html)
        self.assertIn("responsive-table", html)
        self.assertIn("escapeHtml", js)
        self.assertIn("toISOString", js)
        self.assertIn("editSchedule", js)


if __name__ == "__main__":
    unittest.main()
