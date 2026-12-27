"""Readable, copyable chat prose. Never change the underlying conversation."""
from dataclasses import dataclass
import re


STYLE = """## Talking in the Mac bubble
Lead with the useful answer in your own voice. Usually one to three sentences is enough.
In text, match the language and rhythm of the conversation. Use a remembered preference when it
matters. Let a small personal observation carry warmth. Skip canned openings and sign-offs.
For a longer answer, group related points in short paragraphs. Start with the one action
you'd take. Distinguish what you checked from what needs checking. Don't repeat the question.
Use plain text, no Markdown decorations, strings of dashes or long bullet lists. Keep exact
commands, paths and code intact. Give detail when asked or when leaving it out would mislead.
Direct timed reminders are handled by the Mac. Never claim one is set without confirmation."""


@dataclass(frozen=True)
class Paragraph:
    runs: tuple
    kind: str = "body"


# Keep markup in commands, inline literals, glob patterns, and code blocks intact.
_INLINE = re.compile(r"`([^`\n]+)`|(?<!\w)\*\*(?=\S)(.+?)(?<!\s)\*\*(?!\w)")
_LIST = re.compile(r"^(?:[-*+•–—])\s+")
_SENTENCE = re.compile(r'(?<=[.!?])\s+(?=[A-ZÄÖÜ])')


def _runs(line, default="body"):
    def prose(text):
        # A spaced dash separating a label and its explanation. Never touch
        # minus signs, hyphenated names, flags, ranges or inline code.
        return re.sub(r"(?<=[^\d\s]) +[—–] +(?=[^\d\s])", ", ", text)

    pos = 0
    for match in _INLINE.finditer(line):
        if pos < match.start():
            yield prose(line[pos:match.start()]), default
        if match[1] is not None:
            yield match[1], "code"
        else:
            yield from _runs(match[2], "bold")
        pos = match.end()
    if pos < len(line):
        yield prose(line[pos:]), default


def _chunks(line):
    if len(line) < 340 or "`" in line or "**" in line or "://" in line:
        yield line
        return
    start = 0
    for boundary in _SENTENCE.finditer(line):
        if boundary.start() - start >= 180 and len(line) - boundary.end() >= 55:
            yield line[start:boundary.start()]
            start = boundary.end()
    yield line[start:]


def paragraphs(text):
    fence = None
    for original in text.splitlines():
        stripped = original.strip()
        if fence:
            if stripped == fence:
                fence = None
            else:
                yield Paragraph(((original, "code"),), "code")
            continue
        if stripped.startswith(("```", "~~~")) and stripped[:3] not in stripped[3:]:
            fence = stripped[:3]
            continue
        if not stripped or stripped in {"---", "***", "___"}:
            continue
        title = re.match(r"^#{1,6}\s+(.+)", stripped)
        if title:
            yield Paragraph(tuple(_runs(title[1], "bold")), "heading")
            continue
        bullet = _LIST.match(stripped)
        if bullet:
            stripped = stripped[bullet.end():]
        for part in _chunks(stripped):
            spans = list(_runs(part))
            kind = "body"
            if bullet:
                kind = "item"
                spans.insert(0, ("•  ", "bullet"))
                bullet = None
            elif len(spans) == 1 and spans[0][1] == "bold":
                kind = "heading"
            # At a run boundary prefer a quiet space over a second list marker.
            for index, (value, role) in enumerate(spans):
                if index and role == "body" and re.match(r"^\s+[—–-]\s+", value):
                    spans[index] = (re.sub(r"^\s+[—–-]\s+", "   ", value), role)
            if spans:
                yield Paragraph(tuple(spans), kind)
