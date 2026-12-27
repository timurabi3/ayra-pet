"""Delivery on macOS. Cocoa runs the fallback chime on the main thread."""
import sys
import time
from AppKit import NSSound, NSBeep
from Foundation import NSObject


def chime():
    try:
        sound = NSSound.soundNamed_("Glass")
        if sound and sound.play():
            return
    except Exception:
        pass
    NSBeep()


def notification_id(identifier):
    return f"xyz.ayrapet.reminder.{identifier}"


class NativeAlerts:
    """Only the bundled app can request authorization under Ayra's identity."""

    def __init__(self, framework, center):
        self.un = framework
        self.center = center

    def schedule(self, identifier, reminder, accepted):
        un, center = self.un, self.center

        def authorized(granted, error):
            if not granted or error:
                return
            delay = reminder.due - time.time()
            if delay < 2:  # Too late for a system alert. The local timer owns it.
                return
            content = un.UNMutableNotificationContent.alloc().init()
            content.setTitle_(reminder.title)
            content.setBody_(reminder.body)
            content.setSound_(un.UNNotificationSound.defaultSound())
            trigger = un.UNTimeIntervalNotificationTrigger.triggerWithTimeInterval_repeats_(
                delay, False)
            request = un.UNNotificationRequest.requestWithIdentifier_content_trigger_(
                notification_id(identifier), content, trigger)

            def registered(failure):
                if not failure and not accepted(identifier):
                    # It was cancelled or fired while the dialog was up.
                    self.cancel(identifier)

            center.addNotificationRequest_withCompletionHandler_(request, registered)

        center.requestAuthorizationWithOptions_completionHandler_(
            un.UNAuthorizationOptionAlert | un.UNAuthorizationOptionSound, authorized)

    def cancel(self, identifier):
        self.center.removePendingNotificationRequestsWithIdentifiers_([notification_id(identifier)])


def bundled_alerts():
    if not getattr(sys, "frozen", False):
        return None
    try:
        import UserNotifications as un
        import objc

        class AyraReminderDelegate(NSObject, protocols=[
                objc.protocolNamed("UNUserNotificationCenterDelegate")]):
            def userNotificationCenter_willPresentNotification_withCompletionHandler_(
                    self, center, notification, completion):
                completion(un.UNNotificationPresentationOptionBanner |
                           un.UNNotificationPresentationOptionSound)

        alerts = NativeAlerts(un, un.UNUserNotificationCenter.currentNotificationCenter())
        alerts.delegate = AyraReminderDelegate.alloc().init()
        alerts.center.setDelegate_(alerts.delegate)
        return alerts
    except Exception as error:
        print(f"[ayra-pet] local reminder delivery ({type(error).__name__})", flush=True)
        return None
