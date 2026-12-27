#!/usr/bin/env python3
"""The scrolling transcript inside the chat cloud — selectable Cocoa text."""
import objc
from AppKit import NSView, NSTextField
from Quartz import CALayer, CAKeyframeAnimation, CACurrentMediaTime
from AppKit import (
    NSBackgroundColorAttributeName, NSColor, NSFont, NSFontAttributeName,
    NSFontWeightRegular, NSFontWeightSemibold, NSForegroundColorAttributeName, NSImage,
    NSLayoutManager, NSLeftTextAlignment, NSLineBreakByWordWrapping,
    NSLinkAttributeName, NSMakeRect, NSMakeSize, NSMutableParagraphStyle,
    NSParagraphStyleAttributeName, NSTextAttachment, NSTextContainer,
    NSTextStorage, NSTextTab, NSTextView, NSCursor,
)
from Foundation import NSMakeRange, NSMutableAttributedString, NSAttributedString

import answer_layout
import attachments
import cloud_controls
import transcript as tx
from skins import (
    HELLO_KITTY_MIC_OFF_RGB, PHOSPHOR, chat_text_rgb_override, is_hellokitty_skin,
)

FONT_PT = 11
LABEL_PT = 8
LABEL_W = 34
PAD = 10
ROW_GAP = 7
THUMB_PT = 22
# A tool's output is data, its call is the action. Dimming the output is what
# separates the two at a glance; drawn at the same weight, a tool row read as
# one undifferentiated block.
DETAIL_DIM = 0.62
PROMPT_BLUE = (0.28, 0.72, 1.0)

# Per-kind colour and weight. `reply` deliberately has no entry — it follows the
# pet's current state colour, the way the caption bubble already does.
STYLE = {
    "user":     (PROMPT_BLUE, 1.0),
    "thinking": (PHOSPHOR["thinking"], 0.55),
    "tool":     (PHOSPHOR["listening"], 0.95),
    "error":    (PHOSPHOR["error"], 1.0),
    "summary":  (PHOSPHOR["thinking"], 0.55),
}

ROW_LINK = "ayra-row:"
APPROVE_LINK = "ayra-approve:"


def _colour(rgb, alpha):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], alpha)


def _font(size):
    return NSFont.monospacedSystemFontOfSize_weight_(size, NSFontWeightRegular)


def _paragraph(gap_after=ROW_GAP, hanging=True):
    """Body text hangs in a column to the right of the label gutter.

    The gutter used to be a separate `drawWithRect:` at x=PAD. In a text view
    the same shape comes from one tab stop plus a head indent, which keeps the
    label and its message in a single selectable run — select a reply and you
    get the reply, not a rectangle of pixels.

    `hanging` is the label line, whose first line starts in the gutter. A tool's
    output contains its own newlines, and every one of those starts a fresh
    paragraph — given the label indent they fell back to the left margin and
    broke out of the body column. Those runs ask for hanging=False so their
    first line lands in the body column like their continuations.
    """
    style = NSMutableParagraphStyle.alloc().init()
    style.setLineBreakMode_(NSLineBreakByWordWrapping)
    style.setFirstLineHeadIndent_(PAD if hanging else PAD + LABEL_W)
    style.setHeadIndent_(PAD + LABEL_W)
    style.setTailIndent_(-PAD)
    style.setParagraphSpacing_(gap_after)
    style.setTabStops_([NSTextTab.alloc().initWithTextAlignment_location_options_(
        NSLeftTextAlignment, PAD + LABEL_W, {})])
    return style


def _run(text, *, size=FONT_PT, rgb=PHOSPHOR["idle"], alpha=1.0, style=None,
         link=None, background=None, font=None):
    attrs = {NSFontAttributeName: font or _font(size),
             NSForegroundColorAttributeName: _colour(rgb, alpha),
             NSParagraphStyleAttributeName: style or _paragraph()}
    if link is not None:
        attrs[NSLinkAttributeName] = link
    if background is not None:
        attrs[NSBackgroundColorAttributeName] = _colour(rgb, background)
    return NSAttributedString.alloc().initWithString_attributes_(str(text), attrs)


