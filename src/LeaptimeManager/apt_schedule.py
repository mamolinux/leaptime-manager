"""Per-user scheduling for headless APT package exports."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from gettext import gettext as _
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile
from uuid import uuid4

from LeaptimeManager.schedule_rules import INTERVALS, calendar_events, latest_event


FREQUENCIES = {
    "hourly": _("Hourly"),
    "daily": _("Daily"),
    "weekly": _("Weekly"),
    "monthly": _("Monthly"),
    "boot": _("On boot"),
}
TAGS = "HDWMB"
UNIT = "leaptime-manager-apt-backup"
TIMER = UNIT + ".timer"
SERVICE = UNIT + ".service"
SETTINGS_PREFIX = "# leaptime-manager "


PROFILE_ID = "apt_backup"
EXPORT_NAME = re.compile(r"apt-([0-9]{8}T[0-9]{6}Z)-[0-9a-f]{8}-packages[.]list")


def policy_text(settings):
    if "rules" in settings:
        rules = settings["rules"]
        if "once" in rules:
            return _("Once at %s") % rules["once"]
        labels = []
        for index, key in enumerate(INTERVALS):
            if key in rules:
                label = FREQUENCIES[key]
                if "keep" in settings:
                    label += f" × {settings['keep'][index]}"
                labels.append(label)
        return ", ".join(labels)
    if "keep" not in settings:
        return FREQUENCIES[settings["frequency"]]
    return " ".join(f"{tag}{count}" for tag, count in zip(TAGS, settings["keep"]))


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


def periods(now):
    local = now.astimezone()
    return [local.strftime(fmt) for fmt in ("%Y%m%d%H%z", "%Y%m%d", "%G-W%V", "%Y%m")]


def file_identity(path):
    stat = path.lstat()
    return [stat.st_dev, stat.st_ino, stat.st_mtime_ns]


def matches_export(record):
    try:
        return file_identity(Path(record["path"])) == record["identity"]
    except FileNotFoundError:
        return False


def due_tags(records, destination, current, keep):
    due = {tag for tag, count in zip(TAGS, keep) if count}
    for record in reversed(records):
        if Path(record["path"]).parent != destination or "periods" not in record:
            continue
        if matches_export(record):
            for tag, start, last in zip(TAGS, current, record["periods"]):
                if start == last and tag in record["tags"]:
                    due.discard(tag)
        if not due:
            break
    return "".join(tag for tag in TAGS if tag in due)


def export_packages(path, mode="x"):
    import apt_pkg
    from LeaptimeManager.appBackup_backend import AppBackup_backend

    try:
        apt_pkg.init()
        packages = AppBackup_backend.backup_pkg_list(apt_pkg.Cache(None))
        AppBackup_backend.write_package_list(path, packages, mode=mode)
    except apt_pkg.Error as error:
        raise ValueError(str(error)) from error


def atomic_write(path, content):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(content)
            output.close()
            temporary.replace(path)
        finally:
            if temporary.exists():
                temporary.unlink()


def systemctl(*arguments):
    command = ["systemctl", "--user", *arguments]
    try:
        return subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", check=True, timeout=15,
            env=dict(os.environ, LC_ALL="C", SYSTEMD_COLORS="0"),
        ).stdout.strip()
    except subprocess.CalledProcessError as error:
        raise RuntimeError(error.stderr.strip() or _("Could not manage the APT backup timer.")) from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(_("The systemd user manager did not respond.")) from error


def systemd_argument(value):
    # Quote whitespace, C escapes and systemd specifiers.
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"' + escaped.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t") + '"'


class AptSchedule:
    def __init__(self):
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        self.config_home = config
        self.state_home = state
        self.timer = config / "systemd/user" / TIMER
        self.service = self.timer.with_name(SERVICE)
        self.state = state / UNIT
        self.history = self.state / "history.json"
        self.result = self.state / "last-run.json"

    @contextmanager
    def locked(self):
        self.state.mkdir(parents=True, exist_ok=True)
        with (self.state / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def settings(self):
        try:
            with self.timer.open(encoding="utf-8") as source:
                header = source.readline()
        except FileNotFoundError:
            return None
        if not header.startswith(SETTINGS_PREFIX):
            raise ValueError(_("The APT backup timer is missing its schedule settings."))
        return json.loads(header[len(SETTINGS_PREFIX):])

    def timer_status(self):
        values = systemctl("show", "-p", "ActiveState", "-p", "UnitFileState",
                           "-p", "NextElapseUSecRealtime", TIMER)
        return dict(line.split("=", 1) for line in values.splitlines() if "=" in line)

    def status(self):
        settings = self.settings()
        timer = self.timer_status() if settings else {}
        try:
            last = json.loads(self.result.read_text(encoding="utf-8"))
        except FileNotFoundError:
            last = None
        next_run = timer.get("NextElapseUSecRealtime") if timer.get("ActiveState") == "active" else None
        completed = bool(settings and last and "once" in settings.get("rules", {})
                         and last.get("once") == settings["saved"])
        return {
            "settings": settings,
            "completed": completed,
            "enabled": not completed and timer.get("UnitFileState") == "enabled",
            "next_run": next_run if next_run not in (None, "", "n/a") else None,
            "last": last,
        }

    def records(self):
        try:
            return json.loads(self.history.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []

    def visible_records(self, settings):
        records = {}
        for record in self.records():
            path = Path(record["path"])
            if matches_export(record):
                records[path] = record
        # Older versions only recorded the most recent result.
        if settings:
            for path in Path(settings["destination"]).glob("apt-*-packages.list"):
                match = EXPORT_NAME.fullmatch(path.name)
                if match and path not in records and path.is_file() and not path.is_symlink():
                    try:
                        created = datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
                    except ValueError:
                        continue
                    records[path] = dict(profile=PROFILE_ID, path=str(path), tags="?",
                                         time=created.replace(tzinfo=timezone.utc).timestamp())
        return sorted(records.values(), key=lambda row: row["time"], reverse=True)

    def remove(self, path):
        with self.locked():
            records = self.records()
            Path(path).unlink()
            atomic_write(self.history, json.dumps([r for r in records if r["path"] != path]))

    def prune(self, records, settings):
        remaining = dict(zip(TAGS, settings["keep"]))
        expired = set()
        for record in reversed(records):
            path = Path(record["path"])
            if not record.get("managed") or str(path.parent) != settings["destination"]:
                continue
            try:
                if file_identity(path) != record["identity"]:
                    continue
                protected = False
                for tag in record["tags"]:
                    if remaining.get(tag, 0) > 0:
                        remaining[tag] -= 1
                        protected = True
                if protected:
                    continue
                path.unlink()
            except FileNotFoundError:
                pass
            expired.add(record["path"])
        if expired:
            atomic_write(self.history, json.dumps([r for r in records if r["path"] not in expired]))

    def configure(self, frequency, destination, keep=None, *, name=None, rules=None, mode=None):
        if rules is not None:
            events = calendar_events(rules)
            frequency = next(key for key in (*INTERVALS, "once") if key in rules)
            if keep is not None and (len(keep) != 5 or any(
                bool(count) != (key in rules) for key, count in zip(INTERVALS, keep)
            )):
                raise ValueError(_("Set a retention count for each selected interval."))
        if keep is not None:
            if len(keep) not in (4, 5) or any(n < 0 for n in keep) or not any(keep):
                raise ValueError(_("Use four or five non-negative counts with at least one enabled period."))
            frequency = next(key for key, count in zip(FREQUENCIES, keep) if count)
        if rules is None and frequency not in FREQUENCIES:
            raise ValueError(_("Unknown backup frequency."))
        destination = Path(destination).expanduser().resolve(strict=True)
        if not destination.is_dir() or not os.access(destination, os.W_OK | os.X_OK):
            raise ValueError(_("Choose a writable backup directory."))

        # Keep the same interpreter and launcher when the timer fires.
        command = [sys.executable, os.path.abspath(sys.argv[0]), "apt", "schedule", "run"]
        exec_start = " ".join(systemd_argument(part) for part in command)
        config = {"frequency": frequency, "destination": str(destination)}
        if keep is not None:
            config["keep"] = keep
        triggers = ""
        if rules is not None:
            config.update(rules=rules, mode=mode or "intervals", saved=datetime.now().timestamp())
            triggers = "".join(f"OnCalendar={event}\n" for event in events)
            if events:
                triggers += "Persistent=true\nAccuracySec=1s\n"
        elif frequency != "boot":
            triggers = f"OnCalendar={frequency}\nPersistent=true\n"
        if (rules and "boot" in rules) or frequency == "boot" or (keep and len(keep) == 5 and keep[4]):
            triggers += "OnBootSec=1min\n"
        timer_content = (
            "[Unit]\nDescription=Scheduled LeapTime Manager APT backup\n"
            f"\n[Timer]\n{triggers}"
            "\n[Install]\nWantedBy=timers.target\n"
        )
        service_content = (
            "[Unit]\nDescription=Export APT package list with LeapTime Manager\n"
            "\n[Service]\nType=oneshot\n"
            f"Environment={systemd_argument(f'XDG_CONFIG_HOME={self.config_home}')}\n"
            f"Environment={systemd_argument(f'XDG_STATE_HOME={self.state_home}')}\n"
            f"ExecStart=:{exec_start}\n"
        )
        with self.locked():
            self.timer.parent.mkdir(parents=True, exist_ok=True)
            old = self.settings()
            if name is None and old:
                name = old.get("name")
            if name:
                config["name"] = name
            config["created"] = old.get("created") if old else datetime.now(timezone.utc).timestamp()
            timer_content = SETTINGS_PREFIX + json.dumps(config) + "\n" + timer_content
            if old:
                previous = self.timer_status()
            else:
                systemctl("show", "-p", "Version")
                previous = {}
            files = {path: path.read_text(encoding="utf-8") if path.exists() else None
                     for path in (self.service, self.timer)}
            try:
                atomic_write(self.service, service_content)
                atomic_write(self.timer, timer_content)
                systemctl("enable", TIMER)
                systemctl("restart", TIMER)
            except (OSError, RuntimeError) as error:
                try:
                    if previous.get("UnitFileState") != "enabled":
                        systemctl("disable", "--now", TIMER)
                    for path, content in files.items():
                        if content is not None:
                            atomic_write(path, content)
                        elif path.exists():
                            path.unlink()
                    systemctl("daemon-reload")
                    if previous.get("ActiveState") == "active":
                        systemctl("restart", TIMER)
                except (OSError, RuntimeError) as rollback_error:
                    raise RuntimeError(f"{error}\n{rollback_error}") from error
                raise

    def disable(self):
        with self.locked():
            if self.settings():
                systemctl("disable", "--now", TIMER)

    def run(self):
        with self.locked():
            settings = self.settings()
            if not settings or self.timer_status().get("UnitFileState") != "enabled":
                return None
            now = datetime.now(timezone.utc)
            destination = Path(settings["destination"])
            filename = f"apt-{now:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}-packages.list"
            path = destination / filename
            timestamp = now.astimezone().isoformat(timespec="seconds")
            records = self.records()
            record = dict(profile=PROFILE_ID, time=now.timestamp(), path=str(path), tags=settings["frequency"][0].upper())
            keep = settings.get("keep")
            if "rules" in settings:
                rules = settings["rules"]
                local = now.astimezone().replace(tzinfo=None)
                if "once" in rules:
                    if latest_event("once", rules["once"], local) > local:
                        return None
                    if self.status()["completed"] or any(r.get("once") == settings["saved"] for r in records):
                        return None
                    record.update(tags="1", once=settings["saved"])
                else:
                    # A timer may wake for several periods at once. Never tag
                    # an interval before its chosen time, even on a boot run.
                    current = []
                    due = []
                    for key in INTERVALS:
                        if key not in rules:
                            current.append(None)
                            due.append(False)
                        elif key == "boot":
                            current.append(boot_id())
                            due.append(True)
                        else:
                            event = latest_event(key, rules[key], local)
                            current.append(event.isoformat())
                            due.append(event.timestamp() >= settings["saved"])
                    tags = due_tags(records, destination, current, due)
                    if not tags:
                        return None
                    record.update(tags=tags, periods=current, managed=bool(keep))
            elif keep or settings["frequency"] == "boot":
                counts = keep or [0, 0, 0, 0, 1]
                current = periods(now)
                if len(counts) == 5 and counts[4]:
                    current.append(boot_id())
                tags = due_tags(records, destination, current, counts)
                if not tags:
                    return None
                record.update(tags=tags, periods=current, managed=bool(keep))
            try:
                with NamedTemporaryFile(dir=destination, prefix=".apt-", delete=False) as output:
                    temporary = Path(output.name)
                try:
                    export_packages(temporary, mode="w")
                    # Publish metadata first so a crash after linking cannot lose the tags.
                    record["identity"] = file_identity(temporary)
                    atomic_write(self.history, json.dumps(records + [record]))
                    try:
                        os.link(temporary, path)
                    except OSError:
                        atomic_write(self.history, json.dumps(records))
                        raise
                finally:
                    temporary.unlink()
            except (ImportError, OSError, EOFError, ValueError) as error:
                atomic_write(self.result, json.dumps({"time": timestamp, "error": str(error)}))
                raise
            result = {"time": timestamp, "path": str(path)}
            if "once" in record:
                result["once"] = record["once"]
            atomic_write(self.result, json.dumps(result))
            if "keep" in settings:
                self.prune(records + [record], settings)
            return path


def describe_status(status):
    """Return localized lines shared by the terminal and GTK frontends."""
    settings = status["settings"]
    state = _("Enabled") if status["enabled"] else _("Disabled")
    if status.get("completed"):
        state = _("Completed")
    yield _("Schedule: %s") % state
    if settings:
        if "keep" in settings:
            yield _("Retention: %s") % policy_text(settings)
        else:
            yield _("Frequency: %s") % policy_text(settings)
        yield _("Destination: %s") % settings["destination"]
    next_run = status["next_run"]
    if settings and status["enabled"]:
        keep = settings.get("keep", [])
        if settings["frequency"] == "boot":
            next_run = _("On boot")
        elif next_run and ("boot" in settings.get("rules", {}) or (len(keep) == 5 and keep[4])):
            next_run = _("%s or on boot") % next_run
    yield _("Next run: %s") % (next_run or _("None scheduled"))
    last = status["last"]
    if last is None:
        yield _("Last run: No export attempted yet")
    elif "error" in last:
        yield _("Last run: %(time)s — Failed: %(error)s") % last
    else:
        yield _("Last run: %(time)s — Exported %(path)s") % last
