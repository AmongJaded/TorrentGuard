import unittest

from torrentguard.ui_layout import (center_geometry, clamp_geometry,
                                    dialog_geometry, fit_window,
                                    parse_geometry)


class TestUILayout(unittest.TestCase):
    def test_fit_uses_screen_minus_margins(self):
        self.assertEqual(fit_window(1200, 820, 1280, 800,
                                    margin_height=60), (1200, 740))
        self.assertEqual(fit_window(1200, 820, 1280, 800), (1200, 690))

    def test_fit_larger_screen_keeps_desired(self):
        self.assertEqual(fit_window(1200, 820, 1920, 1080),
                         (1200, 820))

    def test_fit_small_screen_enforces_usable_minimum(self):
        width, height = fit_window(1200, 820, 800, 600)
        self.assertLessEqual(width, 800 - 48)
        self.assertLessEqual(height, 600 - 110)
        self.assertGreaterEqual(width, 800 - 48)
        self.assertGreaterEqual(height, 490)

    def test_center_stays_inside_screen(self):
        geometry = center_geometry(1200, 740, 1280, 800)
        width, height, x, y = parse_geometry(geometry)
        self.assertEqual((width, height), (1200, 740))
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + width, 1280)
        self.assertLessEqual(y + height, 800)

    def test_saved_geometry_is_clamped(self):
        saved = "1400x900+900+500"
        geometry = clamp_geometry(saved, 1280, 800, margin_height=60)
        width, height, x, y = parse_geometry(geometry)
        self.assertLessEqual(width, 1232)
        self.assertLessEqual(height, 740)
        self.assertLessEqual(x + width, 1280)
        self.assertLessEqual(y + height, 800)

    def test_bad_geometry_is_rejected(self):
        self.assertIsNone(clamp_geometry("", 1280, 800))
        self.assertIsNone(clamp_geometry("wide", 1280, 800))
        self.assertIsNone(parse_geometry("1200x800"))

    def test_dialog_fits_and_centers_on_parent(self):
        geometry = dialog_geometry(1200, 740, 40, 6, 980, 620, 1024, 768)
        width, height, x, y = parse_geometry(geometry)
        self.assertLessEqual(width, 1024 - 64)
        self.assertLessEqual(height, 768 - 120)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + width, 1024)
        self.assertLessEqual(y + height, 768)


if __name__ == "__main__":
    unittest.main()
