"""One-shot reminders for this Mac. The message is data, never an agent prompt."""
from contextlib import contextmanager, closing
from dataclasses import dataclass
from datetime import datetime, timedelta
import os
from pathlib import Path
import re
import sqlite3
import time


@dataclass(frozen=True)
class Reminder:
    due: float
    body: str
    german: bool
    id: int = 0
    native: bool = False

    @property
    def title(self):
        return "Ayra · Erinnerung" if self.german else "Ayra · Reminder"

    @property
    def when(self):
        return datetime.fromtimestamp(self.due).strftime("%d.%m. %H:%M")


_START = re.compile(
    r"^(?:hey[ ,]+)?(?:ayra[ ,]+)?(?:(?:please|bitte|can you|could you|kannst du)\s+)?"
    r"(?:(remind me)|erinnere? mich|mich erinnern)\b(?:\s+(?:bitte|please|daran))?[ ,]*", re.I)
_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "ein": 1, "eine": 1, "einer": 1, "einem": 1,
    "two": 2, "zwei": 2, "three": 3, "drei": 3, "four": 4, "vier": 4, "five": 5,
    "fünf": 5, "ten": 10, "zehn": 10, "fifteen": 15, "fünfzehn": 15,
    "twenty": 20, "zwanzig": 20, "thirty": 30, "dreißig": 30,
    "half an": .5, "half a": .5, "einer halben": .5, "einer viertel": .25,
}
_AMOUNT = (r"(\d{1,6}(?:[.,]\d+)?|(?:" + "|".join(sorted(_NUMBERS, key=len, reverse=True))
           + r")\b)\s*(seconds?|sekunden?|secs?|sek|s|minutes?|minuten?|mins?|m|hours?|hrs?|stunden?|std|h|days?|tag(?:e|en)?)\b")
_DELAY = re.compile(r"in\s+" + _AMOUNT, re.I)
_MORE = re.compile(r"\s+(?:(?:and|und)\s+)?" + _AMOUNT, re.I)
_CLOCK = re.compile(
    r"(?:(tomorrow|morgen|today|heute)\s+)?(?:at|um)\s+(\d{1,2})(?::(\d\d))?"
    r"\s*(am|pm|uhr)?\b", re.I)
_LIST = re.compile(r"(list (?:my )?reminders|show (?:my )?reminders|(?:zeige? )?(?:meine )?erinnerungen(?: anzeigen)?)[.!?]?", re.I)
_CANCEL = re.compile(r"(?:(cancel|delete) reminder|(?:lösche?|entferne) erinnerung)\s*#?(\d{1,15})[.!]?", re.I)


def _clock_time(match, now):
    day, hour, minute, suffix = match.groups()
    h, m = int(hour), int(minute or 0)
    if suffix and suffix.lower() in ("am", "pm"):
        if not 1 <= h <= 12:
            raise ValueError
        h = h % 12 + 12 * (suffix.lower() == "pm")
    local = datetime.fromtimestamp(now)
    target = local.replace(hour=h, minute=m, second=0, microsecond=0)
    if day and day.lower() in ("morgen", "tomorrow"):
        target += timedelta(days=1)
    elif target <= local:
        if day:
            raise ValueError
        target += timedelta(days=1)
    if datetime.fromtimestamp(target.timestamp()) != target:
        raise ValueError
    return target.timestamp()


def _seconds(match):
    amount, unit = (s.lower() for s in match.groups())
    value = _NUMBERS[amount] if amount in _NUMBERS else float(amount.replace(",", "."))
    if unit.startswith(("hour", "st", "h")):
        return value * 3600
    if unit.startswith(("d", "t")):
        return value * 86400
    return value * 60 if unit.startswith("m") else value


def parse(text, now):
    """Only direct requests. Never schedule an example in a quote or a file."""
    start = _START.match(text)
    if not start:
        return None
    german = not start[1]
    rest = text[start.end():].strip()
    match = _DELAY.match(rest) or _CLOCK.match(rest)
    if match:
        body = rest[match.end():]
    else:
        # "Remind me to call home in an hour"
        end = rest.rstrip(".?! ")
        match = next((m for pattern in (_DELAY, _CLOCK) for m in pattern.finditer(end)
                      if m.end() == len(end) and (not m.start() or end[m.start()-1].isspace())), None)
        if not match:
            if re.match(r"^(?:in|um|at|morgen|tomorrow|heute|today)\b", rest, re.I):
                raise ValueError
            return None
        body = end[:match.start()]
    if match.re is _DELAY:
        seconds = _seconds(match)
        if not match.start():
            extra = _MORE.match(body)
            half = re.match(r"\s+and a half\b", body, re.I)
            if extra:
                seconds += _seconds(extra)
                body = body[extra.end():]
            elif half and seconds == 3600:
                seconds += 1800
                body = body[half.end():]
        if not 1 <= seconds <= 366 * 86400:
            raise ValueError
        due = now + seconds
    else:
        due = _clock_time(match, now)
    body = re.sub(r"^(?:to|daran|dran|that)\b[ ,]*", "", body.lstrip(" ,:.").rstrip(), flags=re.I)
    if not body or len(body) > 2000:
        raise ValueError
    return Reminder(due, body, german)


