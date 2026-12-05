"""Small, local prompt history for the Mac chat field.

The saved conversation is the persistence layer; this class only owns navigation.
No model call, network access, or AppKit dependency belongs here.
"""


class PromptHistory:
    MAX_ENTRIES = 100

    def __init__(self):
        self._entries = []
        self._cursor = None
        self._draft = ""

    @classmethod
    def from_events(cls, events):
        """Rebuild local typed prompts from a restored conversation.

        Older rows have no source marker, so an unmarked local user row is allowed.
        Explicit voice, remote, Core-owned, and unfinished rows are not prompts that
        were typed into this field and stay out of its keyboard history.
        """
        history = cls()
        for event in events or ():
            if event.get("kind") != "user" or not event.get("done", True):
                continue
            if (event.get("remote") or event.get("owner") == "core"
                    or event.get("source") in ("voice", "remote")):
                continue
            history._append(event.get("text"))
        return history

    @property
    def navigating(self):
        return self._cursor is not None

    @staticmethod
    def _text(value):
        return "" if value is None else str(value)

    def _append(self, text):
        text = self._text(text).strip()
        if not text or (self._entries and self._entries[-1] == text):
            return
        self._entries.append(text)
        if len(self._entries) > self.MAX_ENTRIES:
            del self._entries[:-self.MAX_ENTRIES]

    def record(self, text):
        """Remember a successfully admitted typed send and end navigation."""
        self._append(text)
        self.reset()

    def reset(self):
        self._cursor = None
        self._draft = ""

    def clear(self):
        self._entries = []
        self.reset()

    def previous(self, current_draft):
        """Return the latest/older prompt, or None when there is no history."""
        if not self._entries:
            return None
        if self._cursor is None:
            self._draft = self._text(current_draft)
            self._cursor = len(self._entries) - 1
        elif self._cursor > 0:
            self._cursor -= 1
        return self._entries[self._cursor]

    def next(self):
        """Return a newer prompt, then the exact draft saved on the first Up."""
        if self._cursor is None:
            return None
        if self._cursor < len(self._entries) - 1:
            self._cursor += 1
            return self._entries[self._cursor]
        self._cursor = None
        return self._draft

    def edited(self, current_text):
        """A manual edit ends recall and becomes the draft for the next cycle."""
        if self._cursor is None:
            return
        self._draft = self._text(current_text)
        self._cursor = None
