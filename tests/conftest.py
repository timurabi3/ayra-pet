"""Keep controller tests away from the user's windows and real data."""
import os
from pathlib import Path
import tempfile

_scratch = tempfile.TemporaryDirectory(prefix="ayra-test-")
for name in ("TRANSCRIPT_LOG", "TASKS", "MEMORY", "CONVERSATION", "REMINDERS"):
    os.environ["AYRA_PET_" + name] = str(Path(_scratch.name) / name)
os.environ["AYRA_PET_NO_AUTO_UPDATE"] = "1"

import ayra_pet_mac

ayra_pet_mac.voice_controller.VoiceController.prewarm = lambda self: None
ayra_pet_mac.task_runner.TaskRunner.start = lambda self: self

# Real AppKit geometry, no visible desktop pet or keyboard focus. Keep
# ordering semantics for hide/show tests even while the panels are transparent.
import objc


class _OffscreenPanel(ayra_pet_mac.NSPanel):
    def setAlphaValue_(self, value):
        objc.super(_OffscreenPanel, self).setAlphaValue_(0.0)

    def orderFrontRegardless(self):
        self.setAlphaValue_(0.0)
        self.setIgnoresMouseEvents_(True)
        objc.super(_OffscreenPanel, self).orderFrontRegardless()


class _OffscreenChat(ayra_pet_mac.KeyablePanel):
    def setAlphaValue_(self, value):
        objc.super(_OffscreenChat, self).setAlphaValue_(0.0)

    def orderFrontRegardless(self):
        self.setAlphaValue_(0.0)
        self.setIgnoresMouseEvents_(True)
        objc.super(_OffscreenChat, self).orderFrontRegardless()

    def makeKeyAndOrderFront_(self, sender):
        self.orderFrontRegardless()


ayra_pet_mac.NSPanel = _OffscreenPanel
ayra_pet_mac.KeyablePanel = _OffscreenChat

# Mock senders still pass through SpaceAwareness._send, which resolves a
# provider key before calling them. Never query the owner's Keychain in tests.
import providers

providers.load_key = lambda provider_id: ""
