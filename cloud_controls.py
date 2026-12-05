#!/usr/bin/env python3
"""The chat cloud's resize grip and its big-size controls row.

Provides edge/corner resize geometry and a compact toolbar of thinking power,
model picker, attachments, workspace selector, permissions, and Agent/Normal toggle.
"""

GRIP_PT = 18.0            # the grip's square, in the corner away from the pet
GRIP_INSET = 2.0
EDGE_PT = 10.0            # forgiving edge-drag target; the text cursor leaves it uncovered
EDGE_OUTSET = 2.0         # ...reaching past the body's half-point inset to the window rim
TOOLBAR_H = 22.0          # the controls row, at the top of a big cloud's body
BIG_W = 380.0             # extended cloud threshold to show the controls row
BIG_H = 140.0
MIN_W = 260.0             # a resized cloud never gets smaller than this
MIN_H = 120.0
SCREEN_MARGIN = 40.0      # nor larger than the visible screen minus this
DEFAULT_W = 320.0         # chat.width_pt when nobody has resized the cloud

_CORNERS = {"above": "top-right", "right": "top-right",
            "below": "bottom-right", "left": "top-left"}
# The edge facing the pet carries the nub, which ties the cloud to Ayra: it never moves.
_PINNED = {"above": "bottom", "below": "top", "right": "left", "left": "right"}
EDGES = ("top", "bottom", "left", "right")


def grip_corner(side):
    """The body corner farthest from the pet — the edge the cloud grows from.
    `side` is where the cloud sits relative to the pet (chat_bubble.SIDES)."""
    return _CORNERS.get(side, "top-right")


def grip_rect(body, side):
    """(x, y, w, h) of the grip inside `body` (glass.body_rect's tuple)."""
    bx, by, bw, bh = (float(value) for value in body)
    corner = grip_corner(side)
    x = bx + GRIP_INSET if corner.endswith("left") else bx + bw - GRIP_INSET - GRIP_PT
    y = by + bh - GRIP_INSET - GRIP_PT if corner.startswith("bottom") else by + GRIP_INSET
    return (x, y, GRIP_PT, GRIP_PT)


def grip_hit(point, body, side):
    """Whether a click at `point` (x, y, flipped view space) is on the grip."""
    x, y, w, h = grip_rect(body, side)
    px, py = float(point[0]), float(point[1])
    return x <= px <= x + w and y <= py <= y + h


def free_edges(side):
    """The body edges a hand may drag: every edge but the one facing the pet."""
    pinned = _PINNED.get(side, "bottom")
    return tuple(edge for edge in EDGES if edge != pinned)


def resized_by(size, delta, side, handle, minimum=(MIN_W, MIN_H), maximum=(1e9, 1e9)):
    """The cloud size after dragging `handle` — an edge ("left") or a corner
    ("bottom-right") — by `delta` screen points (y grows upwards).

    The cloud is centred on the pet along one axis (chat_bubble.cloud_origin):
    x for a cloud above or below it, y for one beside it. Along that axis the
    size changes twice as fast as the cursor moves, which keeps the dragged
    edge under the cursor. The edge facing the pet never moves. Clamped to
    `minimum`, then to `maximum`.
    """
    width, height = float(size[0]), float(size[1])
    dx, dy = float(delta[0]), float(delta[1])
    edges = [edge for edge in str(handle).split("-") if edge in free_edges(side)]
    centred_x = side in ("above", "below")
    fx, fy = (2.0, 1.0) if centred_x else (1.0, 2.0)
    if "right" in edges:
        width += fx * dx
    if "left" in edges:
        width -= fx * dx
    if "top" in edges:
        height += fy * dy
    if "bottom" in edges:
        height -= fy * dy
    width = min(max(width, float(minimum[0])), float(maximum[0]))
    height = min(max(height, float(minimum[1])), float(maximum[1]))
    return (width, height)


def resized(size, delta, side, minimum=(MIN_W, MIN_H), maximum=(1e9, 1e9)):
    """The cloud size after dragging its grip by `delta` screen points — the
    grip's corner is resized_by's two-edge case."""
    return resized_by(size, delta, side, grip_corner(side), minimum, maximum)


