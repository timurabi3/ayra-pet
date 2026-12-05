#!/usr/bin/env python3
"""The live thought strip: Ayra's newest reasoning, docked under the transcript while a turn works."""
import collections

LINE_H = 13.0        # the transcript's own line height for 11 pt mono (TextKit 1)
MAX_LINES = 4        # the compact window
MIN_WINDOW = 2 * MAX_LINES   # a tall cloud fills its body; never fewer than double
SPARE_LINES = 3      # drawn above the window so a glide in flight never shows a gap
FOOT = 4.0           # room under the newest line for it to rise out of
FADE_LINES = 1.5     # how much of the top decays once older lines scroll away
GLIDE_S = 0.22       # one line's glide; a burst overlaps into one motion
REST_S = 0.22        # live <-> resting dim
RETIRE_S = 0.16      # the fade when the strip leaves
DOCK_S = 0.18
DOCK_SHIFT_Y = 10.0
RETIRE_SHIFT_Y = -8.0
DOCK_KEY = "thoughtStripDock"
RETIRE_KEY = "thoughtStripRetire"
CARET_DELAY_S = 0.5  # the caret blinks only once the stream has paused this long
BLINK_S = 1.06       # one blink, the macOS insertion point's own period
LIVE_ALPHA = 0.82    # the newest thought is the one live thing in the cloud
REST_ALPHA = 0.55    # = the transcript's thinking rows (transcript_view.STYLE)

Stream = collections.namedtuple("Stream", "text live row")


def tidy(text):
    """One thinking block as the strip prints it: no blank lines, no trailing
    blanks. Every line of the window is precious and a paragraph break would
    spend one on nothing.

    Stable under streaming — a longer stream tidies to an extension of what the
    shorter one tidied to — which is what lets the view append instead of
    rebuilding, and keeps every line break where it was.
    """
    lines = (line.rstrip() for line in str(text or "").splitlines())
    return "\n".join(line for line in lines if line.strip())


def stream(events, running):
    """What the strip shows: a Stream(text, live, row), or None.

    Docked while a turn runs and the newest thing Ayra produced in it — the
    rows after the last user row — is thinking rather than an answer. A reply
    row only counts once it has text: an empty one is not an answer yet.

    `text` is every thinking block of the turn, oldest first, one line apart,
    so a second round continues the same stream and the glide carries on
    across a tool call. `live` is whether the newest block is still streaming;
    `row` is that newest block — the one row the transcript leaves out while
    the strip prints it live.
    """
    if not running or not events:
        return None
    start = 0
    for index in range(len(events) - 1, -1, -1):
        if events[index].get("kind") == "user":
            start = index + 1
            break
    blocks, newest = [], None
    for event in events[start:]:
        kind = event.get("kind")
        if kind == "thinking":
            block = tidy(event.get("text"))
            if block:
                blocks.append(block)
            newest = event
        elif kind == "reply" and str(event.get("text") or "").strip():
            newest = event
    if newest is None or newest.get("kind") != "thinking" or not blocks:
        return None
    return Stream("\n".join(blocks), not newest.get("done"), newest)


def lines_shown(total, max_lines=MAX_LINES):
    """How many of `total` laid-out lines the window shows."""
    return max(0, min(int(total), int(max_lines)))


def strip_height(total, max_lines=MAX_LINES, line_h=LINE_H, foot=FOOT):
    """The strip's height for `total` laid-out lines: it grows a line at a time
    until the window is full, then holds still and scrolls instead."""
    shown = lines_shown(total, max_lines)
    return shown * float(line_h) + float(foot) if shown else 0.0


def drawn_lines(total, max_lines=MAX_LINES, spare=SPARE_LINES):
    """(first, count): the lines the text layer carries — the window, plus up
    to `spare` lines above it for glides still under way."""
    total = max(0, int(total))
    count = min(total, lines_shown(total, max_lines) + int(spare))
    return total - count, count