def _style_for(event, state="idle"):
    if event["kind"] == "reply":
        return PHOSPHOR.get(state, PHOSPHOR["idle"]), 1.0
    if event["kind"] == "tool" and event["status"] == "error":
        return PHOSPHOR["error"], 0.95
    return STYLE.get(event["kind"], (PHOSPHOR["idle"], 1.0))


def _thumbnail(path, cache):
    if path not in cache:
        cache[path] = NSImage.alloc().initWithContentsOfFile_(path)
    return cache[path]


def _conversation_row(out, label, head, rgb, label_rgb, alpha, reply):
    """One gutter, even for wrapped list items. No HTML or remote resources."""
    if reply:
        blocks = list(answer_layout.paragraphs(head))
    else:
        blocks = [answer_layout.Paragraph(((line, "body"),)) for line in head.split("\n")]
    if not blocks:
        blocks = [answer_layout.Paragraph(((head, "body"),))]
    for i, block in enumerate(blocks):
        style = _paragraph(0 if block.kind == "code" else 6, hanging=(i == 0))
        style.setLineSpacing_(2.0)
        if block.kind == "item":
            style.setHeadIndent_(PAD + LABEL_W + 13.0)
        if not i:
            out.appendAttributedString_(_run(
                f"{label}\t", rgb=label_rgb, alpha=alpha * 0.8, style=style,
                font=NSFont.systemFontOfSize_weight_(10.0, NSFontWeightSemibold)))
        for text, role in block.runs:
            if role == "code":
                font = _font(12)
            else:
                weight = NSFontWeightSemibold if role == "bold" else NSFontWeightRegular
                font = NSFont.systemFontOfSize_weight_(14 if block.kind == "heading" else 13, weight)
            out.appendAttributedString_(_run(
                text, font=font, rgb=rgb, alpha=alpha * (0.65 if role == "bullet" else 1),
                style=style))
        if i < len(blocks) - 1:
            out.appendAttributedString_(_run("\n", rgb=rgb, alpha=alpha, style=style))


def build_attributed(events, *, state="idle", expanded=(), thumbs=None, text_rgb=None):
    """The whole transcript as one attributed string.

    Kept a module function, not a method, so it can be built and asserted on
    without an NSView, a window or a run loop.
    """
    thumbs = {} if thumbs is None else thumbs
    expanded = set(expanded)
    out = NSMutableAttributedString.alloc().init()
    for index, event in enumerate(events):
        head, detail = tx.row_parts(event, expanded=index in expanded)
        rgb, alpha = _style_for(event, state)
        if text_rgb is not None:
            rgb = text_rgb
        label_rgb = rgb
        link = f"{ROW_LINK}{index}" if tx.is_expandable(event) else None
        label = tx.row_label(event) or ""
        if event["kind"] in ("reply", "user"):
            _conversation_row(out, label, head, rgb, label_rgb, alpha, event["kind"] == "reply")
        else:
            out.appendAttributedString_(
                _run(f"{label}\t", size=LABEL_PT, rgb=label_rgb,
                     alpha=min(1.0, alpha * 0.8), link=link))
            out.appendAttributedString_(_run(head, rgb=rgb, alpha=alpha, link=link))
        if detail:
            out.appendAttributedString_(
                _run("\n" + detail, rgb=rgb, alpha=alpha * DETAIL_DIM, link=link,
                     style=_paragraph(hanging=False)))
        for att in event.get("attachments") or []:
            out.appendAttributedString_(_attachment_run(att, rgb, alpha, thumbs))
        if event["kind"] == "tool" and event["status"] == "awaiting":
            buttons = _paragraph(hanging=False)
            out.appendAttributedString_(_run("\n", rgb=rgb, alpha=alpha, style=buttons))
            for title, action in (("Run", "run"), ("Skip", "skip")):
                out.appendAttributedString_(
                    _run(f" {title} ", size=LABEL_PT + 1, rgb=rgb, alpha=1.0,
                         link=f"{APPROVE_LINK}{event['call_id']}:{action}",
                         background=0.18, style=buttons))
                out.appendAttributedString_(
                    _run("  ", rgb=rgb, alpha=alpha, style=buttons))
        out.appendAttributedString_(_run("\n", rgb=rgb, alpha=alpha))
    if out.length():
        out.deleteCharactersInRange_(NSMakeRange(out.length() - 1, 1))
    return out


