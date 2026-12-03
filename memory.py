#!/usr/bin/env python3
"""Ayra's long-term memory: one Markdown file, one fact per line in `~/.ayra/pet-memory.md`.

"(always)" marks a standing preference carried in the system prompt of every
conversation. Everything else is matched on demand.
"""
import collections
import datetime
import hashlib
import math
import os
import re
import tempfile
import unicodedata

MEMORY_PATH = os.path.expanduser(os.environ.get("AYRA_PET_MEMORY") or "~/.ayra/pet-memory.md")
MAX_TEXT = 400
MAX_MEMORIES = 2000
ALWAYS_CHARS = 2000
STAMP_LIMIT = 5
MIN_SCORE = 0.5            # below this a match is one weak or common word: noise
RELATIVE_CUT = 0.4         # and a match must reach this share of the best one
PREFIX_MIN = 4             # editor / editoren: a shared prefix counts half
K1, B = 1.2, 0.75          # BM25
ALWAYS_MARK = "(always)"
SEPARATOR = " · "
HEADER = ("# Ayra's memory\n\n"
          "Everything below is something Ayra chose to keep. Edit or delete lines freely:\n"
          "each line that starts with \"- \" is one memory, and \"(always)\" at its end puts\n"
          "it into every conversation.\n")

# Folded (no accents, lower case). Words shorter than three letters never count.
_STOPWORDS = frozenset("""
der die das den dem des ein eine einer eines einem einen und oder aber nicht ist sind
war waren wird werden wie was wer wen wem wann warum welche welcher welchen welches
mit von fur auf aus bei nach uber unter mein meine meinen meinem meiner dein deine
sein seine ihr ihre ich sie wir sich auch noch schon dass zum zur vom beim kann
konnen muss soll will hat habe haben hast bin bist gibt mal bitte jetzt heute immer
sehr nur dann denn doch wieder alle alles etwas mir mich dir dich uns euch weiss
weisst the and but not are was were will would how what who whom where when why
which with from for into about over under after before mine your yours his her hers
its our ours their they them this that these those have has had does did can could
should shall may might must you she him also just very only then than there here all
any some please now today ayra
""".split())
_WORD = re.compile(r"[a-z0-9]+")
_LINE = re.compile(r"^- (?:(\d{4}-\d{2}-\d{2})" + re.escape(SEPARATOR) + r")?(.*?)\s*$")
_SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:password|passwort|passwd|kennwort|pin|token|secret|api[ _-]?key)\b\s*[:=]\s*\S+",
    re.IGNORECASE)
_TOKEN = re.compile(r"[A-Za-z0-9+/=_.-]{32,}")

Memory = collections.namedtuple("Memory", "id date text always")


class MemoryStoreError(Exception):
    """The memory could not do what was asked; the message says why."""


# ---------- words ----------

def _fold(text):
    decomposed = unicodedata.normalize("NFKD", str(text))
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def normalise(text):
    return " ".join(_fold(text).split()).rstrip(" .!?")


def memory_id(text):
    """Six hex digits, stable while the fact's wording is."""
    return hashlib.sha1(normalise(text).encode("utf-8")).hexdigest()[:6]


def words(text):
    return [w for w in _WORD.findall(_fold(text)) if len(w) >= 3 and w not in _STOPWORDS]


def looks_secret(text):
    """Keys, tokens and passwords never go into memory: the prefixes of common
    key formats, "password: …", and any long run that mixes upper case, lower
    case and digits — the shape of a random token, not of a word or a path."""
    if _SECRET.search(text):
        return True
    for token in _TOKEN.findall(text):
        if "/" in token.strip("/"):
            continue                                       # a path
        if all(re.search(p, token) for p in (r"[a-z]", r"[A-Z]", r"\d")):
            return True
    return False


# ---------- the file ----------

def _path(path):
    return os.path.expanduser(path or MEMORY_PATH)


def _parse(line):
    match = _LINE.match(line)
    if not match:
        return None
    date, text = match.group(1) or "", match.group(2).strip()
    always = text.endswith(ALWAYS_MARK)
    if always:
        text = text[:-len(ALWAYS_MARK)].rstrip()
    return Memory(memory_id(text), date, text, always) if text else None


def _format(item):
    date = f"{item.date}{SEPARATOR}" if item.date else ""
    return f"- {date}{item.text}" + (f" {ALWAYS_MARK}" if item.always else "")


