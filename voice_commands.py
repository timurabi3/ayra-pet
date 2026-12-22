"""Local voice commands: instant offline app matching from partial speech.

Matches spoken open/launch verbs plus installed macOS application names in
microseconds so apps launch immediately while remaining speech routes to chat.

* Supports English, German, and Turkish phrasing patterns.
* Disambiguates overlapping names by waiting for the next word when an app name
  is a prefix of another installed app (e.g. "Visual Studio" vs "Visual Studio Code").
"""
from __future__ import annotations

import plistlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

# A word is letters/digits; a soft hyphen inside a word (Apple ships
# "System­einstellungen") belongs to the word and is dropped when folding.
_WORD = re.compile(r"[\w­]+")
_CLAUSE_BREAK = re.compile(r"[.!?;]")
_SOFT_HYPHEN = "­"

# Verbs are sequences of folded words.
_LEAD_VERBS = frozenset({
    ("open",), ("launch",), ("start",), ("run",), ("pull", "up"), ("bring", "up"),
    ("fire", "up"), ("switch", "to"),
    ("öffne",), ("öffnen",), ("öffnet",), ("oeffne",), ("oeffnen",), ("offne",),
    ("starte",), ("starten",), ("startet",),
    ("wechsel", "zu"), ("wechsle", "zu"), ("wechsele", "zu"),
    ("aç",), ("ac",), ("başlat",), ("baslat",),
    ("otwórz",), ("otworz",), ("uruchom",), ("włącz",), ("wlacz",),
})
# de-DE transcribes an English "open" as "Oben"; only at a sentence start.
_LEAD_VERBS_AT_START = frozenset({("oben",)})
_TRAIL_VERBS = frozenset({
    ("öffnen",), ("oeffnen",), ("starten",), ("aufmachen",),
    ("aç",), ("ac",), ("açın",), ("acin",), ("açar", "mısın"), ("acar", "misin"),
    ("açabilir", "misin"), ("acabilir", "misin"), ("başlat",), ("baslat",),
})
# "mach Chrome auf": the split verb counts only with a form of "machen" before.
_SPLIT_PARTICLE = ("auf",)
_MAKE = frozenset({"mach", "mache", "machst", "macht"})

_LEAD_FILLER = frozenset({
    "my", "the", "up", "please", "app", "application", "for", "me",
    "bitte", "mal", "mir", "mein", "meine", "meinen", "meinem", "das", "den", "die",
    "der", "dem", "doch", "schnell", "kurz", "einmal", "eben", "uns",
    "benim", "hemen", "şu", "su", "bir", "lütfen", "lutfen",
})
_TRAIL_FILLER = frozenset({
    "bitte", "mal", "doch", "schnell", "kurz", "einmal", "eben", "app", "programm",
    "for", "me", "für", "mich", "uns", "lütfen", "lutfen", "hemen",
    # The Turkish accusative ending an apostrophe splits off: Chrome'u, Notlar'ı.
    "u", "ü", "i", "ı", "yu", "yü", "yi", "yı", "nu", "nü", "ni", "nı",
    "uygulamasını", "uygulamasini",
})
# Allowed before a sentence-initial "Oben": a wake name or a politeness word.
_PREAMBLE = frozenset({"ayra", "hey", "hi", "ok", "okay", "bitte", "please"})
# A negation or question word within three words before the verb.
_GUARDS = frozenset({
    "not", "never", "don", "didn", "doesn", "won", "shouldn", "why", "how",
    "should", "shall", "did",
    "nicht", "nie", "niemals", "kein", "keine", "warum", "wieso", "weshalb", "wie",
    "soll", "sollte", "sollen", "hast", "habe",
    "neden", "niye", "nasıl", "nasil",
})
_GUARD_WINDOW = 3
_MAX_LEAD_GAP = 3
_MAX_TRAIL_GAP = 2
_MAX_NAME_WORDS = 5

# What joins a second request onto the command, and words that are no request.
_CONNECTORS = frozenset({"and", "then", "und", "dann", "danach", "ve", "sonra"})
_NOISE = frozenset({"uh", "um", "uhm", "äh", "ähm", "hm", "hmm", "please", "bitte",
                    "lütfen", "lutfen", "so", "also", "ok", "okay",
                    # the tail of the app's own name: "open the notes app and …"
                    "app", "application", "programm", "anwendung"})