def _inside(point, rect):
    x, y, w, h = rect
    return x <= point[0] <= x + w and y <= point[1] <= y + h


def _minus(rect, hole):
    """`rect` without `hole`, as at most four rects that do not overlap."""
    x, y, w, h = rect
    hx, hy, hw, hh = (float(value) for value in hole)
    left, top = max(x, hx), max(y, hy)                   # flipped: top is the smaller y
    right, bottom = min(x + w, hx + hw), min(y + h, hy + hh)
    if left >= right or top >= bottom:
        return [rect]
    pieces = []
    if top > y:
        pieces.append((x, y, w, top - y))
    if bottom < y + h:
        pieces.append((x, bottom, w, y + h - bottom))
    if left > x:
        pieces.append((x, top, left - x, bottom - top))
    if right < x + w:
        pieces.append((right, top, x + w - right, bottom - top))
    return pieces


def _without(rects, holes):
    for hole in holes:
        rects = [piece for rect in rects for piece in _minus(rect, hole)]
    return rects


def resize_zones(body, side, blocked=()):
    """[(rect, handle)]: where a press resizes the cloud, and which handle it
    takes, in the cloud view's flipped space (2026-11-23).

    Priority order: the grip's square, then each corner where two free edges
    meet (diagonal), then an EDGE_PT strip inside every free edge. Each zone
    is cut out of the ones before it, and the controls in `blocked` (input
    field, controls row, mic chip) are cut out of all of them — so the zones
    never overlap, the cursor rects built from them never fight, and a
    control always keeps its click.
    """
    bx, by, bw, bh = (float(value) for value in body)
    reach = EDGE_PT + EDGE_OUTSET
    strips = {"top": (bx - EDGE_OUTSET, by - EDGE_OUTSET, bw + 2.0 * EDGE_OUTSET, reach),
              "bottom": (bx - EDGE_OUTSET, by + bh - EDGE_PT, bw + 2.0 * EDGE_OUTSET, reach),
              "left": (bx - EDGE_OUTSET, by - EDGE_OUTSET, reach, bh + 2.0 * EDGE_OUTSET),
              "right": (bx + bw - EDGE_PT, by - EDGE_OUTSET, reach, bh + 2.0 * EDGE_OUTSET)}
    free = free_edges(side)
    candidates = [(grip_rect(body, side), grip_corner(side))]
    for vertical in ("top", "bottom"):
        for horizontal in ("left", "right"):
            if vertical in free and horizontal in free:
                corner = (strips[horizontal][0], strips[vertical][1], reach, reach)
                candidates.append((corner, f"{vertical}-{horizontal}"))
    candidates += [(strips[edge], edge) for edge in free]
    zones, taken = [], []
    for rect, handle in candidates:
        for piece in _without(_without([rect], taken), blocked):
            zones.append((piece, handle))
        taken.append(rect)
    return zones


def handle_at(point, body, side, blocked=()):
    """The handle a press at `point` (x, y in the cloud view's flipped space)
    takes — "bottom-right", "left", ... — or None. The edge facing the pet,
    the middle of the cloud and every control in `blocked` take nothing."""
    point = (float(point[0]), float(point[1]))
    for rect, handle in resize_zones(body, side, blocked):
        if _inside(point, rect):
            return handle
    return None


def max_size(visible_frame):
    """The largest cloud the visible screen (NSScreen.visibleFrame) allows."""
    _, _, width, height = visible_frame
    return (float(width) - SCREEN_MARGIN, float(height) - SCREEN_MARGIN)


def is_big(width, height):
    """Whether the cloud is big enough to carry the controls row."""
    return float(width) >= BIG_W and float(height) >= BIG_H