def window_lines(avail, transcript_h=0.0, min_lines=MIN_WINDOW,
                 line_h=LINE_H, foot=FOOT):
    """How many lines the strip may show in the `avail` pt body under the
    divider, while the transcript above it keeps `transcript_h` pt.

    A pinned or tall cloud gives the strip the room the transcript does not
    need instead of a fixed four lines with an empty middle above them, at
    least `min_lines`. A cloud too short for both still clamps the strip in
    split_body."""
    room = max(0.0, float(avail) - max(0.0, float(transcript_h)))
    fit = int(max(0.0, room - float(foot)) // float(line_h))
    return max(int(min_lines), fit)


def glide_offset(added, in_flight, line_h=LINE_H, spare=SPARE_LINES):
    """How far below its resting place the text starts when `added` lines just
    arrived while earlier glides still have `in_flight` pt to travel.

    Capped by the spare lines drawn above the window: the text layer's top edge
    must never come down into view. A burst bigger than that (a provider that
    delivers a whole paragraph at once) lands partly as a jump, never as a gap.
    """
    if added <= 0:
        return 0.0
    room = max(0.0, int(spare) * float(line_h) - max(0.0, float(in_flight)))
    return min(int(added) * float(line_h), room)


def split_body(avail, transcript_h, strip_h, most):
    """(transcript height, strip height) for the `avail` pt under the divider.

    The strip asks for `strip_h`; the transcript for what it measures, capped
    by what the strip leaves when the cloud is at its maximum (`most`). While
    the cloud is still growing toward that, the strip takes the shortfall — it
    is the part that just appeared — so the transcript above it is never
    clipped mid-motion. A cloud taller than both needs (it is shrinking) gives
    the slack to the transcript, the way it always did.
    """
    avail = max(0.0, float(avail))
    if strip_h <= 0:
        return avail, 0.0
    cap = max(0.0, min(float(transcript_h), float(most) - float(strip_h)))
    strip = max(0.0, min(float(strip_h), avail - cap))
    return avail - strip, strip


def fade_stops(height, overflow, line_h=LINE_H, foot=FOOT, fade_lines=FADE_LINES):
    """The decay mask down the strip as (alpha, location) pairs, top to bottom.

    The top decays only once older lines have somewhere to go (`overflow`);
    the foot always feathers, which is the edge a new line rises through.
    """
    height = float(height)
    if height <= 0:
        return [(1.0, 0.0), (1.0, 1.0)]
    foot = min(0.4, float(foot) / height)
    stops = []
    if overflow:
        stops += [(0.0, 0.0), (1.0, min(0.45, fade_lines * line_h / height))]
    else:
        stops += [(1.0, 0.0)]
    stops += [(1.0, 1.0 - foot), (0.0, 1.0)]
    return stops


# ---------- AppKit half ----------

import objc
from AppKit import (
    NSAccessibilityStaticTextRole, NSAnimationContext, NSColor, NSFont,
    NSFontAttributeName, NSFontWeightRegular,
    NSForegroundColorAttributeName, NSLayoutManager, NSLineBreakByWordWrapping,
    NSMakePoint, NSMakeRect, NSMakeSize, NSMutableParagraphStyle,
    NSParagraphStyleAttributeName, NSTextContainer, NSTextStorage, NSView,
)
from Foundation import NSAttributedString
from Quartz import (
    CABasicAnimation, CAAnimationGroup, CACurrentMediaTime, CAGradientLayer,
    CAKeyframeAnimation, CAMediaTimingFunction, CATransaction,
)

import transcript as tx
from skins import PHOSPHOR
from transcript_view import FONT_PT, LABEL_PT, LABEL_W, PAD

GUTTER = PAD + LABEL_W           # the text column starts where the transcript's does
CARET_W = 5.0
CARET_H = 11.0
# Strong ease-out (Emil Kowalski): responds immediately when a line arrives,
# with overlapping additive glides blending smoothly at 60-120fps.
GLIDE_CURVE = (0.23, 1.0, 0.32, 1.0)


def _colour(rgb, alpha):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], alpha)


class _Flipped(NSView):
    """Top-down, like everything else in the cloud."""

    def isFlipped(self):
        return True


class _Lines(_Flipped):
    """The text layer: draws the window of lines the strip hands it."""

    def drawRect_(self, rect):
        strip = getattr(self, "strip", None)
        if strip is not None:
            strip.draw_lines(self.bounds())