# Real words needed for a second request: after a connector, and without one
# (the German recognizer drops an English "and": "Open Chrome Search for …").
_REST_AFTER_CONNECTOR = 2
_REST_WITHOUT_CONNECTOR = 3

_VENDORS = frozenset({"google", "microsoft", "adobe", "apple", "mozilla"})
# Words too generic to be an app's only name.
_TOO_GENERIC = frozenset({"app", "apps", "application", "the", "my", "new", "tab",
                          "window", "file", "files", "folder", "open", "start"})
# Names people say that no bundle carries.
_SPOKEN_NAMES = {
    "com.apple.systempreferences": ("Settings", "Einstellungen", "Ayarlar"),
    "com.microsoft.VSCode": ("VS Code", "VSCode"),
}
_LANGUAGE_FOLDERS = {"de": ("de", "de_DE", "German"), "tr": ("tr", "tr_TR", "Turkish"),
                     "pl": ("pl", "pl_PL", "Polish"),
                     "en": ("en", "en_US", "en_GB", "English", "Base")}
_NAME_KEYS = ("CFBundleDisplayName", "CFBundleName")
_STRINGS_ENTRY = re.compile(
    r'"(CFBundleDisplayName|CFBundleName)"\s*=\s*"((?:[^"\\]|\\.)*)"\s*;')


def _fold(word):
    return unicodedata.normalize("NFKC", word.replace(_SOFT_HYPHEN, "")).casefold()


def _words(text):
    """[(folded word, start, end)] over the original text, offsets preserved."""
    return [(_fold(match.group()), match.start(), match.end())
            for match in _WORD.finditer(str(text or ""))]


@dataclass(frozen=True)
class App:
    """One installed application and every name it may be spoken by."""

    display: str
    bundle_id: str
    path: str = ""
    names: tuple = ()


@dataclass(frozen=True)
class Command:
    """An open request found in an utterance.

    ``heard`` is the app name as it was spoken; ``end`` is the character offset
    in the utterance where the command's own words stop, so ``remainder`` can
    find what was asked next.
    """

    app: App
    heard: str
    end: int


def _alias_words(name):
    """The folded word tuples an app name may be spoken as."""
    words = tuple(_fold(word) for word in _WORD.findall(str(name or "")))
    words = tuple(word for word in words if word)
    if not words:
        return set()
    found = {words}
    stripped = words
    while stripped and stripped[0] in _VENDORS:
        stripped = stripped[1:]
        if stripped:
            found.add(stripped)
    for base in list(found):
        trimmed = list(base)
        while len(trimmed) > 1 and trimmed[-1].isdigit():
            trimmed.pop()
        found.add(tuple(trimmed))
    return {alias for alias in found
            if len("".join(alias)) >= 3 and not (len(alias) == 1 and alias[0] in _TOO_GENERIC)}