def _attachment_run(att, rgb, alpha, thumbs):
    """One sent attachment under its user message.

    An image becomes a real NSTextAttachment, so it is part of the text and
    travels with a copy; anything else stays a `[file]` line.
    """
    line = NSMutableAttributedString.alloc().init()
    body = _paragraph(hanging=False)
    line.appendAttributedString_(_run("\n", rgb=rgb, alpha=alpha, style=body))
    text = f"{att['name']} ({attachments.format_size(att['size'])})"
    image = _thumbnail(att["path"], thumbs) if att["kind"] == "image" else None
    if image is not None:
        attachment = NSTextAttachment.alloc().init()
        image.setSize_(NSMakeSize(THUMB_PT, THUMB_PT))
        attachment.setImage_(image)
        glyph = NSMutableAttributedString.alloc().initWithAttributedString_(
            NSAttributedString.attributedStringWithAttachment_(attachment))
        glyph.addAttribute_value_range_(
            NSParagraphStyleAttributeName, body, NSMakeRange(0, glyph.length()))
        line.appendAttributedString_(glyph)
        line.appendAttributedString_(_run(" ", rgb=rgb, alpha=alpha, style=body))
    else:
        text = "[file] " + text
    line.appendAttributedString_(
        _run(text, size=FONT_PT - 2, rgb=rgb, alpha=alpha * DETAIL_DIM, style=body))
    return line


def measure_height(attributed, width):
    """Height `attributed` needs at `width`, using a throwaway layout stack.

    A separate stack on purpose: sizing the bubble must never disturb the live
    view's own layout, selection or scroll position.
    """
    text_w = max(40.0, width)
    storage = NSTextStorage.alloc().initWithAttributedString_(attributed)
    container = NSTextContainer.alloc().initWithContainerSize_(
        NSMakeSize(text_w, 1e6))
    container.setLineFragmentPadding_(0.0)
    manager = NSLayoutManager.alloc().init()
    manager.addTextContainer_(container)
    storage.addLayoutManager_(manager)
    manager.glyphRangeForTextContainer_(container)
    return manager.usedRectForTextContainer_(container).size.height


class WaitingDots:
    """A small, non-interactive status row, outside the transcript and model."""
    HEIGHT = 22

    def __init__(self, parent):
        self.view = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, 90, self.HEIGHT))
        self.view.setWantsLayer_(True)
        self.view.setHidden_(True)
        label = NSTextField.labelWithString_("Ayra")
        label.setFont_(NSFont.systemFontOfSize_weight_(10, NSFontWeightSemibold))
        label.setTextColor_(NSColor.colorWithWhite_alpha_(1, 0.78))
        label.setAccessibilityLabel_("Ayra is working")
        label.setFrame_(NSMakeRect(0, 3, LABEL_W, 16))
        self.view.addSubview_(label)
        self.layers = []
        self.animating = False
        for i in range(3):
            dot = CALayer.layer()
            dot.setFrame_(NSMakeRect(LABEL_W + 10 * i, 8, 5, 5))
            dot.setCornerRadius_(2.5)
            dot.setBackgroundColor_(NSColor.colorWithWhite_alpha_(1, 0.9).CGColor())
            self.view.layer().addSublayer_(dot)
            self.layers.append(dot)
        parent.addSubview_(self.view)

    def place(self, x, y, show, reduced):
        if show:
            self.view.setFrameOrigin_((x, y))
        self.view.setHidden_(not show)
        animate = show and not reduced
        if animate == self.animating:
            return
        self.animating = animate
        for i, dot in enumerate(self.layers):
            if animate:
                pulse = CAKeyframeAnimation.animationWithKeyPath_("opacity")
                pulse.setValues_([0.3, 1, 0.3, 0.3])
                pulse.setKeyTimes_([0, 0.24, 0.52, 1])
                pulse.setDuration_(1.12)
                pulse.setRepeatCount_(float("inf"))
                pulse.setBeginTime_(CACurrentMediaTime() - 1.12 + i * 0.14)
                dot.addAnimation_forKey_(pulse, "pulse")
            else:
                dot.removeAnimationForKey_("pulse")


