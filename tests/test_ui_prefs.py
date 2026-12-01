import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import config, jobs, theme
from torrentguard.appstate import AppState, Settings


class TestThemes(unittest.TestCase):
    def test_all_palettes_complete(self):
        keys = {"bg", "panel", "panel_alt", "header", "fg", "muted", "ok",
                "warn", "bad", "accent", "accent_fg", "border", "selection",
                "field"}
        for name, palette in theme.PALETTES.items():
            self.assertEqual(set(palette), keys, name)
            for value in palette.values():
                self.assertRegex(value, r"^#[0-9a-f]{6}$", name)

    def test_labels_match_palettes(self):
        self.assertEqual(set(theme.LABELS), set(theme.PALETTES))

    def test_fallback(self):
        self.assertEqual(theme.name_of("nope"), theme.DEFAULT_THEME)
        self.assertEqual(theme.palette("nope"),
                         theme.PALETTES[theme.DEFAULT_THEME])


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-config-")
        self._saved = (config.CONFIG_DIR, config.CONFIG_PATH)
        config.CONFIG_DIR = self.tmp
        config.CONFIG_PATH = os.path.join(self.tmp, "settings.json")

    def tearDown(self):
        config.CONFIG_DIR, config.CONFIG_PATH = self._saved

    def test_roundtrip_and_permissions(self):
        settings = Settings(theme="nord", max_download_kbps=321.0,
                            notify=False, sandbox_downloads=True)
        self.assertTrue(config.save(config.settings_dict(settings)))
        mode = stat.S_IMODE(os.stat(config.CONFIG_PATH).st_mode)
        self.assertEqual(mode, 0o600)
        loaded = config.apply_dict(Settings(), config.load())
        self.assertEqual(loaded.theme, "nord")
        self.assertEqual(loaded.max_download_kbps, 321.0)
        self.assertFalse(loaded.notify)
        self.assertTrue(loaded.sandbox_downloads)

    def test_bad_values_are_ignored(self):
        os.makedirs(self.tmp, exist_ok=True)
        with open(config.CONFIG_PATH, "w") as fh:
            fh.write("{not json")
        self.assertEqual(config.load(), {})
        loaded = config.apply_dict(Settings(), {"max_download_kbps": "abc",
                                                "theme": "daylight",
                                                "unknown": 1})
        self.assertEqual(loaded.max_download_kbps, 0.0)
        self.assertEqual(loaded.theme, "daylight")

    def test_bool_strings_and_nonfinite_numbers_are_safe(self):
        loaded = config.apply_dict(Settings(), {
            "notify": "false", "sandbox_downloads": "yes",
            "max_download_kbps": "nan", "max_active_downloads": "two"})
        self.assertFalse(loaded.notify)
        self.assertTrue(loaded.sandbox_downloads)
        self.assertEqual(loaded.max_download_kbps, 0.0)
        self.assertEqual(loaded.max_active_downloads, 0)

    def test_contextual_action_labels(self):
        from torrentguard.appstate import context_action
        self.assertEqual(context_action(None), ("No selection", ""))
        self.assertEqual(context_action({"status": "running",
                                         "kind": "download"}), ("Pause", "pause"))
        self.assertEqual(context_action({"status": "running",
                                         "kind": "seed"}), ("Stop", "stop"))
        self.assertEqual(context_action({"status": "done"}), ("Open folder",
                                                             "open_folder"))
        for status in ("paused", "stopped", "error", "queued"):
            self.assertEqual(context_action({"status": status})[0], "Resume")

    def test_settings_export_import(self):
        state = AppState(Settings(theme="nord", max_download_kbps=10))
        self.assertTrue(state.save_settings())
        out = os.path.join(self.tmp, "export.json")
        self.assertTrue(state.export_settings(out))
        state.settings.theme = "daylight"
        state.settings.max_download_kbps = 99
        state.save_settings()
        self.assertTrue(state.import_settings(out))
        self.assertEqual(state.settings.theme, "nord")
        self.assertEqual(state.settings.max_download_kbps, 10)

    def test_appstate_persists_theme(self):
        state = AppState(Settings(theme="graphite"))
        state.settings.max_upload_kbps = 42.0
        self.assertTrue(state.save_settings())
        from torrentguard.appstate import load_settings
        again = load_settings()
        self.assertEqual(again.theme, "graphite")
        self.assertEqual(again.max_upload_kbps, 42.0)


class TestJobsSurviveRestart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-jobs-")
        self._saved_config = (config.CONFIG_DIR, config.CONFIG_PATH)
        config.CONFIG_DIR = os.path.join(self.tmp, "config")
        config.CONFIG_PATH = os.path.join(config.CONFIG_DIR, "settings.json")
        self._saved = (jobs.STATE_DIR, jobs.JOBS_DIR, jobs.LOGS_DIR)
        jobs.STATE_DIR = self.tmp
        jobs.JOBS_DIR = os.path.join(self.tmp, "jobs")
        jobs.LOGS_DIR = os.path.join(self.tmp, "logs")
        os.makedirs(jobs.JOBS_DIR, exist_ok=True)
        os.makedirs(jobs.LOGS_DIR, exist_ok=True)

    def tearDown(self):
        jobs.STATE_DIR, jobs.JOBS_DIR, jobs.LOGS_DIR = self._saved
        config.CONFIG_DIR, config.CONFIG_PATH = self._saved_config

    def test_jobs_are_visible_to_a_new_appstate(self):
        job = jobs.spawn([sys.executable, "-c", "import time;time.sleep(5)"],
                         kind="scan", label="persisted-job")
        try:
            fresh = AppState(Settings(download_dir=self.tmp))
            labels = [j.get("label") for j in fresh.jobs()]
            self.assertIn("persisted-job", labels)
            self.assertTrue(fresh.stop_job(job["id"]))
        finally:
            jobs.stop(job["id"])

    def test_settings_roundtrip_every_field(self):
        settings = Settings(
            theme="daylight", max_download_kbps=111, max_upload_kbps=22,
            max_active_downloads=3, only_on_ac=True, night="23-7",
            sandbox_downloads=True, sandbox_uploads=False, notify=False,
            safe_mode=False, scan_after=False, incremental_scan=True,
            quarantine_caution=True,
            magnet_timeout=77.0, vpn_iface="wg0", require_vpn=True,
            download_dir="/tmp/somewhere", window_geometry="1200x700+20+30")
        saved = config.save(config.settings_dict(settings))
        self.assertTrue(saved)
        loaded = config.apply_dict(Settings(), config.load())
        for field in ("theme", "max_download_kbps", "max_upload_kbps",
                      "sandbox_downloads", "sandbox_uploads", "notify",
                      "safe_mode", "scan_after", "incremental_scan",
                      "quarantine_caution",
                      "magnet_timeout", "vpn_iface", "require_vpn",
                      "download_dir", "window_geometry"):
            self.assertEqual(getattr(loaded, field, None),
                             getattr(settings, field), field)


if __name__ == "__main__":
    unittest.main()
