"""Reusable GTK schedule editor. The host supplies status and persistence."""

import calendar
from datetime import date, time, timedelta
from gettext import gettext as _
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

from LeaptimeManager.scheduler import TimeChooserButton
from LeaptimeManager.schedule_rules import INTERVALS


class ScheduleEditor:
    def __init__(self):
        self.builder = Gtk.Builder()
        self.builder.add_from_file(str(Path(__file__).with_name("ui") / "schedule.ui"))
        self.widget = self.get("schedule")
        self.enabled = self.get("enabled")
        self.times = {}
        for key in ("once", "daily", "weekly", "monthly"):
            button = TimeChooserButton(time=(0, 0))
            self.get(key + "_time").add(button)
            self.times[key] = button
        for day in calendar.day_name:
            self.get("weekday").append_text(day)
        for key in (*INTERVALS, "specific", "retention"):
            self.get(key).connect("toggled", self.update)
        self.get("repeat").connect("changed", self.update)
        self.enabled.connect("notify::active", self.update)
        self.load({})

    def get(self, name):
        return self.builder.get_object(name)

    def update(self, *_args):
        active = self.enabled.get_active()
        self.get("options").set_visible(active)
        specific = self.get("specific").get_active()
        repeat = self.get("repeat").get_active_id()
        once = specific and repeat == "once"
        self.get("repeat_row").set_visible(specific)
        self.get("once_row").set_visible(once)
        self.get("retention").set_visible(not once)
        for key in INTERVALS:
            self.get(key + "_row").set_visible(not specific or repeat == key)
            self.get(key).set_visible(not specific)
            selected = specific or self.get(key).get_active()
            self.get(key + "_options").set_sensitive(selected)
            self.get(key + "_limits").set_sensitive(selected and self.get("retention").get_active())

    def load(self, settings):
        """Also accept existing frequency-only and retention-based schedules."""
        keep = settings.get("keep") or []
        rules = settings.get("rules")
        frequency = settings.get("frequency", "daily")
        if rules is None:
            rules = {key: {} for key, n in zip(INTERVALS, keep) if n} if keep else {frequency: {}}
        self.get("repeat").set_active_id(frequency if frequency in self.times else "daily")
        self.get(settings.get("mode", "intervals")).set_active(True)
        self.get("retention").set_active(bool(keep))
        for index, key in enumerate(INTERVALS):
            self.get(key).set_active(key in rules)
            count = keep[index] if index < len(keep) else 0
            self.get("keep_" + key).set_value(count or (24, 7, 4, 3, 1)[index])
        self.get("weekday").set_active(rules.get("weekly", {}).get("day", 0))
        self.get("monthday").set_value(rules.get("monthly", {}).get("day", 1))
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        day, clock = rules.get("once", tomorrow + "T09:00:00").split("T")
        self.get("date").set_text(day)
        for key, button in self.times.items():
            value = clock if key == "once" else rules.get(key, {}).get("time", "00:00:00")
            button.set_time(time.fromisoformat(value))
        self.get("details").set_expanded(False)
        self.update()

    def values(self):
        specific = self.get("specific").get_active()
        if specific:
            keys = [self.get("repeat").get_active_id()]
        else:
            keys = [key for key in INTERVALS if self.get(key).get_active()]
        if not keys:
            raise ValueError(_("Select at least one backup interval."))
        rules = {}
        for key in keys:
            if key == "once":
                try:
                    day = date.fromisoformat(self.get("date").get_text())
                except ValueError as error:
                    raise ValueError(_("Enter the date as YYYY-MM-DD.")) from error
                rules[key] = day.isoformat() + "T" + self.times[key].get_time().isoformat()
                continue
            rule = {}
            if key in self.times:
                rule["time"] = self.times[key].get_time().isoformat()
            if key == "weekly":
                rule["day"] = self.get("weekday").get_active()
            elif key == "monthly":
                rule["day"] = self.get("monthday").get_value_as_int()
            rules[key] = rule
        keep = None
        if "once" not in keys and self.get("retention").get_active():
            keep = [self.get("keep_" + key).get_value_as_int() if key in keys else 0
                    for key in INTERVALS]
        return dict(frequency=keys[0], rules=rules, keep=keep,
                    mode="specific" if specific else "intervals")