def _read_lines(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().splitlines()
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise MemoryStoreError(f"cannot read {path}: {exc}")


def _write_lines(path, lines):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".pet-memory-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines).rstrip("\n") + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise MemoryStoreError(f"cannot write {path}: {exc}")


def load(path=None):
    """Every memory in the file, in file order — oldest first."""
    return [item for item in map(_parse, _read_lines(_path(path))) if item]


def ensure_file(path=None):
    """The memory file, created with its header if it does not exist yet."""
    path = _path(path)
    if not os.path.exists(path):
        _write_lines(path, HEADER.splitlines())
    return path


def add(text, always=False, path=None, today=None):
    """Keep one fact. The same fact again returns the memory already kept
    (and makes it an always-memory if asked)."""
    text = " ".join(str(text or "").split())
    if not text:
        raise MemoryStoreError("nothing to remember")
    if len(text) > MAX_TEXT:
        raise MemoryStoreError(f"one fact, at most {MAX_TEXT} characters — split it up")
    if looks_secret(text):
        raise MemoryStoreError("that looks like a secret (a key, token or password) — "
                               "Ayra does not keep those")
    path = _path(path)
    lines = _read_lines(path)
    wanted, count = memory_id(text), 0
    for index, line in enumerate(lines):
        item = _parse(line)
        if item is None:
            continue
        count += 1
        if item.id == wanted:
            if always and not item.always:
                item = item._replace(always=True)
                lines[index] = _format(item)
                _write_lines(path, lines)
            return item
    if count >= MAX_MEMORIES:
        raise MemoryStoreError(f"memory is full ({MAX_MEMORIES}) — forget something first")
    item = Memory(wanted, (today or datetime.date.today()).isoformat(), text, bool(always))
    if not lines:
        lines = HEADER.splitlines() + [""]
    lines.append(_format(item))
    _write_lines(path, lines)
    return item


def remove(ref, path=None):
    """Forget one memory: its #id, or words that match exactly one."""
    ref = str(ref or "").strip()
    if not ref:
        raise MemoryStoreError("say which memory — its #id or words from it")
    path = _path(path)
    lines = _read_lines(path)
    parsed = [(index, _parse(line)) for index, line in enumerate(lines)]
    parsed = [(index, item) for index, item in parsed if item]
    wanted = ref.lstrip("#").lower()
    hits = [(index, item) for index, item in parsed if item.id == wanted]
    if not hits:
        needle = normalise(ref)
        hits = [(index, item) for index, item in parsed if needle in normalise(item.text)]
    if not hits:
        raise MemoryStoreError(f"no memory matches {ref!r}")
    if len(hits) > 1:
        listing = "; ".join(f"#{item.id} {item.text}" for _, item in hits[:5])
        raise MemoryStoreError(f"{len(hits)} memories match {ref!r} — say which: {listing}")
    index, item = hits[0]
    del lines[index]
    _write_lines(path, lines)
    return item


# ---------- finding ----------

def _tf(term, doc):
    exact = doc.count(term)
    if exact:
        return float(exact)
    if len(term) < PREFIX_MIN:
        return 0.0
    return 0.5 * sum(1 for word in doc if len(word) >= PREFIX_MIN
                     and (word.startswith(term) or term.startswith(word)))


def search(query, limit=10, path=None, include_always=True):
    """The memories that match `query`, best first. BM25: a rare word counts
    more than a common one, several matching words more than one."""
    items = [item for item in load(path) if include_always or not item.always]
    terms = set(words(query))
    if not terms or not items:
        return []
    docs = [words(item.text) for item in items]
    average = (sum(map(len, docs)) / len(docs)) or 1.0
    frequency = {term: sum(1 for doc in docs if _tf(term, doc)) for term in terms}
    scored = []
    for position, (item, doc) in enumerate(zip(items, docs)):
        score = 0.0
        for term in terms:
            tf = _tf(term, doc)
            if tf:
                idf = math.log(1 + len(docs) / frequency[term])
                score += idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * len(doc) / average))
        if score > 0:
            scored.append((score, position, item))
    if not scored:
        return []
    scored.sort(key=lambda entry: (-entry[0], -entry[1]))     # ties: the newer first
    best = scored[0][0]
    return [item for score, _, item in scored
            if score >= MIN_SCORE and score >= RELATIVE_CUT * best][:limit]


def relevant(text, limit=STAMP_LIMIT, path=None):
    """What to stamp on a message: matches, without the always-memories (those
    are in the system prompt already)."""
    return search(text, limit=limit, path=path, include_always=False)


def always_block(path=None, max_chars=None):
    """The standing preferences for the system prompt, newest first — "" if none."""
    max_chars = ALWAYS_CHARS if max_chars is None else max_chars
    lines, used = [], 0
    for item in reversed([item for item in load(path) if item.always]):
        line = f"- {item.text}"
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def with_always(system_prompt, path=None):
    """`system_prompt` followed by what Ayra always keeps in mind. Changes only
    when an always-memory does, so the provider's prompt cache keeps hitting."""
    try:
        block = always_block(path)
    except MemoryStoreError:
        block = ""
    if not block:
        return system_prompt
    section = "What you know about the user (from your memory):\n" + block
    base = str(system_prompt or "").rstrip()
    return f"{base}\n\n{section}" if base else section