class Reminders:
    """Claim each reminder once, including overdue items after sleep or restart."""

    def __init__(self, path=None, notifications=None):
        self.path = Path(path or os.getenv("AYRA_PET_REMINDERS") or
                         "~/.ayra/pet-reminders.sqlite3").expanduser()
        self.notifications = notifications
        self.next_due = 0.0

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS reminders ("
                       "id INTEGER PRIMARY KEY AUTOINCREMENT, due REAL NOT NULL, "
                       "body TEXT NOT NULL, de INTEGER NOT NULL, native INTEGER DEFAULT 0)")
            yield db

    @staticmethod
    def _read(db):
        return [Reminder(*row) for row in db.execute(
            "SELECT due,body,de,id,native FROM reminders ORDER BY due,id")]

    def _mark_native(self, identifier):
        with self._db() as db:
            return db.execute("UPDATE reminders SET native=1 WHERE id=?", (identifier,)).rowcount == 1

    def handle(self, text, now=None):
        now = time.time() if now is None else now
        start = _START.match(text)
        cancel = _CANCEL.fullmatch(text)
        listing = _LIST.fullmatch(text)
        if not (start or listing or cancel):
            return None
        de = bool(start and not start[1] or cancel and not cancel[1] or
                  listing and "erinnerungen" in text.lower())
        try:
            if listing:
                with self._db() as db:
                    items = self._read(db)
                return "\n".join(f"#{r.id} · {r.when}   {r.body}" for r in items) or (
                    "Keine Erinnerungen offen." if de else "No reminders pending.")
            if cancel:
                identifier = int(cancel[2])
                with self._db() as db:
                    if not db.execute("DELETE FROM reminders WHERE id=?", (identifier,)).rowcount:
                        return "Die finde ich nicht." if de else "I can’t find that reminder."
                self.next_due = 0
                if self.notifications:
                    try:
                        self.notifications.cancel(identifier)
                    except Exception:
                        return ("Lokale Erinnerung gelöscht. Die Mitteilung auf diesem Mac könnte noch erscheinen."
                                if de else "Local reminder cancelled. The alert on this Mac might still appear.")
                return "Erinnerung gelöscht." if de else "Reminder cancelled."
            request = parse(text, now)
            if request is None:
                return None
            with self._db() as db:
                identifier = db.execute("INSERT INTO reminders(due,body,de) VALUES (?,?,?)",
                                        (request.due, request.body, request.german)).lastrowid
            self.next_due = 0
            if self.notifications:
                try:
                    self.notifications.schedule(identifier, request, self._mark_native)
                except Exception:
                    pass  # The committed local timer still owns delivery.
            at = datetime.fromtimestamp(request.due)
            clock = at.strftime("%H:%M:%S" if request.due - now < 60 else "%H:%M")
            today = at.date() == datetime.fromtimestamp(now).date()
            if de:
                when = clock if today else at.strftime("am %d.%m. um ") + clock
                return f"Ich erinnere dich {'um ' if today else ''}{when} Uhr.  #{identifier}\n{request.body}"
            when = clock if today else at.strftime("%b %d, ") + clock
            return f"I’ll remind you {'at' if today else 'on'} {when}.  #{identifier}\n{request.body}"
        except ValueError:
            return ("Wann und woran soll ich dich erinnern?" if de else
                    "When should I remind you, and what about?")
        except (sqlite3.Error, OSError):
            return ("Ich konnte die Erinnerung nicht speichern." if de else
                    "I couldn’t save that reminder on this Mac.")

    def due(self, now):
        if now < self.next_due:
            return []
        if not self.path.exists():
            self.next_due = now + 60
            return []
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            items = self._read(db)
            due = [item for item in items if item.due <= now]
            if due:
                db.execute("DELETE FROM reminders WHERE due<=?", (now,))
        self.next_due = min([now + 60] + [item.due for item in items if item.due > now])
        return due
