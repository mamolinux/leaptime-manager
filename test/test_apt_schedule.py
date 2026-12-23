"""Run with PYTHONPATH=src python3 -m unittest discover -s test."""

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from LeaptimeManager import apt_schedule


class ScheduleHistoryTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        with patch.dict("os.environ", XDG_CONFIG_HOME=directory.name, XDG_STATE_HOME=directory.name):
            self.schedule = apt_schedule.AptSchedule()
        systemctl = patch.object(apt_schedule, "systemctl", return_value="UnitFileState=enabled")
        systemctl.start()
        self.addCleanup(systemctl.stop)
        export = patch.object(apt_schedule, "export_packages")
        self.export = export.start()
        self.addCleanup(export.stop)
        self.schedule.configure(None, self.root, [0, 1, 1, 1])

    def export_on(self, month, day):
        with patch.object(apt_schedule, "datetime") as clock:
            clock.now.return_value = datetime(2026, month, day, 12).astimezone(timezone.utc)
            return self.schedule.run()

    def test_schedule_name_survives_frequency_changes(self):
        self.schedule.configure("weekly", self.root, name="Work laptop")
        self.schedule.configure("daily", self.root)
        self.assertEqual(self.schedule.settings()["name"], "Work laptop")
        self.schedule.configure("monthly", self.root, name="")
        self.assertNotIn("name", self.schedule.settings())

    def test_overlapping_periods_and_failed_run(self):
        monthly = self.export_on(2, 1)
        self.assertIsNone(self.export_on(2, 1))
        weekly = self.export_on(2, 2)
        daily = self.export_on(2, 3)
        self.assertEqual([r["tags"] for r in self.schedule.records()], ["DWM", "DW", "D"])
        self.export.side_effect = OSError("disk full")
        with self.assertRaises(OSError):
            self.export_on(3, 2)
        for path in (monthly, weekly, daily):
            self.assertTrue(path.exists())
        self.export.side_effect = None
        newest = self.export_on(3, 2)
        self.assertEqual(list(self.root.glob("*.list")), [newest])

    def test_destination_change_and_legacy_files(self):
        legacy = self.root / "apt-20250101T000000Z-12345678-packages.list"
        legacy.touch()
        self.schedule.configure("daily", self.root)
        regular = self.export_on(1, 1)
        self.schedule.configure(None, self.root, [0, 1, 0, 0])
        managed = self.export_on(2, 1)
        rows = self.schedule.visible_records(self.schedule.settings())
        self.assertEqual([row["tags"] for row in rows], ["D", "D", "?"])
        other = self.root / "other"
        other.mkdir()
        self.schedule.configure(None, other, [0, 1, 0, 0])
        self.export_on(2, 1)
        self.export_on(2, 2)
        self.assertTrue(managed.exists())
        self.schedule.configure(None, self.root, [0, 1, 0, 0])
        self.export_on(2, 3)
        self.assertFalse(managed.exists())
        self.assertTrue(legacy.exists())
        self.assertTrue(regular.exists())

    def test_boot_only_runs_once_per_boot(self):
        self.schedule.configure("boot", self.root)
        timer = self.schedule.timer.read_text()
        self.assertIn("OnBootSec=", timer)
        self.assertNotIn("OnCalendar=", timer)
        with patch.object(apt_schedule, "boot_id", return_value="first"):
            first = self.export_on(2, 1)
            self.assertIsNone(self.export_on(2, 2))
        with patch.object(apt_schedule, "boot_id", return_value="second"):
            self.export_on(2, 2)
        self.assertTrue(first.exists())
        self.assertEqual([r["tags"] for r in self.schedule.records()], ["B", "B"])

    def test_boot_and_daily_retention(self):
        self.schedule.configure(None, self.root, [0, 1, 0, 0, 1])
        timer = self.schedule.timer.read_text()
        self.assertIn("OnBootSec=", timer)
        self.assertIn("OnCalendar=daily", timer)
        with patch.object(apt_schedule, "boot_id", return_value="first"):
            combined = self.export_on(2, 1)
            self.assertEqual(self.schedule.records()[0]["tags"], "DB")
            self.export_on(2, 2)
            self.assertTrue(combined.exists())
        with patch.object(apt_schedule, "boot_id", return_value="second"):
            self.export_on(2, 2)
        self.assertFalse(combined.exists())
        self.assertEqual([r["tags"] for r in self.schedule.records()], ["D", "B"])
        self.schedule.configure(None, self.root, [0, 1, 0, 0])
        self.export_on(2, 3)
        self.assertEqual([r["tags"] for r in self.schedule.records()], ["D"])

    def run_at(self, local):
        with patch.object(apt_schedule, "datetime") as clock:
            clock.now.return_value = local.astimezone(timezone.utc)
            return self.schedule.run()

    def test_custom_times_and_overlapping_events_without_retention(self):
        rules = {"daily": {"time": "08:30:00"},
                 "weekly": {"day": 0, "time": "08:30:00"},
                 "monthly": {"day": 1, "time": "19:00:00"}}
        with patch.object(apt_schedule, "datetime") as clock:
            clock.now.return_value = datetime(2026, 6, 1, 7)
            self.schedule.configure("daily", self.root, rules=rules, mode="intervals")
        timer = self.schedule.timer.read_text()
        self.assertIn("OnCalendar=Mon *-*-* 08:30:00", timer)
        self.assertIn("OnCalendar=*-*-01 19:00:00", timer)
        self.assertIsNone(self.run_at(datetime(2026, 6, 1, 8)))
        first = self.run_at(datetime(2026, 6, 1, 8, 30))
        self.assertIsNone(self.run_at(datetime(2026, 6, 1, 9)))
        self.run_at(datetime(2026, 6, 1, 20))
        self.run_at(datetime(2026, 6, 2, 10))
        self.assertTrue(first.exists())
        self.assertEqual([r["tags"] for r in self.schedule.records()], ["DW", "M", "D"])

    def test_specific_time_with_retention(self):
        rules = {"daily": {"time": "17:00:00"}}
        with patch.object(apt_schedule, "datetime") as clock:
            clock.now.return_value = datetime(2026, 6, 1, 7)
            self.schedule.configure("daily", self.root, [0, 1, 0, 0, 0],
                                    rules=rules, mode="specific")
        first = self.run_at(datetime(2026, 6, 1, 17))
        self.run_at(datetime(2026, 6, 2, 17))
        self.assertFalse(first.exists())
        self.assertEqual(self.schedule.settings()["rules"], rules)

    def test_once_and_invalid_dates(self):
        with self.assertRaises(ValueError):
            self.schedule.configure("once", self.root, rules={"once": "2000-01-01T08:00:00"})
        self.schedule.configure("once", self.root, rules={"once": "2099-01-01T08:00:00"},
                                mode="specific")
        self.assertIsNone(self.run_at(datetime(2099, 1, 1, 7)))
        path = self.run_at(datetime(2099, 1, 1, 8))
        self.assertTrue(path.exists())
        self.assertTrue(self.schedule.status()["completed"])
        self.schedule.remove(str(path))
        self.assertIsNone(self.run_at(datetime(2099, 1, 2, 8)))