class AppCatalog:
    """Every installed app, indexed by every name it may be spoken by."""

    def __init__(self, apps):
        self.apps = tuple(apps)
        owners = {}              # spoken key -> {bundle id: App}
        exact = {}               # spoken key -> bundle ids whose display name it is
        grows = {}               # word prefix of a longer name -> bundle ids
        for app in self.apps:
            names = (app.display, *app.names, *_SPOKEN_NAMES.get(app.bundle_id, ()))
            full_display = tuple(_fold(word) for word in _WORD.findall(app.display))
            for alias in set().union(*(_alias_words(name) for name in names)):
                for key in {" ".join(alias), "".join(alias)}:
                    owners.setdefault(key, {})[app.bundle_id] = app
                    if alias == full_display:
                        exact.setdefault(key, set()).add(app.bundle_id)
                for size in range(1, len(alias)):
                    grows.setdefault(" ".join(alias[:size]), set()).add(app.bundle_id)
        self._index = {}
        for key, apps_by_id in owners.items():
            if len(apps_by_id) == 1:
                self._index[key] = next(iter(apps_by_id.values()))
                continue
            # A name two apps share opens neither — unless it is exactly one
            # app's full display name ("Visual Studio" vs "Visual Studio Code").
            full = exact.get(key, set()) & set(apps_by_id)
            if len(full) == 1:
                self._index[key] = apps_by_id[next(iter(full))]
        self._grows = grows

    @classmethod
    def from_inventory(cls, inventory, read_names=None):
        """Build from ``{display name: (bundle id, bundle path)}``."""
        read_names = read_names or bundle_names
        apps = []
        for display, (bundle_id, path) in dict(inventory or {}).items():
            try:
                names = tuple(read_names(path)) if path else ()
            except Exception:
                names = ()           # an unreadable bundle keeps its display name
            apps.append(App(str(display), str(bundle_id), str(path or ""), names))
        return cls(apps)

    def __len__(self):
        return len(self.apps)

    def name_at(self, words, start):
        """The longest app name starting at ``words[start]``: (App, length) or None."""
        for size in range(min(_MAX_NAME_WORDS, len(words) - start), 0, -1):
            span = [word for word, _s, _e in words[start:start + size]]
            for key in (" ".join(span), "".join(span)):
                app = self._index.get(key)
                if app is not None:
                    return app, size
        return None

    def may_grow_into_another_app(self, words, start, size, app):
        """True when these words also begin a longer name of a DIFFERENT app."""
        key = " ".join(word for word, _s, _e in words[start:start + size])
        return bool(self._grows.get(key, set()) - {app.bundle_id})

    def contextual_strings(self, limit=100):
        """App names to hand the recognizer as vocabulary, most-spoken first."""
        def rank(app):
            path = app.path or ""
            if "/Utilities/" in path:
                return 2
            return 1 if path.startswith("/System/") else 0

        ordered = sorted(self.apps, key=rank)
        values, seen = [], set()
        for pass_names in (lambda app: (app.display,), lambda app: app.names):
            for app in ordered:
                for name in pass_names(app):
                    value = str(name or "").replace(_SOFT_HYPHEN, "").strip()
                    folded = value.casefold()
                    if not value or folded in seen:
                        continue
                    seen.add(folded)
                    values.append(value)
                    if len(values) >= limit:
                        return values
        return values


def _clause_break(text, words, left, right):
    """Whether a sentence ends between ``words[left]`` and ``words[right]``."""
    return bool(_CLAUSE_BREAK.search(text[words[left][2]:words[right][1]]))


def _guarded(text, words, before):
    """A negation or question word within the window before ``words[before]``."""
    index = before - 1
    while index >= 0 and before - index <= _GUARD_WINDOW:
        if _clause_break(text, words, index, index + 1):
            return False
        if words[index][0] in _GUARDS:
            return True
        index -= 1
    return False


def _sentence_start(text, words, index):
    """True when only a preamble precedes ``words[index]`` in its sentence."""
    probe = index - 1
    while probe >= 0 and not _clause_break(text, words, probe, probe + 1):
        if words[probe][0] not in _PREAMBLE:
            return False
        probe -= 1
    return True


def _leading_verb(text, words, name_start):
    """End offset of an open-verb before the name, or None."""
    for gap in range(0, _MAX_LEAD_GAP + 1):
        verb_end = name_start - gap
        if verb_end <= 0:
            break
        if any(word not in _LEAD_FILLER for word, _s, _e in words[verb_end:name_start]):
            break
        # No sentence may end between the verb and the name ("Open. Chrome …").
        if any(_clause_break(text, words, i, i + 1) for i in range(verb_end - 1, name_start)):
            break
        for verbs, at_start_only in ((_LEAD_VERBS, False), (_LEAD_VERBS_AT_START, True)):
            for verb in verbs:
                start = verb_end - len(verb)
                if start < 0 or tuple(word for word, _s, _e in words[start:verb_end]) != verb:
                    continue
                if at_start_only and not _sentence_start(text, words, start):
                    continue
                if _guarded(text, words, start):
                    return None
                return words[verb_end - 1][2]
    return None