# ---------- the controls row's choices ----------
EFFORT_LEVELS = {
    "anthropic": ("low", "medium", "high", "max"),
    "openai": ("low", "medium", "high", "max"),
    "gemini": ("low", "medium", "high", "max"),
    "deepseek": ("low", "medium", "high", "max"),
    "openrouter": ("low", "medium", "high", "max"),
    "glm": ("low", "medium", "high", "max"),
    "custom": ("low", "medium", "high", "max"),
    "ollama": ("low", "medium", "high", "max"),
}
DEFAULT_EFFORT = {
    "anthropic": "medium",
    "openai": "medium",
    "gemini": "medium",
    "deepseek": "high",
    "openrouter": "medium",
    "glm": "low",
    "custom": "medium",
    "ollama": "medium",
}
EFFORT_TITLES = {"low": "Low — quick", "medium": "Medium",
                 "high": "High — thorough", "max": "Max — deepest, slowest"}
_EFFORT_SYMBOLS = {"low": "gauge.with.dots.needle.0percent",
                   "medium": "gauge.with.dots.needle.33percent",
                   "high": "gauge.with.dots.needle.67percent",
                   "max": "gauge.with.dots.needle.100percent"}
_EFFORT_LABELS = {"low": "low", "medium": "med", "high": "high", "max": "max"}

MODEL_CHOICES = (
    ("anthropic", "claude-sonnet-4-5", "Claude Sonnet 4.5"),
    ("anthropic", "claude-opus-4-1", "Claude Opus 4.1"),
    ("openai", "gpt-4.1", "GPT-4.1"),
    ("openai", "gpt-4o", "GPT-4o"),
    ("gemini", "gemini-2.5-pro", "Gemini 2.5 Pro"),
    ("gemini", "gemini-2.5-flash", "Gemini 2.5 Flash"),
    ("deepseek", "deepseek-chat", "DeepSeek Chat"),
    ("deepseek", "deepseek-reasoner", "DeepSeek Reasoner"),
    ("openrouter", "anthropic/claude-sonnet-4.5", "OpenRouter · Claude Sonnet"),
    ("glm", "glm-4.5", "GLM-4.5"),
)


def effort_levels(provider):
    return EFFORT_LEVELS.get(provider, ())


def current_effort(provider, configured):
    levels = effort_levels(provider)
    if not levels:
        return None
    value = str(configured or "").strip().lower()
    return value if value in levels else DEFAULT_EFFORT[provider]


def effort_symbol(level):
    return _EFFORT_SYMBOLS.get(level, "brain")


def effort_label(level):
    return _EFFORT_LABELS.get(level, "—")


def model_choices(model_cfg, has_key):
    """[(provider, model, label, checked)] for the model menu."""
    import providers
    rows = []
    seen = set()
    for pid, model, label in MODEL_CHOICES:
        if has_key(pid) and (pid, model) not in seen:
            rows.append((pid, model, label))
            seen.add((pid, model))
    for entry in providers.PROVIDERS:
        pid = entry["id"]
        if pid in ("ollama", "custom"):
            continue
        if entry["needs_key"] and not has_key(pid):
            continue
        default_model = entry.get("default_model") or ""
        if default_model and (pid, default_model) not in seen:
            rows.append((pid, default_model, f"{entry['label']} · {default_model}"))
            seen.add((pid, default_model))
    local = str(model_cfg.get("fallback_model") or "")
    if model_cfg.get("provider") == "ollama":
        local = str(model_cfg.get("model_name") or local)
    if not local:
        local = providers.provider_by_id("ollama").get("default_model") or ""
    if local and ("ollama", local) not in seen:
        rows.append(("ollama", local, f"Local · {local}"))
        seen.add(("ollama", local))
    current = (str(model_cfg.get("provider") or ""), str(model_cfg.get("model_name") or ""))
    if all(current) and current not in seen:
        rows.insert(0, (current[0], current[1], f"{current[1]} (current)"))
    return [(pid, model, label, (pid, model) == current) for pid, model, label in rows]


def setup_provider_choices(has_key):
    """[(provider, default_model, label)] for providers needing an API key or endpoint URL."""
    import providers
    rows = []
    for entry in providers.PROVIDERS:
        pid = entry["id"]
        if pid == "custom":
            rows.append((pid, entry.get("default_model") or "gpt-4o-mini",
                         "Custom (OpenAI-compatible)…"))
            continue
        default_model = entry.get("default_model") or ""
        if entry.get("needs_key") and default_model and not has_key(pid):
            rows.append((pid, default_model, f"{entry['label']} · {default_model} (set API key…)"))
    return rows


