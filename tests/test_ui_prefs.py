import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import config, theme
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

    def test_appstate_persists_theme(self):
        state = AppState(Settings(theme="graphite"))
        state.settings.max_upload_kbps = 42.0
        self.assertTrue(state.save_settings())
        from torrentguard.appstate import load_settings
        again = load_settings()
        self.assertEqual(again.theme, "graphite")
        self.assertEqual(again.max_upload_kbps, 42.0)


if __name__ == "__main__":
    unittest.main()
