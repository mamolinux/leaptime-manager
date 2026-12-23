"""GTK interaction tests. Run with a display or under Xvfb."""

from unittest import SkipTest, TestCase

try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk
except (ImportError, ValueError) as error:
    raise SkipTest("GTK 3 is unavailable") from error

if not Gtk.init_check()[0]:
    raise SkipTest("GTK requires a display")

from LeaptimeManager.schedule_editor import ScheduleEditor


class ScheduleEditorTests(TestCase):
    def setUp(self):
        self.editor = ScheduleEditor()
        self.addCleanup(self.editor.widget.destroy)
        self.get = self.editor.get

    def test_manual_and_independent_retention(self):
        self.assertFalse(self.get("options").get_visible())
        self.editor.enabled.set_active(True)
        self.assertTrue(self.get("options").get_visible())
        self.assertTrue(self.get("daily").is_sensitive())
        self.assertFalse(self.get("keep_daily").is_sensitive())
        self.get("weekly").set_active(True)
        self.assertIsNone(self.editor.values()["keep"])
        self.get("retention").set_active(True)
        self.assertTrue(self.get("keep_daily").is_sensitive())
        self.assertFalse(self.get("keep_boot").is_sensitive())
        self.assertEqual(self.editor.values()["keep"], [0, 7, 4, 0, 0])
        self.get("daily").set_active(False)
        self.get("weekly").set_active(False)
        with self.assertRaises(ValueError):
            self.editor.values()

    def test_specific_time_round_trip(self):
        self.get("specific").set_active(True)
        self.get("repeat").set_active_id("weekly")
        self.get("weekday").set_active(6)
        self.editor.times["weekly"].set_time((17, 30))
        values = self.editor.values()
        self.assertEqual(values["rules"], {"weekly": {"day": 6, "time": "17:30:00"}})
        self.editor.load({})
        self.editor.load(values)
        self.assertEqual(self.editor.values(), values)
        self.get("repeat").set_active_id("once")
        self.assertFalse(self.get("retention").get_visible())
        self.get("date").set_text("invalid")
        with self.assertRaises(ValueError):
            self.editor.values()

    def test_legacy_retention(self):
        self.editor.load({"frequency": "daily", "keep": [0, 5, 3, 2]})
        values = self.editor.values()
        self.assertEqual(values["keep"], [0, 5, 3, 2, 0])
        self.assertEqual(set(values["rules"]), {"daily", "weekly", "monthly"})