def mode_label(chat_only):
    return "Normal" if chat_only else "Agent"


def mode_symbol(chat_only):
    return "bubble.left.and.bubble.right" if chat_only else "wand.and.stars"


EASE_OUT = (0.23, 1.0, 0.32, 1.0)
REVEAL_SECONDS = 0.22
REVEAL_STAGGER_S = 0.011
REVEAL_SLIDE_Y = 16.0
REVEAL_SUPPORT_SLIDE_Y = 11.0
REVEAL_MODE_SLIDE_Y = 13.0
REVEAL_SLIDE_X = -10.0
REVEAL_DISTANCE = REVEAL_SLIDE_Y
REVEAL_SCALE_FROM = 0.94
REVEAL_CURVE = EASE_OUT
REVEAL_KEY = "cloudControlsReveal"

CONCEAL_SECONDS = 0.15
CONCEAL_STAGGER_S = 0.008
CONCEAL_CURVE = EASE_OUT
CONCEAL_KEY = "cloudControlsConceal"

PRESS_SCALE = 0.95
PRESS_DOWN_SECONDS = 0.10
PRESS_UP_SECONDS = 0.15
PRESS_KEY = "cloudControlPress"


class ToolbarTween:
    """Smooth cubic ease-out drawer transition between 0 and TOOLBAR_H.

    When the cloud crosses the 420x360 threshold, the controls shelf glides open
    (pushing the input strip down smoothly over REVEAL_SECONDS) instead of
    snapping 22 pt in a single frame. Interruptible: reversing mid-flight starts
    from the live interpolated value.
    """

    def __init__(self, start, end, duration=REVEAL_SECONDS, now=None):
        import time as _time
        self.start = float(start)
        self.end = float(end)
        self.duration = float(duration)
        self._began = _time.time() if now is None else float(now)

    def _t(self, now):
        if self.duration <= 0:
            return 1.0
        return min(1.0, max(0.0, (float(now) - self._began) / self.duration))

    def value(self, now):
        t = self._t(now)
        eased = 1.0 - (1.0 - t) ** 3       # strong ease-out
        return self.start + (self.end - self.start) * eased

    def finished(self, now):
        return (float(now) - self._began) >= self.duration - 1e-9

    def retarget(self, end, duration=None, now=None):
        import time as _time
        now = _time.time() if now is None else float(now)
        self.start = self.value(now)
        self.end = float(end)
        if duration is not None:
            self.duration = float(duration)
        self._began = now


def stagger_delays(count, step=REVEAL_STAGGER_S):
    """Non-uniform decelerating stagger delays for an organic cascade."""
    n = max(0, int(count))
    if n <= 1:
        return (0.0,) * n
    spread = (n - 1) * float(step)
    return tuple(spread * (1.0 - (1.0 - i / (n - 1)) ** 1.6) for i in range(n))


def conceal_total_seconds(count=8):
    """Total duration until the last reverse-staggered control finishes sliding out."""
    return CONCEAL_SECONDS + max(0, int(count) - 1) * CONCEAL_STAGGER_S


def workspace_label(path):
    """Short folder badge for an active coding workspace, or '' when unset."""
    import os
    text = str(path or "").strip().rstrip(os.sep)
    if not text:
        return ""
    return os.path.basename(text) or text


# ---------- AppKit half ----------
import objc
from AppKit import (
    NSButton, NSColor, NSFont, NSFontAttributeName, NSFontWeightRegular,
    NSForegroundColorAttributeName, NSImage, NSImageLeft, NSImageOnly, NSImageSymbolConfiguration,
    NSLineBreakByTruncatingTail, NSMakeRect, NSView, NSWorkspace,
)
from Foundation import NSAttributedString, NSValue
from Quartz import (
    CABasicAnimation, CAAnimationGroup, CACurrentMediaTime,
    CAMediaTimingFunction, CATransform3DIdentity, CATransform3DMakeTranslation,
    CATransform3DScale, CATransform3DTranslate,
    kCAFillModeBackwards, kCAFillModeBoth, kCAFillModeForwards,
)