class ThoughtStrip(_Flipped):
    """The docked strip. PetController owns it as a subview of the chat cloud:
    `show(text, live, width, motion)` feeds it, `retire(motion)` sends it away,
    `target_height()` is what the layout reserves for it."""

    def initWithFrame_(self, frame):
        self = objc.super(ThoughtStrip, self).initWithFrame_(frame)
        if self is None:
            return None
        self.setWantsLayer_(True)
        self._font = NSFont.monospacedSystemFontOfSize_weight_(FONT_PT, NSFontWeightRegular)
        self._label_font = NSFont.monospacedSystemFontOfSize_weight_(
            LABEL_PT, NSFontWeightRegular)
        style = NSMutableParagraphStyle.alloc().init()
        style.setLineBreakMode_(NSLineBreakByWordWrapping)
        style.setMinimumLineHeight_(LINE_H)          # every line exactly LINE_H, so a
        style.setMaximumLineHeight_(LINE_H)          # line count is a height and back
        self._text_rgb = PHOSPHOR["thinking"]
        self._attrs = {NSFontAttributeName: self._font,
                       NSForegroundColorAttributeName:
                           _colour(self._text_rgb, LIVE_ALPHA),
                       NSParagraphStyleAttributeName: style}
        # Its own TextKit 1 stack: appending a token re-lays only the last line,
        # and line fragments are what the window is cut from.
        self._storage = NSTextStorage.alloc().init()
        self._container = NSTextContainer.alloc().initWithContainerSize_(
            NSMakeSize(200.0, 1e7))
        self._container.setLineFragmentPadding_(0.0)
        self._layout = NSLayoutManager.alloc().init()
        self._layout.addTextContainer_(self._container)
        self._storage.addLayoutManager_(self._layout)
        self._shown = ""
        self._total = 0
        self._window = MIN_WINDOW     # the body decides; the layout sets it per frame
        self._baseline = LINE_H - 2.5
        self._live = False
        self._docked = False
        self._retiring = False
        self._glides = 0
        self._progress = False

        self._clip = _Flipped.alloc().initWithFrame_(NSMakeRect(GUTTER, 0, 10, 10))
        self._clip.setWantsLayer_(True)
        # The mask alone clips (nothing outside a mask layer's frame shows).
        # Clipping the view as well would shrink the text's visibleRect to the
        # window, and AppKit draws a layer-backed view only where it is
        # visible: the spare lines above were never drawn, so a glide pulled
        # blank rows into view where the leaving line should have been
        # decaying (seen in an offscreen CARenderer frame, 2026-10-19).
        self._clip.setClipsToBounds_(False)
        self._mask = CAGradientLayer.layer()
        self._clip.layer().setMask_(self._mask)
        self._text = _Lines.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        self._text.setWantsLayer_(True)
        self._text.strip = self
        self._caret = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, CARET_W, CARET_H))
        self._caret.setWantsLayer_(True)
        self._caret.layer().setBackgroundColor_(
            _colour(PHOSPHOR["thinking"], 0.9).CGColor())
        self._caret.layer().setCornerRadius_(1.0)
        self._caret.setHidden_(True)
        self._text.addSubview_(self._caret)
        self._clip.addSubview_(self._text)
        self.addSubview_(self._clip)
        self.setHidden_(True)
        return self

    def hitTest_(self, point):
        # Clicks fall through to the glass: it already knows how to put the
        # caret in the input field or start a drag of the cloud.
        return None

    # VoiceOver reads the strip as one static text: what Ayra is thinking now.
    def isAccessibilityElement(self):
        return self.docked()

    def accessibilityRole(self):
        return NSAccessibilityStaticTextRole

    def accessibilityLabel(self):
        if self._progress:
            return "Ayra Voice progress"
        return "Ayra is thinking" if self._live else "Ayra's last thought"

    def accessibilityValue(self):
        return self._shown.rsplit("\n", 1)[-1] if self._shown else ""

    # ---------- what the controller reads ----------
    @objc.python_method
    def set_text_rgb(self, rgb):
        """Override live thought & gutter colour (or None to restore default thinking phosphor)."""
        self._text_rgb = rgb if rgb is not None else PHOSPHOR["thinking"]
        colour = _colour(self._text_rgb, LIVE_ALPHA)
        self._attrs[NSForegroundColorAttributeName] = colour
        length = self._storage.length()
        if length > 0:
            self._storage.addAttribute_value_range_(
                NSForegroundColorAttributeName, colour, (0, length))
        caret = self._caret.layer()
        if caret is not None:
            caret.setBackgroundColor_(_colour(self._text_rgb, 0.9).CGColor())
        self._text.setNeedsDisplay_(True)
        self.setNeedsDisplay_(True)

    @objc.python_method
    def docked(self):
        """On screen and not on its way out."""
        return self._docked and not self._retiring

    @objc.python_method
    def retiring(self):
        return self._retiring

    @objc.python_method
    def target_height(self):
        """What the layout reserves. A retiring strip reserves nothing: the cloud
        already sizes for what comes next while the strip fades where it was."""
        return strip_height(self._total, self._window) if self.docked() else 0.0

    @objc.python_method
    def total_lines(self):
        return self._total

    @objc.python_method
    def window(self):
        """How many lines the strip may show right now."""
        return self._window

    @objc.python_method
    def set_window(self, lines):
        """How many lines the strip may show now - the body under the divider
        owns the answer, so the controller re-sets it on every layout frame
        (the cloud height is a tween). Re-places the window; the text layer's
        drawn range changes with it. A progress strip is a status line, not a
        thought stream: it keeps the compact window whatever the body offers."""
        if self._progress:
            return
        lines = max(1, int(lines))
        if lines == self._window:
            return
        self._window = lines
        self._place()
        self._text.setNeedsDisplay_(True)

    # ---------- feeding ----------
    @objc.python_method
    def show(self, text, live, width, motion=True, *, progress=False):
        """Print `text` (the turn's tidied thinking) at column `width` minus the
        gutter. Text that extends what is already shown is appended, and its new
        lines glide in; anything else is a fresh start without a glide."""
        text = str(text or "")
        if not text:
            self.retire(motion)
            return
        if self._retiring:                 # thinking came back before the fade ended
            self._retiring = False
            self.layer().removeAllAnimations()
            self.setAlphaValue_(1.0)
        column = max(40.0, float(width) - GUTTER - PAD)
        appending = (self._docked and self._progress == progress and bool(self._shown)
                     and text.startswith(self._shown)
                     and abs(self._container.containerSize().width - column) < 0.5)
        if appending:
            delta = text[len(self._shown):]
            if delta:
                self._storage.appendAttributedString_(
                    NSAttributedString.alloc().initWithString_attributes_(delta, self._attrs))
        else:
            self._container.setContainerSize_(NSMakeSize(column, 1e7))
            self._storage.setAttributedString_(
                NSAttributedString.alloc().initWithString_attributes_(text, self._attrs))
        changed = text != self._shown or not appending
        self._shown = text
        self._progress = progress
        if progress:                       # a status line, never a grown window
            self._window = MAX_LINES
        before = self._total if appending else None
        self._total = self._count_lines()
        just_docked = not self._docked
        if just_docked:
            self._docked = True
            self.setAlphaValue_(1.0)
            self.setHidden_(False)
            if motion and self.layer() is not None:
                timing = CAMediaTimingFunction.functionWithControlPoints____(*GLIDE_CURVE)
                fade = CABasicAnimation.animationWithKeyPath_("opacity")
                fade.setFromValue_(0.0)
                fade.setToValue_(1.0)
                fade.setDuration_(DOCK_S)
                rise = CABasicAnimation.animationWithKeyPath_("position.y")
                rise.setFromValue_(DOCK_SHIFT_Y)
                rise.setToValue_(0.0)
                rise.setAdditive_(True)
                rise.setDuration_(DOCK_S)
                group = CAAnimationGroup.animation()
                group.setAnimations_([fade, rise])
                group.setDuration_(DOCK_S)
                group.setTimingFunction_(timing)
                self.layer().addAnimation_forKey_(group, DOCK_KEY)
        self._place()
        if motion and before is not None and self._total > before:
            self._glide(self._total - before)
        if changed:
            self._text.setNeedsDisplay_(True)
        live_changed = bool(live) != self._live
        self._set_live(bool(live), motion, restart_blink=changed)
        if changed or live_changed:
            self.setNeedsDisplay_(True)        # the gutter label follows the strength

    @objc.python_method
    def retire(self, motion=True):
        """Fade out and empty. The layout stops reserving the room at once; the
        fade plays where the strip was, pinned to the cloud's foot."""
        if not self._docked or self._retiring:
            return
        self._live = False                 # the caret goes; the text keeps its strength
        self._hide_caret()
        if not motion:
            self._finish_retire()
            return
        self._retiring = True
        if self.layer() is not None:
            lift = CABasicAnimation.animationWithKeyPath_("position.y")
            lift.setFromValue_(0.0)
            lift.setToValue_(RETIRE_SHIFT_Y)
            lift.setAdditive_(True)
            lift.setDuration_(RETIRE_S)
            lift.setTimingFunction_(
                CAMediaTimingFunction.functionWithControlPoints____(*GLIDE_CURVE))
            self.layer().addAnimation_forKey_(lift, RETIRE_KEY)

        def fade(context):
            context.setDuration_(RETIRE_S)
            self.animator().setAlphaValue_(0.0)

        def done():
            if self._retiring:             # a new stream may have taken it back
                self._finish_retire()

        NSAnimationContext.runAnimationGroup_completionHandler_(fade, done)

    @objc.python_method
    def _finish_retire(self):
        self._retiring = False
        self._docked = False
        self._live = False
        self.setHidden_(True)
        self.setAlphaValue_(1.0)
        self._clip.setAlphaValue_(1.0)     # the next stream starts live
        self._shown = ""
        self._total = 0
        self._storage.setAttributedString_(NSAttributedString.alloc().init())
        for layer in (self.layer(), self._text.layer(), self._caret.layer()):
            if layer is not None:
                layer.removeAllAnimations()

    # ---------- layout ----------
    def setFrameSize_(self, size):
        objc.super(ThoughtStrip, self).setFrameSize_(size)
        self._place()

    @objc.python_method
    def _count_lines(self):
        if not self._storage.length():
            return 0
        self._layout.ensureLayoutForTextContainer_(self._container)
        used = self._layout.usedRectForTextContainer_(self._container)
        if self._layout.numberOfGlyphs():
            self._baseline = float(self._layout.locationForGlyphAtIndex_(0).y)
        return max(1, int(round(used.size.height / LINE_H)))

    @objc.python_method
    def _place(self):
        """Pin everything to the strip's foot. The model positions are always
        the resting ones; a glide in flight is an additive offset on top, so
        moving them here never interrupts it."""
        if getattr(self, "_mask", None) is None or not getattr(self, "_docked", False):
            # A resize from inside initWithFrame_, or nothing docked: the cloud
            # lays itself out on every growth frame, and a hidden strip has
            # nothing to place (show() places it when it docks).
            return
        bounds = self.bounds()
        width, height = float(bounds.size.width), float(bounds.size.height)
        column = float(self._container.containerSize().width)
        first, count = drawn_lines(self._total, self._window)
        self._clip.setFrame_(NSMakeRect(GUTTER, 0.0, max(0.0, width - GUTTER), height))
        self._text.setFrame_(NSMakeRect(0.0, height - FOOT - count * LINE_H,
                                        column, count * LINE_H))
        self._place_caret(first)
        CATransaction.begin()
        CATransaction.setDisableActions_(True)   # the mask is ours: no implicit motion
        self._mask.setFrame_(((0.0, 0.0), (max(0.0, width - GUTTER), height)))
        stops = fade_stops(height, self._total > self._window)
        self._mask.setColors_([NSColor.colorWithWhite_alpha_(0.0, alpha).CGColor()
                               for alpha, _ in stops])
        self._mask.setLocations_([location for _, location in stops])
        # A mask runs in its layer's own coordinates: unit y=0 is where a
        # sublayer at y=0 sits (measured offscreen with CARenderer, 2026-10-19),
        # and the clip is a flipped view, so that is the TOP. Do not ask
        # contentsAreFlipped instead: AppKit flips the ancestors lazily, and the
        # first placement read "not flipped" and put the decay at the foot.
        self._mask.setStartPoint_((0.5, 0.0))
        self._mask.setEndPoint_((0.5, 1.0))
        CATransaction.commit()

    @objc.python_method
    def _place_caret(self, first):
        glyphs = self._layout.numberOfGlyphs() if self._total else 0
        if not glyphs:
            return
        used, _ = self._layout.lineFragmentUsedRectForGlyphAtIndex_effectiveRange_(
            glyphs - 1, None)
        line = int(round(used.origin.y / LINE_H)) - first
        x = float(used.origin.x + used.size.width) + 1.5
        y = line * LINE_H + self._baseline - self._font.ascender() + 0.5
        self._caret.setFrame_(NSMakeRect(x, y, CARET_W, CARET_H))

    # ---------- motion ----------
    @objc.python_method
    def _glide(self, added):
        layer = self._text.layer()
        if layer is None:
            return
        shown = layer.presentationLayer()
        in_flight = float(shown.position().y - layer.position().y) if shown is not None else 0.0
        offset = glide_offset(added, in_flight)
        if offset <= 0:
            return
        glide = CABasicAnimation.animationWithKeyPath_("position.y")
        glide.setFromValue_(offset)                # below the resting place…
        glide.setToValue_(0.0)                     # …up into it
        glide.setAdditive_(True)
        glide.setDuration_(GLIDE_S)
        glide.setTimingFunction_(
            CAMediaTimingFunction.functionWithControlPoints____(*GLIDE_CURVE))
        self._glides += 1
        layer.addAnimation_forKey_(glide, f"glide-{self._glides}")

    @objc.python_method
    def _set_live(self, live, motion, restart_blink=False):
        """Live: full strength and a caret. Resting (a tool is running): the
        transcript's thinking strength, no caret."""
        was = self._live
        self._live = live
        target = 1.0 if live else REST_ALPHA / LIVE_ALPHA
        if live != was or abs(self._clip.alphaValue() - target) > 0.01:
            if motion:
                def dim(context):
                    context.setDuration_(REST_S)
                    self._clip.animator().setAlphaValue_(target)
                NSAnimationContext.runAnimationGroup_completionHandler_(dim, None)
            else:
                self._clip.setAlphaValue_(target)
        if not live:
            self._hide_caret()
            return
        self._caret.setHidden_(False)
        caret = self._caret.layer()
        if caret is None:
            return
        if not motion:                     # Reduce Motion: a steady caret
            caret.removeAnimationForKey_("blink")
            return
        if not (restart_blink or live != was):
            return
        # Solid while tokens arrive; the blink starts once the stream pauses.
        blink = CAKeyframeAnimation.animationWithKeyPath_("opacity")
        blink.setValues_([1.0, 1.0, 0.12, 0.12, 1.0])
        blink.setKeyTimes_([0.0, 0.42, 0.5, 0.92, 1.0])
        blink.setDuration_(BLINK_S)
        blink.setRepeatCount_(float("inf"))
        blink.setBeginTime_(caret.convertTime_fromLayer_(CACurrentMediaTime(), None)
                            + CARET_DELAY_S)
        caret.addAnimation_forKey_(blink, "blink")

    @objc.python_method
    def _hide_caret(self):
        self._caret.setHidden_(True)
        caret = self._caret.layer()
        if caret is not None:
            caret.removeAnimationForKey_("blink")   # nothing repeats out of sight

    # ---------- drawing ----------
    @objc.python_method
    def draw_lines(self, bounds):
        """The window of lines, cut from the full layout: line `first` at y=0."""
        first, count = drawn_lines(self._total, self._window)
        if count <= 0:
            return
        top = first * LINE_H
        glyphs = self._layout.glyphRangeForBoundingRect_inTextContainer_(
            NSMakeRect(0.0, top + 0.5, float(bounds.size.width), count * LINE_H - 1.0),
            self._container)
        self._layout.drawGlyphsForGlyphRange_atPoint_(glyphs, NSMakePoint(0.0, -top))

    def drawRect_(self, rect):
        """The gutter label, on the newest line — where Ayra is writing now."""
        if not self._docked or not self._total:
            return
        alpha = (LIVE_ALPHA if self._live else REST_ALPHA) * 0.8
        label = NSAttributedString.alloc().initWithString_attributes_(
            "LIVE" if self._progress else tx.LABELS["thinking"],
            {NSFontAttributeName: self._label_font,
             NSForegroundColorAttributeName: _colour(self._text_rgb, alpha)})
        line_top = float(self.bounds().size.height) - FOOT - LINE_H
        label.drawAtPoint_(NSMakePoint(
            PAD, line_top + self._baseline - self._label_font.ascender()))
