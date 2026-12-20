"""Local calendar rules shared by backup editors and timer backends."""

from datetime import datetime, time, timedelta
from gettext import gettext as _

INTERVALS = ("hourly", "daily", "weekly", "monthly", "boot")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def calendar_events(rules):
    """Validate UI values and only emit canonical systemd calendar expressions."""
    if not rules or set(rules) - set(INTERVALS) - {"once"}:
        raise ValueError(_("Select at least one backup interval."))
    if "once" in rules:
        when = datetime.fromisoformat(rules["once"])
        if len(rules) != 1 or when.tzinfo or when <= datetime.now():
            raise ValueError(_("Choose a future date and time."))
        return [when.strftime("%Y-%m-%d %H:%M:%S")]
    events = []
    if "hourly" in rules:
        events.append("hourly")
    for key in ("daily", "weekly", "monthly"):
        if key not in rules:
            continue
        rule = rules[key]
        clock = time.fromisoformat(rule["time"]).strftime("%H:%M:%S")
        prefix = "*-*-*"
        if key == "weekly":
            if rule["day"] not in range(7):
                raise ValueError(_("Invalid weekday."))
            prefix = WEEKDAYS[rule["day"]] + " *-*-*"
        if key == "monthly":
            if rule["day"] not in range(1, 32):
                raise ValueError(_("Invalid day of month."))
            prefix = f"*-*-{rule['day']:02d}"
        events.append(f"{prefix} {clock}")
    return events


def latest_event(key, rule, now):
    """Find the most recent local occurrence, including missed calendar runs."""
    if key == "hourly":
        return now.replace(minute=0, second=0, microsecond=0)
    if key == "once":
        return datetime.fromisoformat(rule)
    when = datetime.combine(now.date(), time.fromisoformat(rule["time"]))
    if when > now:
        when -= timedelta(days=1)
    if key == "weekly":
        when -= timedelta(days=(when.weekday() - rule["day"]) % 7)
    elif key == "monthly":
        # Like systemd, skip months without the requested date.
        if rule["day"] not in range(1, 32):
            raise ValueError(_("Invalid day of month."))
        while when.day != rule["day"]:
            when -= timedelta(days=1)
    return when