def _trailing_verb(text, words, name_start, name_end):
    """End offset of a verb after the name ("Chrome öffnen"), or None."""
    for gap in range(0, _MAX_TRAIL_GAP + 1):
        verb_start = name_end + gap
        if verb_start >= len(words):
            break
        if any(word not in _TRAIL_FILLER for word, _s, _e in words[name_end:verb_start]):
            break
        if _clause_break(text, words, verb_start - 1, verb_start):
            break
        candidates = [(verb, False) for verb in _TRAIL_VERBS] + [(_SPLIT_PARTICLE, True)]
        for verb, needs_make in candidates:
            stop = verb_start + len(verb)
            if stop > len(words) or tuple(w for w, _s, _e in words[verb_start:stop]) != verb:
                continue
            if needs_make and not any(
                    words[i][0] in _MAKE
                    for i in range(max(0, name_start - _GUARD_WINDOW), name_start)):
                continue
            if _guarded(text, words, name_start):
                return None
            return words[stop - 1][2]
    return None


def match_open(text, catalog, *, final=False):
    """The first "open <app>" request in ``text``, or None.

    ``final`` says the utterance is over: a name that could still grow into a
    longer app name is then taken as spoken instead of waiting for more words.
    """
    text = str(text or "")
    words = _words(text)
    index = 0
    while index < len(words):
        found = catalog.name_at(words, index)
        if found is None:
            index += 1
            continue
        app, size = found
        name_end = index + size
        end = _leading_verb(text, words, index)
        if end is not None:
            end = max(end, words[name_end - 1][2])
        else:
            end = _trailing_verb(text, words, index, name_end)
        if end is not None:
            at_the_end = name_end == len(words)
            if not final and at_the_end and catalog.may_grow_into_another_app(
                    words, index, size, app):
                return None          # wait in case a longer app name follows
            heard = text[words[index][1]:words[name_end - 1][2]]
            return Command(app=app, heard=heard, end=end)
        index += size
    return None


def remainder(text, command):
    """What was asked after the command ("... and search for X"), or "".

    A connector ("and", "und", "dann", "ve") right after the command starts a
    second request of two real words or more. The German recognizer can drop
    an English "and" altogether ("Open Chrome Search for flightto", measured
    2026-09-26), so three real words straight after the command count too.
    Politeness and hesitation ("please", "bitte", "uh") never make a request.
    """
    if command is None:
        return ""
    text = str(text or "")

    def real_words(rest):
        return [w for w, _s, _e in _words(rest) if w not in _NOISE and w not in _CONNECTORS]

    for word, start, end in (entry for entry in _words(text) if entry[1] >= command.end):
        if word in _CONNECTORS:
            rest = text[end:].strip(" \t\n,;:-")
            return rest if len(real_words(rest)) >= _REST_AFTER_CONNECTOR else ""
        if word not in _NOISE:
            rest = text[start:].strip(" \t\n,;:-")
            return rest if len(real_words(rest)) >= _REST_WITHOUT_CONNECTOR else ""
    return ""


# ---------- names from the bundle itself ----------

def bundle_names(path, languages=("de", "tr", "pl", "en")):
    """Every name the bundle at ``path`` gives itself, localized ones included.

    Reads ``Info.plist``, Apple's ``InfoPlist.loctable`` (system apps) and the
    ``<lang>.lproj/InfoPlist.strings`` files (everyone else). An unreadable
    file contributes nothing; nothing here raises for a malformed bundle.
    """
    bundle = Path(path)
    names = []

    def add(value):
        value = str(value or "").strip()
        if value and value not in names:
            names.append(value)

    info = _plist(bundle / "Contents" / "Info.plist")
    for key in _NAME_KEYS:
        add(info.get(key))
    add(bundle.stem)
    resources = bundle / "Contents" / "Resources"
    table = _plist(resources / "InfoPlist.loctable")
    for language in languages:
        for folder in _LANGUAGE_FOLDERS.get(language, (language,)):
            entry = table.get(folder)
            if isinstance(entry, dict):
                for key in _NAME_KEYS:
                    add(entry.get(key))
            strings = _strings(resources / f"{folder}.lproj" / "InfoPlist.strings")
            for key in _NAME_KEYS:
                add(strings.get(key))
    return tuple(names)


def _plist(path):
    try:
        with open(path, "rb") as stream:
            data = plistlib.load(stream)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _strings(path):
    """An ``InfoPlist.strings`` file: binary/XML plist or old-style text."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return {}
    try:
        data = plistlib.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        pass
    for encoding in ("utf-16", "utf-8"):
        if encoding == "utf-16" and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            continue
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        return {}
    return {key: value.replace('\\"', '"') for key, value in _STRINGS_ENTRY.findall(text)}
