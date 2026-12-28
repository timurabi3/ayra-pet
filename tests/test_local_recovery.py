"""Storage and native reminder errors with temporary files and no macOS APIs."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import conversation_store as storage
from pet_reminders import Reminders


class LocalRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_equal_length_corrections_change_the_autosave_signature(self):
        row = dict(kind="reply", text="old", done=True, result="OK")
        first = storage.signature([row])
        row["text"] = "new"
        second = storage.signature([row])
        self.assertNotEqual(first, second)
        row["result"] = "NO"
        self.assertNotEqual(second, storage.signature([row]))

    def test_two_bad_saves_with_one_timestamp_preserve_both_originals(self):
        path = self.root / "conversation.json"
        with patch.object(storage.time, "strftime", return_value="fixed"):
            for value in ("invalid-one", "invalid-two"):
                path.write_text(value)
                self.assertEqual(storage.load(path), [])
        copies = self.root.glob("conversation.json.corrupt-*")
        self.assertCountEqual([p.read_text() for p in copies], ["invalid-one", "invalid-two"])

    def test_failed_rename_leaves_the_original_and_no_empty_backup(self):
        path = self.root / "conversation.json"
        path.write_text("invalid")
        with patch.object(storage.os, "replace", side_effect=OSError("fixture")):
            self.assertEqual(storage.load(path), [])
        self.assertEqual(path.read_text(), "invalid")
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_failed_native_cancellation_leaves_the_local_timer_cancelled(self):
        fake = Mock()
        fake.cancel.side_effect = RuntimeError("fixture")
        path = self.root / "db" / "reminders.db"
        reminders = Reminders(path=path, notifications=fake)
        for number, request in enumerate(("cancel reminder 1", "Lösche Erinnerung 2"), 1):
            with self.subTest(number=number):
                response = reminders.handle("Remind me in 5 minutes to check", now=10000)
                self.assertIn(f"#{number}", response)
                reminders.next_due = 10300
                self.assertIn("Mac", reminders.handle(request, now=10001))
                fake.cancel.assert_called_with(number)
                self.assertEqual(reminders.next_due, 0)
                self.assertEqual(Reminders(path=path).due(11000), [])