FONT_PT = 10.5
SYMBOL_PT = 11.0
BUTTON_H = 20.0
BUTTON_GAP = 10.0
ICON_BUTTON_W = 24.0
ICON_BUTTON_GAP = 3.0


_SYMBOL_FALLBACKS = {
    "gauge.with.dots.needle.0percent": "speedometer",
    "gauge.with.dots.needle.33percent": "speedometer",
    "gauge.with.dots.needle.67percent": "speedometer",
    "gauge.with.dots.needle.100percent": "speedometer",
    "plus.bubble": "plus.circle",
    "checkmark.shield": "shield",
    "lock.shield": "shield",
    "wand.and.stars": "sparkles",
    "bubble.left.and.bubble.right": "ellipsis.bubble",
}


def _symbol(name, fallback="circle"):
    """An SF Symbol at the row's size, or a macOS 11+ fallback when missing."""
    alt = _SYMBOL_FALLBACKS.get(name, fallback)
    image = (NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
             or NSImage.imageWithSystemSymbolName_accessibilityDescription_(alt, None)
             or NSImage.imageWithSystemSymbolName_accessibilityDescription_(fallback, None))
    if image is None:
        return None
    config = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
        SYMBOL_PT, NSFontWeightRegular)
    return image.imageWithSymbolConfiguration_(config)


def _centered_scale_transform(bounds, scale):
    """Scale `bounds` around its center without disturbing layer anchorPoint."""
    cx = float(bounds.origin.x) + float(bounds.size.width) * 0.5
    cy = float(bounds.origin.y) + float(bounds.size.height) * 0.5
    t = CATransform3DMakeTranslation(cx, cy, 0.0)
    t = CATransform3DScale(t, float(scale), float(scale), 1.0)
    return CATransform3DTranslate(t, -cx, -cy, 0.0)


class ToolbarButton(NSButton):
    """Toolbar button with tactile pointer-down scale(0.95) press feedback."""

    def mouseDown_(self, event):
        layer = self.layer()
        reduced = bool(NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion())
        if self.isEnabled() and layer is not None:
            timing = CAMediaTimingFunction.functionWithControlPoints____(*EASE_OUT)
            if reduced:
                down = CABasicAnimation.animationWithKeyPath_("opacity")
                down.setFromValue_(1.0)
                down.setToValue_(0.72)
            else:
                pressed = _centered_scale_transform(self.bounds(), PRESS_SCALE)
                down = CABasicAnimation.animationWithKeyPath_("transform")
                down.setFromValue_(NSValue.valueWithCATransform3D_(CATransform3DIdentity))
                down.setToValue_(NSValue.valueWithCATransform3D_(pressed))
            down.setDuration_(PRESS_DOWN_SECONDS)
            down.setTimingFunction_(timing)
            down.setFillMode_(kCAFillModeForwards)
            down.setRemovedOnCompletion_(False)
            layer.addAnimation_forKey_(down, PRESS_KEY)
        try:
            objc.super(ToolbarButton, self).mouseDown_(event)
        finally:
            if self.isEnabled() and layer is not None:
                timing = CAMediaTimingFunction.functionWithControlPoints____(*EASE_OUT)
                if reduced:
                    up = CABasicAnimation.animationWithKeyPath_("opacity")
                    up.setFromValue_(0.72)
                    up.setToValue_(1.0)
                else:
                    pressed = _centered_scale_transform(self.bounds(), PRESS_SCALE)
                    up = CABasicAnimation.animationWithKeyPath_("transform")
                    up.setFromValue_(NSValue.valueWithCATransform3D_(pressed))
                    up.setToValue_(NSValue.valueWithCATransform3D_(CATransform3DIdentity))
                    layer.setTransform_(CATransform3DIdentity)
                up.setDuration_(PRESS_UP_SECONDS)
                up.setTimingFunction_(timing)
                layer.addAnimation_forKey_(up, PRESS_KEY)


