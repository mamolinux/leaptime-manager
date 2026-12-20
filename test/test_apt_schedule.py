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