class TranscriptView(NSTextView):
    """Set `.controller` after alloc; it supplies `transcript`, `state` and the
    set of expanded event ids."""

    # ---------- setup ----------
    def initWithFrame_(self, frame):
        # Share the exact TextKit 1 line breaks used to calculate panel height.
        storage = NSTextStorage.alloc().init()
        manager = NSLayoutManager.alloc().init()
        storage.addLayoutManager_(manager)
        container = NSTextContainer.alloc().initWithContainerSize_(
            NSMakeSize(frame.size.width, 1e7))
        manager.addTextContainer_(container)
        self = objc.super(TranscriptView, self).initWithFrame_textContainer_(frame, container)
        if self is None:
            return None
        self._text_stack = storage
        self.setEditable_(False)
        self.setSelectable_(True)                  # the whole point
        self.setRichText_(False)
        self.setImportsGraphics_(False)
        self.setDrawsBackground_(False)            # the vibrancy behind it shows
        self.setTextContainerInset_(NSMakeSize(0, PAD))
        self.textContainer().setLineFragmentPadding_(0.0)
        self.textContainer().setWidthTracksTextView_(True)
        self.setHorizontallyResizable_(False)
        self.setVerticallyResizable_(True)
        self.setMinSize_(NSMakeSize(0.0, 0.0))
        self.setMaxSize_(NSMakeSize(1e7, 1e7))
        # Selected text has to stay readable on the dark glass; the system
        # selection colour is tuned for light document windows.
        self.setSelectedTextAttributes_({
            NSBackgroundColorAttributeName: _colour(PHOSPHOR["idle"], 0.30)})
        self.setLinkTextAttributes_({})            # links keep their row colour
        self._thumbs = {}
        self._signature = None
        return self

    def isFlipped(self):
        return True                       # lay out top-down, newest at the bottom

    @objc.python_method
    def _events(self):
        controller = getattr(self, "controller", None)
        if controller is None or getattr(controller, "transcript", None) is None:
            return []
        visible = getattr(controller, "chat_visible_events", None)
        return visible if visible is not None else controller.transcript.events

    @objc.python_method
    def _state(self):
        controller = getattr(self, "controller", None)
        return getattr(controller, "state", "idle") if controller else "idle"

    @objc.python_method
    def _expanded(self):
        controller = getattr(self, "controller", None)
        return getattr(controller, "expanded_rows", set()) if controller else set()

    @objc.python_method
    def _skin(self):
        controller = getattr(self, "controller", None)
        return getattr(controller, "_skin", None) if controller else None

    @objc.python_method
    def _text_rgb(self):
        return chat_text_rgb_override(self._skin())

    @objc.python_method
    def apply_selection_theme(self):
        rgb = HELLO_KITTY_MIC_OFF_RGB if is_hellokitty_skin(self._skin()) else PHOSPHOR["idle"]
        self.setSelectedTextAttributes_({NSBackgroundColorAttributeName: _colour(rgb, 0.30)})

    @objc.python_method
    def attributed_for(self, events):
        return build_attributed(events, state=self._state(),
                                expanded=self._expanded(),
                                thumbs=getattr(self, "_thumbs", None),
                                text_rgb=self._text_rgb())

    # ---------- content ----------
    @objc.python_method
    def refresh(self):
        """Re-render only when the conversation actually changed.

        Replacing the text storage drops the selection, so doing it on every
        repaint would make selecting anything impossible while Ayra streams.
        """
        events = self._events()
        text_rgb = self._text_rgb()
        signature = (len(events), self._state(), text_rgb, tuple(sorted(self._expanded())),
                     tuple((tx.row_label(e), e["kind"],
                            tx.row_parts(e, expanded=i in self._expanded()))
                           for i, e in enumerate(events)))
        if signature == getattr(self, "_signature", None):
            return
        self._signature = signature
        self.apply_selection_theme()
        selected = self.selectedRange()
        self.textStorage().setAttributedString_(self.attributed_for(events))
        if selected.length and selected.location + selected.length <= self.string().length():
            self.setSelectedRange_(selected)

    def setNeedsDisplay_(self, flag):
        # The controller asks for a repaint whenever the transcript moves; that
        # is the hook where new content has to be folded in.
        if flag:
            try:
                self.refresh()
            except Exception:
                pass
        objc.super(TranscriptView, self).setNeedsDisplay_(flag)

    @objc.python_method
    def content_height(self, width):
        """The height of the conversation at `width`: the finished layout of the
        very text this view draws, never a second opinion about it."""
        self.refresh()
        if not self._events():
            return 1.0
        size = self.frame().size
        if abs(size.width - width) >= 0.5:
            self.setFrameSize_(NSMakeSize(width, size.height))
        manager, container = self.layoutManager(), self.textContainer()
        manager.ensureLayoutForTextContainer_(container)
        return manager.usedRectForTextContainer_(container).size.height + 2 * PAD

    @objc.python_method
    def content_height_for(self, events, width):
        """The height `events` need at `width` — measured without touching the
        view's own layout, so a collapse target can be sized before the fold."""
        if not events:
            return 1.0
        return measure_height(self.attributed_for(events), width) + 2 * PAD

    # ---------- interaction ----------
    def clickedOnLink_atIndex_(self, link, index):
        controller = getattr(self, "controller", None)
        if controller is None:
            return True
        target = str(link)
        if target.startswith(ROW_LINK):
            controller.toggle_row(int(target[len(ROW_LINK):]))
            return True
        if target.startswith(APPROVE_LINK):
            call_id, _, action = target[len(APPROVE_LINK):].rpartition(":")
            controller.answer_tool_approval(call_id, action == "run")
            return True
        return True

    def acceptsFirstResponder(self):
        return True

    def keyDown_(self, event):
        """Hand focus back to the input field when typing directly into the transcript."""
        controller = getattr(self, "controller", None)
        field = getattr(controller, "chat_field", None) if controller else None
        modifiers = event.modifierFlags()
        command = bool(modifiers & (1 << 20))          # NSEventModifierFlagCommand
        if field is not None and not command and self.window() is not None:
            self.window().makeFirstResponder_(field)
            field.currentEditor() and field.currentEditor().keyDown_(event)
            return
        objc.super(TranscriptView, self).keyDown_(event)

    def resetCursorRects(self):
        # Leave the side strips to ChatBubbleView's native resize cursors. The
        # text view covers those strips, so a full-bounds I-beam hid the feature
        # even though KeyablePanel could receive the drag.
        bounds = self.bounds()
        inset = cloud_controls.EDGE_PT + cloud_controls.EDGE_OUTSET
        text_rect = NSMakeRect(bounds.origin.x + inset, bounds.origin.y,
                               max(0.0, bounds.size.width - 2.0 * inset),
                               bounds.size.height)
        self.addCursorRect_cursor_(text_rect, NSCursor.IBeamCursor())

    def menuForEvent_(self, event):
        menu = objc.super(TranscriptView, self).menuForEvent_(event)
        ctrl = getattr(self, "controller", None)
        if ctrl is not None and hasattr(ctrl, "augment_text_context_menu"):
            return ctrl.augment_text_context_menu(menu)
        return menu