class CloudControls(NSView):
    """The expanded cloud's model and coding controls."""

    def initWithFrame_(self, frame):
        self = objc.super(CloudControls, self).initWithFrame_(frame)
        if self is None:
            return None
        self.controller = None
        self._concealing = False
        self.setWantsLayer_(True)
        self.effort_button = self._button(b"cloudEffortMenu:")
        self.model_button = self._button(b"cloudModelMenu:")
        self.model_button.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
        self.mode_button = self._button(b"cloudToggleMode:")
        self.attach_button = self._button(b"cloudAttach:")
        self.workspace_button = self._button(b"cloudWorkspaceMenu:")
        self.permission_button = self._button(b"cloudPermissionMenu:")
        self.new_chat_button = self._button(b"newConversation:")
        self.stop_button = self._button(b"cloudStop:")
        self.settings_button = self._button(b"cloudSettingsMenu:")
        self._icons = (self.attach_button, self.workspace_button,
                       self.permission_button, self.new_chat_button,
                       self.stop_button, self.settings_button)
        return self

    def isFlipped(self):
        return True

    @objc.python_method
    def _button(self, action):
        button = ToolbarButton.alloc().initWithFrame_(NSMakeRect(0, 0, 60, BUTTON_H))
        button.setWantsLayer_(True)
        button.setBordered_(False)
        button.setImagePosition_(NSImageLeft)
        button.setAction_(action)
        self.addSubview_(button)
        return button

    @objc.python_method
    def bind(self, controller):
        self.controller = controller
        for button in (self.effort_button, self.model_button, self.mode_button, *self._icons):
            button.setTarget_(controller)

    @objc.python_method
    def _ordered_buttons(self):
        return (self.effort_button, self.model_button, *self._icons, self.mode_button)

    @objc.python_method
    def _slide_distance_y(self, button, flipped):
        """Lead controls travel further than support icons to vary wave energy."""
        if button in (self.effort_button, self.model_button):
            dist = REVEAL_SLIDE_Y
        elif button is self.mode_button:
            dist = REVEAL_MODE_SLIDE_Y
        else:
            dist = REVEAL_SUPPORT_SLIDE_Y
        return -dist if flipped else dist

    @objc.python_method
    def concealing(self):
        return bool(getattr(self, "_concealing", False))

    @objc.python_method
    def _clear_motion_keys(self, *keys):
        if self.layer() is not None:
            for key in keys:
                self.layer().removeAnimationForKey_(key)
        for button in self._ordered_buttons():
            if button.layer() is not None:
                for key in keys:
                    button.layer().removeAnimationForKey_(key)

    @objc.python_method
    def reveal(self, *, motion):
        """Slide the symbols into place with a staggered drawer cascade."""
        self._concealing = False
        self._clear_motion_keys(CONCEAL_KEY)
        self.setHidden_(False)
        if not motion:
            return
        layer = self.layer()
        superview = self.superview()
        flipped = bool(superview is not None and superview.isFlipped())
        timing = CAMediaTimingFunction.functionWithControlPoints____(*REVEAL_CURVE)

        if layer is not None:
            row_fade = CABasicAnimation.animationWithKeyPath_("opacity")
            row_fade.setFromValue_(0.0)
            row_fade.setToValue_(1.0)
            row_fade.setDuration_(REVEAL_SECONDS)
            row_fade.setTimingFunction_(timing)
            layer.addAnimation_forKey_(row_fade, REVEAL_KEY)

        buttons = self._ordered_buttons()
        for button, delay in zip(buttons, stagger_delays(len(buttons))):
            btn_layer = button.layer()
            if btn_layer is None:
                continue
            dy = self._slide_distance_y(button, flipped)
            fade = CABasicAnimation.animationWithKeyPath_("opacity")
            fade.setFromValue_(0.0)
            fade.setToValue_(1.0)
            slide_y = CABasicAnimation.animationWithKeyPath_("position.y")
            slide_y.setFromValue_(dy)
            slide_y.setToValue_(0.0)
            slide_y.setAdditive_(True)
            slide_x = CABasicAnimation.animationWithKeyPath_("position.x")
            slide_x.setFromValue_(REVEAL_SLIDE_X)
            slide_x.setToValue_(0.0)
            slide_x.setAdditive_(True)
            scale = CABasicAnimation.animationWithKeyPath_("transform.scale")
            scale.setFromValue_(REVEAL_SCALE_FROM)
            scale.setToValue_(1.0)
            for anim in (fade, slide_y, slide_x, scale):
                anim.setDuration_(REVEAL_SECONDS)
            group = CAAnimationGroup.animation()
            group.setAnimations_([fade, slide_y, slide_x, scale])
            group.setDuration_(REVEAL_SECONDS)
            group.setTimingFunction_(timing)
            if delay > 0.0:
                group.setBeginTime_(
                    btn_layer.convertTime_fromLayer_(CACurrentMediaTime(), None) + delay)
                group.setFillMode_(kCAFillModeBackwards)
            btn_layer.addAnimation_forKey_(group, REVEAL_KEY)

    @objc.python_method
    def conceal(self, *, motion=False):
        """Reverse-stagger slide-out into the top bezel, or hide immediately."""
        if not motion:
            self._concealing = False
            self.setHidden_(True)
            self._clear_motion_keys(REVEAL_KEY, CONCEAL_KEY)
            return
        if self.isHidden() or self.concealing():
            return
        self._concealing = True
        self._clear_motion_keys(REVEAL_KEY)
        layer = self.layer()
        superview = self.superview()
        flipped = bool(superview is not None and superview.isFlipped())
        timing = CAMediaTimingFunction.functionWithControlPoints____(*CONCEAL_CURVE)
        buttons = self._ordered_buttons()

        if layer is not None:
            row_fade = CABasicAnimation.animationWithKeyPath_("opacity")
            row_fade.setFromValue_(1.0)
            row_fade.setToValue_(0.0)
            row_fade.setDuration_(conceal_total_seconds(len(buttons)))
            row_fade.setTimingFunction_(timing)
            row_fade.setFillMode_(kCAFillModeForwards)
            row_fade.setRemovedOnCompletion_(False)
            layer.addAnimation_forKey_(row_fade, CONCEAL_KEY)

        for button, delay in zip(reversed(buttons),
                                 stagger_delays(len(buttons), step=CONCEAL_STAGGER_S)):
            btn_layer = button.layer()
            if btn_layer is None:
                continue
            dy = self._slide_distance_y(button, flipped)
            fade = CABasicAnimation.animationWithKeyPath_("opacity")
            fade.setFromValue_(1.0)
            fade.setToValue_(0.0)
            slide_y = CABasicAnimation.animationWithKeyPath_("position.y")
            slide_y.setFromValue_(0.0)
            slide_y.setToValue_(dy)
            slide_y.setAdditive_(True)
            slide_x = CABasicAnimation.animationWithKeyPath_("position.x")
            slide_x.setFromValue_(0.0)
            slide_x.setToValue_(REVEAL_SLIDE_X)
            slide_x.setAdditive_(True)
            scale = CABasicAnimation.animationWithKeyPath_("transform.scale")
            scale.setFromValue_(1.0)
            scale.setToValue_(REVEAL_SCALE_FROM)
            for anim in (fade, slide_y, slide_x, scale):
                anim.setDuration_(CONCEAL_SECONDS)
            group = CAAnimationGroup.animation()
            group.setAnimations_([fade, slide_y, slide_x, scale])
            group.setDuration_(CONCEAL_SECONDS)
            group.setTimingFunction_(timing)
            group.setFillMode_(kCAFillModeBoth if delay > 0.0 else kCAFillModeForwards)
            group.setRemovedOnCompletion_(False)
            if delay > 0.0:
                group.setBeginTime_(
                    btn_layer.convertTime_fromLayer_(CACurrentMediaTime(), None) + delay)
            btn_layer.addAnimation_forKey_(group, CONCEAL_KEY)

    @objc.python_method
    def finish_conceal(self):
        """Complete an in-flight conceal animation by hiding the view and cleaning up layers."""
        self.conceal(motion=False)

    @objc.python_method
    def refresh(self, state):
        """Show `state`: phosphor, effort, model_label, chat_only."""
        rgb = state["phosphor"]
        colour = NSColor.colorWithSRGBRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], 0.9)
        effort = state["effort"]
        self._show(self.effort_button, effort_symbol(effort), effort_label(effort), colour,
                   f"Thinking power: {EFFORT_TITLES.get(effort, 'not adjustable for this model')}")
        self._show(self.model_button, "cpu", f"{state['model_label']} ▾", colour,
                   f"Model: {state['model_label']} — click to switch")
        self._model_width = float(self.model_button.frame().size.width)
        chat_only = bool(state["chat_only"])
        self._show(self.mode_button, mode_symbol(chat_only), mode_label(chat_only), colour,
                   "Normal mode: chat and memory only — click for Agent mode" if chat_only
                   else "Agent mode: Ayra can act — click for Normal mode")
        workspace = state.get("workspace")
        ws_name = workspace_label(workspace)
        policy = state.get("permission", "auto")
        policy_label = {"auto": "Auto", "ask": "Ask before writes",
                        "readonly": "Read-only"}[policy]
        self._icon(self.attach_button, "paperclip", "Attach files", colour)
        self._icon(self.workspace_button, "folder.fill" if workspace else "folder",
                   f"Workspace: {ws_name} ({workspace})" if workspace else "Choose coding workspace", colour)
        self._icon(self.permission_button, {
            "auto": "shield", "ask": "checkmark.shield", "readonly": "lock.shield",
        }[policy], f"Tool permissions: {policy_label}", colour)
        self._icon(self.new_chat_button, "plus.bubble", "New conversation", colour)
        self._icon(self.stop_button, "stop.fill", "Stop current turn", colour)
        self._icon(self.settings_button, "gearshape", "AI Model & Settings", colour)
        self.set_running(bool(state.get("running")))
        self.layout_buttons()

    @objc.python_method
    def _icon(self, button, symbol, label, colour):
        button.setImage_(_symbol(symbol))
        button.setImagePosition_(NSImageOnly)
        button.setContentTintColor_(colour)
        button.setToolTip_(label)
        button.setAccessibilityLabel_(label)

    @objc.python_method
    def set_running(self, running):
        if bool(self.stop_button.isEnabled()) != running:
            self.stop_button.setEnabled_(running)
        for button in (self.workspace_button, self.new_chat_button):
            if bool(button.isEnabled()) == running:
                button.setEnabled_(not running)

    @objc.python_method
    def _show(self, button, symbol, title, colour, tip):
        image = _symbol(symbol)
        if image is not None:
            button.setImage_(image)
        button.setContentTintColor_(colour)
        font = NSFont.monospacedSystemFontOfSize_weight_(FONT_PT, NSFontWeightRegular)
        button.setAttributedTitle_(NSAttributedString.alloc().initWithString_attributes_(
            f" {title}", {NSFontAttributeName: font, NSForegroundColorAttributeName: colour}))
        button.setToolTip_(tip)
        button.sizeToFit()

    @objc.python_method
    def layout_buttons(self):
        """Thinking and model from the left, the mode switch at the right end."""
        width = float(self.bounds().size.width)
        effort_w = float(self.effort_button.frame().size.width)
        mode_w = float(self.mode_button.frame().size.width)
        model_x = effort_w + BUTTON_GAP
        mode_x = width - mode_w
        icons_w = len(self._icons) * (ICON_BUTTON_W + ICON_BUTTON_GAP)
        icons_x = mode_x - icons_w
        model_w = min(self._model_width, max(0.0, icons_x - BUTTON_GAP - model_x))
        self.effort_button.setFrame_(NSMakeRect(0.0, 0.0, effort_w, BUTTON_H))
        self.model_button.setFrame_(NSMakeRect(model_x, 0.0, model_w, BUTTON_H))
        for offset, button in enumerate(self._icons):
            x = icons_x + offset * (ICON_BUTTON_W + ICON_BUTTON_GAP)
            button.setFrame_(NSMakeRect(x, 0.0, ICON_BUTTON_W, BUTTON_H))
        self.mode_button.setFrame_(NSMakeRect(mode_x, 0.0, mode_w, BUTTON_H))
