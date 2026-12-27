#!/usr/bin/env python3
"""The interactive chat cloud opened by a left-click on the pet.

choose_bubble_side/is_click/ChatState/resolve_state are pure geometry and timing —
no AppKit types anywhere — so they're unit tested with plain tuples.
ChatBubbleView (Task 9) is the AppKit half, built the same way the existing
transcript BubbleView in ayra_pet_mac.py already is.
"""
import math
import time

SIDES = ("above", "below", "right", "left")
CLICK_MOVE_THRESHOLD = 4.0   # pt — below this, mouseUp counts as a click, not a drag


def cloud_origin(pet_rect, cloud_size, side, gap):
    """Where the cloud's bottom-left corner goes for a given side.

    This is the candidate table :func:`choose_bubble_side` picks from, pulled
    out so a Cmd-drag can run it backwards — see :func:`pet_origin_for_cloud`.
    """
    px, py, pw, ph = pet_rect
    cw, ch = cloud_size
    cx = px + pw / 2.0
    if side == "below":
        return (cx - cw / 2.0, py - gap - ch)
    if side == "right":
        return (px + pw + gap, py + ph / 2.0 - ch / 2.0)
    if side == "left":
        return (px - gap - cw, py + ph / 2.0 - ch / 2.0)
    return (cx - cw / 2.0, py + ph + gap)                  # "above"


def pet_origin_for_cloud(origin, cloud_size, side, pet_size, gap):
    """Inverse of :func:`cloud_origin`: given where the cloud's bottom-left
    should land, the pet origin that puts it there on that side.

    Dragging the cloud moves the pet, not the cloud — the pet stays the single
    source of truth and place_chat() re-derives the cloud from it, so the two
    cannot drift out of sync.
    """
    ox, oy = origin
    cw, ch = cloud_size
    if side == "below":
        return (ox + cw / 2.0 - pet_size / 2.0, oy + gap + ch)
    if side == "right":
        return (ox - pet_size - gap, oy + ch / 2.0 - pet_size / 2.0)
    if side == "left":
        return (ox + gap + cw, oy + ch / 2.0 - pet_size / 2.0)
    return (ox + cw / 2.0 - pet_size / 2.0, oy - pet_size - gap)   # "above"


def _clamp_origin(origin, cloud_size, visible_frame):
    """Clamp `origin` so a cloud of `cloud_size` stays inside `visible_frame`."""
    ox, oy = origin
    cw, ch = cloud_size
    vx, vy, vw, vh = visible_frame
    cx = max(vx, min(ox, vx + vw - cw)) if cw <= vw else vx
    cy = max(vy, min(oy, vy + vh - ch)) if ch <= vh else vy
    return (cx, cy)


def _rect_overlap(a, b):
    """Area of intersection between two (x, y, w, h) rectangles."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    iw = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    ih = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    return iw * ih


def choose_bubble_side(pet_rect, cloud_size, visible_frame, gap):
    """pet_rect=(x,y,w,h), cloud_size=(w,h), visible_frame=(x,y,w,h) — all AppKit
    bottom-left-origin points (visible_frame is NSScreen.visibleFrame(), which
    already excludes the menubar and the Dock).

    Tries above -> below -> right -> left, in that order; the first side whose full
    cloud rect fits inside visible_frame wins. When a wide/tall cloud cannot fit
    centred on the pet without touching a screen edge, picks the side whose
    clamped rect stays completely off the pet (zero overlap) and shifts the least
    along the separation axis — so a big cloud near a corner slides along the
    edge instead of dropping on top of Ayra's face.
    """
    px, py, pw, ph = pet_rect
    cw, ch = cloud_size
    vx, vy, vw, vh = visible_frame

    candidates = {side: cloud_origin(pet_rect, cloud_size, side, gap)
                  for side in SIDES}
    for side in SIDES:
        ox, oy = candidates[side]
        if ox >= vx and oy >= vy and ox + cw <= vx + vw and oy + ch <= vy + vh:
            return side, (ox, oy)

    best_side = "above"
    best_origin = _clamp_origin(candidates["above"], cloud_size, visible_frame)
    best_score = None
    for index, side in enumerate(SIDES):
        ox, oy = candidates[side]
        cx, cy = _clamp_origin((ox, oy), cloud_size, visible_frame)
        overlap = _rect_overlap(pet_rect, (cx, cy, cw, ch))
        sep_shift = abs(cy - oy) if side in ("above", "below") else abs(cx - ox)
        tan_shift = abs(cx - ox) if side in ("above", "below") else abs(cy - oy)
        score = (round(overlap, 2), round(sep_shift, 2), index, round(tan_shift, 2))
        if best_score is None or score < best_score:
            best_score = score
            best_side = side
            best_origin = (cx, cy)
    if best_score is not None and best_score[0] > 0:
        return "above", _clamp_origin(candidates["above"], cloud_size, visible_frame)
    return best_side, best_origin


def is_click(start, end, threshold=CLICK_MOVE_THRESHOLD):
    """start/end are (x, y) mouse locations. True if the release stayed close enough
    to count as a click rather than a drag."""
    (sx, sy), (ex, ey) = start, end
    return math.hypot(ex - sx, ey - sy) < threshold


def pet_origin_for_bubble(bubble_origin, pet_size, bubble_width, gap, extra_below=0.0):
    """Inverse of the transcript-bubble placement in PetController.place().

    place() derives the bubble from the pet:
        left   = pet.x + pet_size/2 - bubble_width/2
        bottom = pet.y + pet_size + gap (+ extra_below, when the chat cloud is open)

    Dragging the bubble has to run that backwards: given where the bubble's
    bottom-left should land, return the pet origin that puts it there. The pet
    stays the single source of truth, so the bubble never drifts out of sync.
    """
    bx, by = bubble_origin
    return (bx + bubble_width / 2.0 - pet_size / 2.0,
            by - pet_size - gap - extra_below)


class ChatState:
    """Tracks whether the pet's face shows active chat states (thinking/talking)
    or defers to the idle/base state."""

    def __init__(self, hold_seconds=5):
        self.hold_seconds = hold_seconds
        self.phase = None                # None | "thinking" | "talking"
        self._talking_since = None

    def sent(self):
        self.phase = "thinking"
        self._talking_since = None

    def replied(self, now=None):
        self.phase = "talking"
        self._talking_since = time.time() if now is None else now

    def closed(self):
        self.phase = None
        self._talking_since = None

    def active_state(self, now=None):
        """Return 'thinking'/'talking' while active chat owns the face, else None."""
        now = time.time() if now is None else now
        if self.phase == "talking" and self._talking_since is not None:
            if now - self._talking_since >= self.hold_seconds:
                self.phase = None
                self._talking_since = None
                return None
        return self.phase


def resolve_state(chat_state, base_state, now=None):
    """Return the active chat state when present, otherwise `base_state`."""
    active = chat_state.active_state(now)
    return active if active else base_state


ESC_KEY_CODE = 53   # kVK_Escape — a hardware key code, the same on every layout
CHAT_PLACEHOLDER = "Ask Ayra… (Esc stops, Esc again closes)"
STOPPING_PLACEHOLDER = "Stopping Ayra…"


def escape_action(turn_running, chat_open):
    """What Esc does in the chat cloud: "stop", "close", or None.

    A running turn is stopped first and the cloud stays open, so the stop can
    be seen landing; a second Esc then closes it. Plain "Esc closes" hid the
    cloud while the model kept thinking out of sight (live, 2026-09-13)."""
    if turn_running:
        return "stop"
    if chat_open:
        return "close"
    return None


EASE_OUT = (0.23, 1.0, 0.32, 1.0)
BUBBLE_OPEN_S = 0.18
BUBBLE_CLOSE_S = 0.13
BUBBLE_OPEN_SCALE = 0.96
BUBBLE_CLOSE_SCALE = 0.97
BUBBLE_OPEN_SHIFT = 6.0
BUBBLE_CLOSE_SHIFT = 4.0
CHAT_OPEN_KEY = "chatBubbleOpen"
CHAT_CLOSE_KEY = "chatBubbleClose"

# Bespoke "Bigger on the Inside" doorway open & fold-back close (TARDIS-only).
TARDIS_SKIN_ID = "tardis"
TARDIS_OPEN_S = 0.38
TARDIS_CLOSE_S = 0.30
TARDIS_OPEN_CURVE = (0.16, 1.0, 0.30, 1.0)
TARDIS_CLOSE_CURVE = (0.22, 1.0, 0.36, 1.0)
TARDIS_PERSPECTIVE_M34 = -1.0 / 900.0
TARDIS_CONTENT_OPEN_KEY = "tardisBubbleContentOpen"
TARDIS_CONTENT_CLOSE_KEY = "tardisBubbleContentClose"
TARDIS_PORTAL_KEY = "tardisBubblePortalGlow"


def is_tardis_skin(skin_id):
    return str(skin_id or "").strip().lower() == TARDIS_SKIN_ID


def bubble_open_duration(skin_id, *, reduce_motion=False):
    if is_tardis_skin(skin_id) and not reduce_motion:
        return TARDIS_OPEN_S
    return BUBBLE_OPEN_S


def bubble_close_duration(skin_id, *, reduce_motion=False):
    if is_tardis_skin(skin_id) and not reduce_motion:
        return TARDIS_CLOSE_S
    return BUBBLE_CLOSE_S


def tardis_open_keyframes(side):
    """4-stage keyframe choreography for TARDIS 'bigger on the inside' reveal.

    Stage 1 (0.00): narrow doorway sliver tucked at the TARDIS pointer threshold.
    Stage 2 (0.34): doorway stands tall while starting to swing open in 3D.
    Stage 3 (0.76): interior expands past the Police Box proportions (+2.2% settle).
    Stage 4 (1.00): clean resting identity transform.
    """
    if side == "below":
        return [
            {"t": 0.00, "sx": 0.24, "sy": 0.58, "axis": "x", "deg": 11.0,  "tx": 0.0,   "ty": 10.0,  "opacity": 0.0},
            {"t": 0.34, "sx": 0.56, "sy": 0.96, "axis": "x", "deg": 4.5,   "tx": 0.0,   "ty": 2.0,   "opacity": 0.92},
            {"t": 0.76, "sx": 1.022, "sy": 1.006, "axis": "x", "deg": -0.8, "tx": 0.0,  "ty": -0.5,  "opacity": 1.0},
            {"t": 1.00, "sx": 1.0,  "sy": 1.0,  "axis": "x", "deg": 0.0,   "tx": 0.0,   "ty": 0.0,   "opacity": 1.0},
        ]
    if side == "right":
        return [
            {"t": 0.00, "sx": 0.52, "sy": 0.28, "axis": "y", "deg": 11.0,  "tx": -10.0, "ty": 0.0,   "opacity": 0.0},
            {"t": 0.34, "sx": 0.94, "sy": 0.58, "axis": "y", "deg": 4.5,   "tx": -2.0,  "ty": 0.0,   "opacity": 0.92},
            {"t": 0.76, "sx": 1.006, "sy": 1.022, "axis": "y", "deg": -0.8, "tx": 0.5,  "ty": 0.0,   "opacity": 1.0},
            {"t": 1.00, "sx": 1.0,  "sy": 1.0,  "axis": "y", "deg": 0.0,   "tx": 0.0,   "ty": 0.0,   "opacity": 1.0},
        ]
    if side == "left":
        return [
            {"t": 0.00, "sx": 0.52, "sy": 0.28, "axis": "y", "deg": -11.0, "tx": 10.0,  "ty": 0.0,   "opacity": 0.0},
            {"t": 0.34, "sx": 0.94, "sy": 0.58, "axis": "y", "deg": -4.5,  "tx": 2.0,   "ty": 0.0,   "opacity": 0.92},
            {"t": 0.76, "sx": 1.006, "sy": 1.022, "axis": "y", "deg": 0.8,  "tx": -0.5,  "ty": 0.0,   "opacity": 1.0},
            {"t": 1.00, "sx": 1.0,  "sy": 1.0,  "axis": "y", "deg": 0.0,   "tx": 0.0,   "ty": 0.0,   "opacity": 1.0},
        ]
    # default: "above"
    return [
        {"t": 0.00, "sx": 0.24, "sy": 0.58, "axis": "x", "deg": -11.0, "tx": 0.0,  "ty": -10.0, "opacity": 0.0},
        {"t": 0.34, "sx": 0.56, "sy": 0.96, "axis": "x", "deg": -4.5,  "tx": 0.0,  "ty": -2.0,  "opacity": 0.92},
        {"t": 0.76, "sx": 1.022, "sy": 1.006, "axis": "x", "deg": 0.8,  "tx": 0.0,  "ty": 0.5,   "opacity": 1.0},
        {"t": 1.00, "sx": 1.0,  "sy": 1.0,  "axis": "x", "deg": 0.0,   "tx": 0.0,  "ty": 0.0,   "opacity": 1.0},
    ]


def tardis_close_keyframes(side):
    """Complementary 4-stage keyframe choreography for TARDIS doorway seal.

    Wide interior draws smoothly inward toward the threshold, compresses into
    a narrow dimensional sliver, and slips back inside the Police Box doors.
    """
    if side == "below":
        return [
            {"t": 0.00, "sx": 1.0,  "sy": 1.0,  "axis": "x", "deg": 0.0,   "tx": 0.0,   "ty": 0.0,   "opacity": 1.0},
            {"t": 0.28, "sx": 0.82, "sy": 0.98, "axis": "x", "deg": -3.5,  "tx": 0.0,   "ty": 1.5,   "opacity": 0.94},
            {"t": 0.70, "sx": 0.28, "sy": 0.72, "axis": "x", "deg": -10.5, "tx": 0.0,   "ty": 6.5,   "opacity": 0.68},
            {"t": 1.00, "sx": 0.18, "sy": 0.46, "axis": "x", "deg": -13.0, "tx": 0.0,   "ty": 11.0,  "opacity": 0.0},
        ]
    if side == "right":
        return [
            {"t": 0.00, "sx": 1.0,  "sy": 1.0,  "axis": "y", "deg": 0.0,   "tx": 0.0,   "ty": 0.0,   "opacity": 1.0},
            {"t": 0.28, "sx": 0.98, "sy": 0.82, "axis": "y", "deg": -3.5,  "tx": -1.5,  "ty": 0.0,   "opacity": 0.94},
            {"t": 0.70, "sx": 0.72, "sy": 0.28, "axis": "y", "deg": -10.5, "tx": -6.5,  "ty": 0.0,   "opacity": 0.68},
            {"t": 1.00, "sx": 0.46, "sy": 0.18, "axis": "y", "deg": -13.0, "tx": -11.0, "ty": 0.0,   "opacity": 0.0},
        ]
    if side == "left":
        return [
            {"t": 0.00, "sx": 1.0,  "sy": 1.0,  "axis": "y", "deg": 0.0,   "tx": 0.0,   "ty": 0.0,   "opacity": 1.0},
            {"t": 0.28, "sx": 0.98, "sy": 0.82, "axis": "y", "deg": 3.5,   "tx": 1.5,   "ty": 0.0,   "opacity": 0.94},
            {"t": 0.70, "sx": 0.72, "sy": 0.28, "axis": "y", "deg": 10.5,  "tx": 6.5,   "ty": 0.0,   "opacity": 0.68},
            {"t": 1.00, "sx": 0.46, "sy": 0.18, "axis": "y", "deg": 13.0,  "tx": 11.0,  "ty": 0.0,   "opacity": 0.0},
        ]
    # default: "above"
    return [
        {"t": 0.00, "sx": 1.0,  "sy": 1.0,  "axis": "x", "deg": 0.0,   "tx": 0.0,   "ty": 0.0,   "opacity": 1.0},
        {"t": 0.28, "sx": 0.82, "sy": 0.98, "axis": "x", "deg": 3.5,   "tx": 0.0,   "ty": -1.5,  "opacity": 0.94},
        {"t": 0.70, "sx": 0.28, "sy": 0.72, "axis": "x", "deg": 10.5,  "tx": 0.0,   "ty": -6.5,  "opacity": 0.68},
        {"t": 1.00, "sx": 0.18, "sy": 0.46, "axis": "x", "deg": 13.0,  "tx": 0.0,   "ty": -11.0, "opacity": 0.0},
    ]


def tardis_portal_intensity(elapsed, duration, *, opening):
    """Normalized [0.0, 1.0] light pulse intensity for the TARDIS doorway & beacon."""
    dur = float(duration)
    if dur <= 0.0:
        return 0.0
    p = float(elapsed) / dur
    if p < 0.0 or p > 1.0:
        return 0.0
    peak = 0.28 if opening else 0.56
    if p <= peak:
        return p / peak if peak > 0.0 else 1.0
    span = 1.0 - peak
    return max(0.0, (1.0 - p) / span) if span > 0.0 else 0.0


def bubble_nudge(side, distance):
    """Directional shift in AppKit non-flipped coordinates (y grows upwards):
    offset towards the pet so the bubble emerges from Ayra and retracts back."""
    d = float(distance)
    if side == "below":
        return (0.0, d)
    if side == "right":
        return (-d, 0.0)
    if side == "left":
        return (d, 0.0)
    return (0.0, -d)


def bubble_pivot(width, height, side, target=None):
    """The speech-bubble pointer tip in non-flipped Core Animation layer coords."""
    import glass as _glass
    _, _, (tx, ty) = _glass.nub_triangle(float(width), float(height), side, target=target)
    return (float(tx), float(height) - float(ty))


def _cubic_bezier_y(x, x1=0.23, y1=1.0, x2=0.32, y2=1.0):
    """Evaluate a monotonic cubic-bezier(x1, y1, x2, y2) curve at fraction x."""
    x = float(x)
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(14):
        t = 0.5 * (lo + hi)
        u = 1.0 - t
        bx = 3.0 * u * u * t * x1 + 3.0 * u * t * t * x2 + t * t * t
        if bx < x:
            lo = t
        else:
            hi = t
    t = 0.5 * (lo + hi)
    u = 1.0 - t
    return 3.0 * u * u * t * y1 + 3.0 * u * t * t * y2 + t * t * t


def height_tween_duration(start, end, mode="expand"):
    """Distance-scaled asymmetric duration: fast unfold, snappier fold."""
    delta = abs(float(end) - float(start))
    if mode == "collapse":
        return max(0.11, min(0.19, 0.09 + delta / 1100.0))
    return max(0.14, min(0.24, 0.11 + delta / 900.0))


class HeightTween:
    """Interruptible strong ease-out motion between two bubble heights.

    Pure math, driven by the existing tick_ loop — `value(now)` evaluates Emil's
    strong ease-out (0.23, 1.0, 0.32, 1.0) so hover-unfold and settle respond on
    the very first frame instead of waiting through an ease-in lead-in.
    """

    def __init__(self, start, end, duration=None, now=None, mode="expand"):
        import time as _time
        self.start = float(start)
        self.end = float(end)
        self.duration = (height_tween_duration(self.start, self.end, mode)
                         if duration is None else float(duration))
        self._began = _time.time() if now is None else float(now)

    def _t(self, now):
        if self.duration <= 0:
            return 1.0
        return min(1.0, max(0.0, (float(now) - self._began) / self.duration))

    def value(self, now):
        if self.finished(now):
            return self.end
        eased = _cubic_bezier_y(self._t(now), *EASE_OUT)
        return self.start + (self.end - self.start) * eased

    def finished(self, now):
        # 1 ns of slack: now-began on the exact boundary can land a hair short
        # in float (10.2 - 10.0 == 0.1999999999999993), and the tween must end.
        return (float(now) - self._began) >= self.duration - 1e-9

    def retarget(self, end, mode=None, duration=None, now=None):
        """Reverse or redirect mid-flight from the live interpolated height."""
        import time as _time
        now = _time.time() if now is None else float(now)
        self.start = self.value(now)
        self.end = float(end)
        self.duration = (height_tween_duration(self.start, self.end, mode or "expand")
                         if duration is None else float(duration))
        self._began = now


class GrowthTween:
    """Retargeting height motion: the value chases the newest measured target.

    `HeightTween` is a one-shot between two heights that are known up front (the
    settle/collapse motion). While a reply streams, the height that is right for
    the text is re-measured every frame and the target keeps moving, so a one-shot
    tween would either have to be restarted per token — a visible stutter — or
    land on a stale height and clip the newest line.

    So this one is stepped once per frame and can be re-aimed at any time. The
    value approaches the target exponentially (time constant `tau`), never
    overshoots in either direction, and snaps the last fraction of a point so a
    resize lands exactly on the measured height. `max_dt` clamps a long stall
    (a debugger pause, a blocked main thread) to one normal frame instead of
    teleporting the cloud.

    Pure math, driven by tick_ on the main thread — no AppKit here.
    """

    def __init__(self, start, target=None, tau=0.10, snap=0.5, now=None, max_dt=0.25):
        self.tau = float(tau)
        self.snap = float(snap)
        self.max_dt = float(max_dt)
        self.target = float(start if target is None else target)
        self._value = float(start)
        self._last = time.time() if now is None else float(now)

    def retarget(self, target):
        """Aim at a freshly measured height. The motion continues from the
        current value — no restart, no jump."""
        self.target = float(target)

    @property
    def value(self):
        return self._value

    def finished(self):
        return abs(self.target - self._value) <= self.snap

    def step(self, now):
        """Advance to `now` and return the height for this frame."""
        now = float(now)
        dt = min(self.max_dt, max(0.0, now - self._last))
        self._last = now
        gap = self.target - self._value
        if abs(gap) <= self.snap:
            self._value = self.target
        elif dt > 0.0:
            self._value += gap * (1.0 - math.exp(-dt / self.tau))
        return self._value


class SizeTween(GrowthTween):
    """Use one clock for both edges. A new measurement can reverse either."""
    def __init__(self, width, height, to_width, to_height):
        now = time.time()
        super().__init__(height, to_height, tau=0.075, now=now)
        self.width = GrowthTween(width, to_width, tau=0.075, now=now)

    def retarget_size(self, width, height):
        self.retarget(height)
        self.width.retarget(width)

    def finished(self):
        return super().finished() and self.width.finished()

    def step_size(self, now):
        width, height = self.width.step(now), self.step(now)
        if self.finished():
            return self.width.target, self.target
        return width, height


def scroll_anchor_offset(current, last_set, desired, tolerance=1.0):
    """Where the transcript should be scrolled to, in points from the top.

    The rule for an over-long answer is "show its beginning", so `desired` is 0
    (the top) — but only while the scroll position is still ours. Once the reader
    has scrolled elsewhere (the gap to what we last set exceeds `tolerance`), the
    position is left alone: the next streamed token must not yank him back.
    """
    if abs(float(current) - float(last_set)) > float(tolerance):
        return float(current)
    return float(desired)


def resize_follows_tail(current, last_set, follow_tail,
                        manually_scrolled=None, tolerance=1.5):
    """Whether a resize began in automatic tail-following mode.

    Real scroll gestures, not clip coordinates, decide reader intent: AppKit may
    move the clip bounds while a text view is relaid out. The coordinate fallback
    keeps this helper compatible with callers that cannot observe those gestures.
    """
    if manually_scrolled is not None:
        return bool(follow_tail and not manually_scrolled)
    return bool(
        follow_tail
        and abs(float(current) - float(last_set)) <= float(tolerance)
    )


def resize_scroll_offset(reading_offset, follow_tail, doc_height, visible_height):
    """The scroll position to restore after a resize, clamped to the new text.

    Tail-followers stay on the newest row as wrapping changes the document
    height. A reader who deliberately scrolled earlier keeps that offset.
    """
    tail = max(0.0, float(doc_height) - float(visible_height))
    if follow_tail:
        return tail
    return max(0.0, min(float(reading_offset), tail))


def exchange_anchor(top, doc_height, visible_height):
    """The scroll offset that puts the newest exchange's first line at the top.

    Used while a voice session keeps the whole history unfolded; clamped so the
    view never scrolls past the end of the document or above its start.
    """
    return max(0.0, min(float(top), float(doc_height) - float(visible_height)))


class ScrollSpring:
    """Critically-damped 1D spring for buttery 60-120fps live scroll tracking."""

    def __init__(self, start, target=None, omega=18.0, snap=0.35, now=None, max_dt=0.05):
        self.omega = float(omega)
        self.snap = float(snap)
        self.max_dt = float(max_dt)
        self._value = float(start)
        self._velocity = 0.0
        self.target = float(start if target is None else target)
        self._last = time.time() if now is None else float(now)

    def retarget(self, target):
        self.target = float(target)

    @property
    def value(self):
        return self._value

    @property
    def velocity(self):
        return self._velocity

    def finished(self):
        return (abs(self.target - self._value) <= self.snap
                and abs(self._velocity) <= 4.0)

    def step(self, now):
        now = float(now)
        dt = min(self.max_dt, max(0.0, now - self._last))
        self._last = now
        if dt <= 0.0:
            return self._value
        x = self._value - self.target
        v = self._velocity
        w = self.omega
        exp_term = math.exp(-w * dt)
        a = v + w * x
        self._value = self.target + (x + a * dt) * exp_term
        self._velocity = (v - w * a * dt) * exp_term
        if self.finished():
            self._value = self.target
            self._velocity = 0.0
        return self._value


class PositionSpring:
    """Independent X/Y critically-damped spring for smooth bubble repositioning."""

    def __init__(self, start_x, start_y, target_x, target_y, omega=22.0, snap=0.35, now=None):
        now = time.time() if now is None else float(now)
        self._x = ScrollSpring(start_x, target_x, omega=omega, snap=snap, now=now)
        self._y = ScrollSpring(start_y, target_y, omega=omega, snap=snap, now=now)

    def retarget(self, target_x, target_y):
        self._x.retarget(target_x)
        self._y.retarget(target_y)

    @property
    def value(self):
        return (self._x.value, self._y.value)

    def finished(self):
        return self._x.finished() and self._y.finished()

    def step(self, now):
        return (self._x.step(now), self._y.step(now))


def scroll_fade_stops(height, top_overflow, bottom_overflow, fade_pt=10.0):
    """Gradient mask stops [(alpha, location), ...] for top/bottom scroll feathering."""
    h = float(height)
    if h <= 0.0 or (not top_overflow and not bottom_overflow):
        return [(1.0, 0.0), (1.0, 1.0)]
    f = min(0.25, float(fade_pt) / h)
    stops = [(0.0, 0.0), (1.0, f)] if top_overflow else [(1.0, 0.0)]
    stops += [(1.0, 1.0 - f), (0.0, 1.0)] if bottom_overflow else [(1.0, 1.0)]
    return stops


# ---------- mic control ----------
# Voice mode's visible half: a hairline chip on the input row whose label IS the
# session state (off / listening / thinking / speaking / error). This module only
# draws and hit-tests it — the controller owns whether it is visible, what state
# it shows and what a click does (voice_chip_click / voice_chip_right_click).
# The geometry is pure so tests can cover the hit box without AppKit.

MIC_CHIP_W = 92.0        # fits "[mic] listening" in the cloud's mono font
MIC_CHIP_H = 20.0
MIC_CHIP_GAP = 6.0       # breathing room between the input field and the chip
MIC_LABELS = ("off", "listening", "thinking", "speaking", "error")


def mic_chip_label(state):
    """The mic control's label for a voice session state (the plan's five labels)."""
    state = str(state or "")
    return f"[mic] {state if state in MIC_LABELS else 'off'}"


def mic_chip_rect(body, field_h, toolbar_h=0.0):
    """Where the chip sits: the right end of the input row, vertically centred.

    `body` is glass.body_rect's (x, y, width, height) tuple in the view's flipped
    coordinates. The chip cannot overlap the field because _layout_chat_field
    reserves MIC_CHIP_W + MIC_CHIP_GAP on that row while the chip is visible.
    """
    bx, by, bw, _bh = body
    y = by + 10.0 + float(toolbar_h) + max(0.0, (float(field_h) - MIC_CHIP_H) / 2.0)
    return (bx + bw - PAD - MIC_CHIP_W, y, MIC_CHIP_W, MIC_CHIP_H)


def mic_reserved_width(visible):
    """What the mic chip takes away from the input field's width."""
    return (MIC_CHIP_W + MIC_CHIP_GAP) if visible else 0.0


def mic_chip_hit(point, body, field_h, toolbar_h=0.0):
    """Whether a click at `point` (x, y) landed on the mic chip."""
    x, y, w, h = mic_chip_rect(body, field_h, toolbar_h)
    px, py = float(point[0]), float(point[1])
    return x <= px <= x + w and y <= py <= y + h


# ---------- AppKit half ----------

import objc
from AppKit import (
    NSAffineTransform, NSBezierPath, NSColor, NSCompositingOperationSourceOver,
    NSCursor, NSDragOperationCopy, NSDragOperationNone, NSFont, NSFontWeightRegular,
    NSForegroundColorAttributeName, NSFontAttributeName, NSGraphicsContext, NSImage,
    NSLineBreakByWordWrapping, NSMakeRect, NSMakeSize,
    NSMutableParagraphStyle, NSParagraphStyleAttributeName,
    NSStringDrawingUsesLineFragmentOrigin, NSPasteboard, NSPasteboardTypeFileURL,
    NSPasteboardTypePNG, NSPasteboardTypeString, NSPasteboardTypeTIFF,
    NSPasteboardURLReadingFileURLsOnlyKey, NSTextView, NSTrackingActiveAlways,
    NSTrackingArea, NSTrackingMouseEnteredAndExited, NSView,
)
from Foundation import NSAttributedString, NSURL, NSZeroRect

import attachments
import cloud_controls
import glass
from skins import (
    HELLO_KITTY_MIC_OFF_RGB, PHOSPHOR, chat_text_rgb_override,
    is_hellokitty_skin, mic_chip_rgb_for,
)

FONT_PT = 11
PAD = 10
INPUT_H = 24            # one row of the NSTextField subview
MAX_INPUT_ROWS = 5      # a prompt grows the field up to this many rows, then scrolls
STRIP_H = 10 + INPUT_H  # top pad + field
CHIP_H = 32             # the pending-attachment chip row, when there is one
GAP = 8                 # breathing room around the divider
ROW_CAP = 84            # one turn draws at most ~6 lines; longer clips (this is a
                        # glance panel, not a scrolling transcript)
# fixed vertical cost: strip + gap + divider + gap + bottom pad + nub
_CHROME_H = STRIP_H + GAP + 1 + GAP + PAD + glass.NUB
_EMPTY_H = STRIP_H + PAD + glass.NUB


def field_height(content_h):
    """The input field's height for a measured multi-line text height.

    One row is the floor; a longer prompt grows the strip — and with it the whole
    cloud — row by row, so what you are typing stays visible instead of scrolling
    out of sight inside the field. Past MAX_INPUT_ROWS the field keeps its height
    and its own scroller takes over.
    """
    rows = max(1, int(math.ceil(max(0.0, float(content_h)) / INPUT_H)))
    return min(rows, MAX_INPUT_ROWS) * INPUT_H


def strip_h(pending, field_h=INPUT_H, toolbar_h=0.0):
    """Input-strip height: the field rows, plus a chip row while pasted/dropped
    files wait to be sent. Pure — `pending` is a plain count, `field_h` a height."""
    base = 10 + float(toolbar_h) + float(field_h)    # a big cloud's controls row sits on top
    return base if not pending else base + CHIP_H


def chrome_h(field_h=INPUT_H, toolbar_h=0.0):
    """Everything in the cloud that is not conversation: strip, divider, pads, nub."""
    return strip_h(0, field_h, toolbar_h) + GAP + 1 + GAP + PAD + glass.NUB


def empty_h(field_h=INPUT_H, toolbar_h=0.0):
    """The cloud with an empty conversation: strip, bottom pad, nub."""
    return strip_h(0, field_h, toolbar_h) + PAD + glass.NUB


def field_text_height(text, width):
    """Height the typed prompt needs at `width`, in the input field's font.

    Blank text is exactly one row; anything else is measured with word wrapping
    so the field can be sized to what is actually in it. The AppKit measuring
    stack is throwaway, like transcript_view.measure_height, so sizing the field
    never disturbs the live editor.
    """
    text = str(text or "")
    if not text.strip():
        return float(INPUT_H)
    att = attributed_text(text, FONT_PT, PHOSPHOR["idle"], 1.0)
    box = att.boundingRectWithSize_options_(
        NSMakeSize(max(40.0, float(width)), 1e6),
        NSStringDrawingUsesLineFragmentOrigin)
    return float(box.size.height)


def attributed_text(text, size, rgb, alpha):
    """The one attributed-string recipe the cloud draws with: monospaced, word
    wrapped, phosphor coloured. Module level so the input-field measurement can
    use it without going through a view instance."""
    style = NSMutableParagraphStyle.alloc().init()
    style.setLineBreakMode_(NSLineBreakByWordWrapping)
    font = NSFont.monospacedSystemFontOfSize_weight_(size, NSFontWeightRegular)
    colour = NSColor.colorWithSRGBRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], alpha)
    return NSAttributedString.alloc().initWithString_attributes_(
        text, {NSFontAttributeName: font,
               NSForegroundColorAttributeName: colour,
               NSParagraphStyleAttributeName: style})


class ChatBubbleView(NSView):
    """Draws the chat cloud: no fill of its own — an NSVisualEffectView (real
    macOS vibrancy, GPU-composited backdrop blur) sits behind this view and *is*
    the glass. This view only strokes the phosphor hairline + nub, a faint
    state-coloured wash, and the typed conversation. The nub points at the pet
    from whichever side the cloud landed on (``controller.chat_side``).

    Everything above the '# ---------- AppKit half' line is pure and covered by
    tests/test_chat_bubble.py; the shape geometry lives in glass.py."""

    def isFlipped(self):
        return True

    def mouseDown_(self, event):
        """Clicking anywhere on the glass puts the caret in the input field.

        Without this, a click that misses the text field itself did nothing at
        all — the panel is borderless, so it only takes key via KeyablePanel,
        and nothing was asking for the field to become first responder.

        A *drag* from here moves the cloud instead. Only the glass reaches this
        view — the transcript NSTextView and the input field take their own
        clicks — and the glass carries no text, so there is no selection to
        lose. Dragging across the transcript needs Cmd; see
        ayra_pet_mac.KeyablePanel.sendEvent_."""
        ctrl = getattr(self, "controller", None)
        if self._mic_chip_event_hit(event):
            # Highlight on pointer-down (Apple HIG), commit on pointer-up inside.
            self._mic_pressed = True
            self._mic_pressed_inside = True
            self.setNeedsDisplay_(True)
            return
        if ctrl is not None:
            ctrl.cloud_drag_begin(event)
        window = self.window()
        if window is not None:
            window.makeKeyAndOrderFront_(None)
            if ctrl is not None:
                window.makeFirstResponder_(ctrl.chat_field)

    def mouseDragged_(self, event):
        if getattr(self, "_mic_pressed", False):
            inside = self._mic_chip_event_hit(event)
            if inside != getattr(self, "_mic_pressed_inside", True):
                self._mic_pressed_inside = inside
                self.setNeedsDisplay_(True)
            return
        ctrl = getattr(self, "controller", None)
        if ctrl is None:
            return
        ctrl.cloud_drag_move(event)

    def mouseUp_(self, event):
        ctrl = getattr(self, "controller", None)
        if getattr(self, "_mic_pressed", False):
            self._mic_pressed = False
            inside = self._mic_chip_event_hit(event)
            self._mic_pressed_inside = False
            self.setNeedsDisplay_(True)
            if inside and ctrl is not None:
                ctrl.voice_chip_click()
            return
        if ctrl is None:
            return
        ctrl.cloud_drag_end(event)

    # ---------- the grip (2026-11-18) ----------
    @objc.python_method
    def _grip_body(self):
        ctrl = getattr(self, "controller", None)
        side = getattr(ctrl, "chat_side", "above")
        bounds = self.bounds().size
        return glass.body_rect(bounds.width, bounds.height, side), side

    # Every free edge resizes too (2026-11-23): cloud_controls.resize_zones is
    # the one map of where a press resizes — the click (resize_handle_at, asked
    # by KeyablePanel.sendEvent_) and the cursor (resetCursorRects) both read it.
    @objc.python_method
    def resize_blocked_rects(self):
        """The controls a resize zone must never cover, in this view's space:
        the input field, the controls row while it shows, the mic chip."""
        ctrl = getattr(self, "controller", None)
        if ctrl is None:
            return []
        rects = []
        field = getattr(ctrl, "chat_field", None)
        if field is not None:
            rects.append(_rect_tuple(field.frame()))
        controls = getattr(ctrl, "cloud_controls", None)
        if controls is not None and not controls.isHidden():
            rects.append(_rect_tuple(controls.frame()))
        if getattr(ctrl, "voice_chip_visible", False):
            body, _ = self._grip_body()
            rects.append(mic_chip_rect(body, self._field_h(), self._toolbar_h()))
        return rects

    @objc.python_method
    def resize_handle_at(self, point):
        """The resize handle under `point` (this view's flipped space) — the
        grip's corner, a free edge, a diagonal corner — or None."""
        body, side = self._grip_body()
        xy = (point.x, point.y) if hasattr(point, "x") else point
        return cloud_controls.handle_at(xy, body, side, self.resize_blocked_rects())

    @objc.python_method
    def resize_handle_for_event(self, event):
        """The resize handle a mouse event landed on, or None."""
        return self.resize_handle_at(
            self.convertPoint_fromView_(event.locationInWindow(), None))

    def resetCursorRects(self):
        if getattr(self, "controller", None) is None:
            return
        body, side = self._grip_body()
        for (x, y, w, h), handle in cloud_controls.resize_zones(
                body, side, self.resize_blocked_rects()):
            self.addCursorRect_cursor_(NSMakeRect(x, y, w, h), _resize_cursor(handle))

    @objc.python_method
    def _attributed(self, text, size, rgb, alpha):
        return attributed_text(text, size, rgb, alpha)

    @objc.python_method
    def _field_h(self):
        """The input field's height right now, as the controller measures it.

        Falls back to one row whenever there is no controller to ask, so the
        pure drawing path keeps working in tests.
        """
        ctrl = getattr(self, "controller", None)
        return float(getattr(ctrl, "chat_field_height", INPUT_H))

    @objc.python_method
    def _toolbar_h(self):
        """The big cloud's controls row height (2026-11-18), 0 when hidden or
        without a controller to ask."""
        ctrl = getattr(self, "controller", None)
        if ctrl is not None and hasattr(ctrl, "drawn_toolbar_height"):
            return float(ctrl.drawn_toolbar_height or 0.0)
        return float(getattr(ctrl, "cloud_toolbar_height", 0.0) or 0.0)

    @objc.python_method
    def _row_heights(self, history, text_w):
        out = []
        for entry in history:
            label = "You" if entry["role"] == "user" else "Ayra"
            att = self._attributed(f"{label}: {entry['content']}", FONT_PT, PHOSPHOR["idle"], 1.0)
            box = att.boundingRectWithSize_options_(
                NSMakeSize(text_w, 1e6), NSStringDrawingUsesLineFragmentOrigin)
            out.append(min(box.size.height, ROW_CAP))
        return out

    @objc.python_method
    def _thought_h(self):
        """What the docked thought strip needs under the transcript right now
        (thought_strip.py), 0 without a controller to ask or nothing docked.

        Plus the point glass.body_rect keeps off the body (half a point at each
        edge), which chrome_h does not count: the transcript's bottom inset has
        always swallowed it, but the strip sits exactly on the body's foot and
        would come up one point short."""
        ctrl = getattr(self, "controller", None)
        height = float(getattr(ctrl, "thought_strip_height", 0.0) or 0.0)
        return height + 1.0 if height else 0.0

    @objc.python_method
    def _pending_chip_count(self):
        pending = getattr(getattr(self, "controller", None),
                          "pending_attachments", None)
        return len(pending) if pending else 0

    @objc.python_method
    def _with_toolbar(self, field_h, content, width, max_h, chips):
        """The cloud height for `content`, sized for the controls row the
        result will itself show: a cloud that crosses `cloud_controls.is_big`
        draws TOOLBAR_H along its body's top, so measuring without it lands
        exactly one shelf short and squeezes the docked thought strip by that
        much."""
        toolbar_h = self._toolbar_h()
        height = max(empty_h(field_h, toolbar_h),
                     min(chrome_h(field_h, toolbar_h) + content, max_h)) + chips
        if toolbar_h <= 0.0 and cloud_controls.is_big(width, height):
            drawn = cloud_controls.TOOLBAR_H
            height = max(empty_h(field_h, drawn),
                         min(chrome_h(field_h, drawn) + content, max_h)) + chips
        return height

    @objc.python_method
    def desired_height(self, width, max_h):
        """Full view (== window) height the cloud needs right now, nub included:
        just the input strip when empty, growing with the conversation, clamped
        to max_h. Past that the scroll view takes over — which is the difference
        from before, when rows that did not fit were simply dropped. Pending
        attachment chips add their row on top of either case."""
        controller = getattr(self, "controller", None)
        transcript = getattr(controller, "transcript", None)
        chips = CHIP_H if self._pending_chip_count() else 0
        # Measure what the view would DRAW, which is the merged list: a
        # conversation that only arrived from another device must size the cloud
        # just like one that happened here (2026-09-23).
        events = getattr(controller, "chat_visible_events", None)
        if events is None:
            events = getattr(transcript, "events", None)
        if not events:
            thought = self._thought_h()
            if thought:                   # only the docked thought to show
                return self._with_toolbar(self._field_h(), thought, width, max_h, chips)
            return empty_h(self._field_h(), self._toolbar_h()) + chips
        return self.desired_height_for(events, width, max_h)

    @objc.python_method
    def desired_height_for(self, events, width, max_h):
        """The height `events` need — used to size the settle target *before*
        the fold so the collapse motion has a measured endpoint."""
        controller = getattr(self, "controller", None)
        chips = CHIP_H if self._pending_chip_count() else 0
        field_h = self._field_h()
        if controller is None or not events:
            return empty_h(field_h, self._toolbar_h()) + chips
        content = controller.chat_doc.content_height_for(events, width)
        content += self._thought_h()      # the docked thought strip, while there is one
        return self._with_toolbar(field_h, content, width, max_h, chips)

    # ---------- hover ----------
    # The settled bubble reopens on hover: the tracking area routes
    # mouseEntered_/mouseExited_ to the controller, which runs the motion.
    def updateTrackingAreas_(self, sender):
        # PyObjC's prototype for this selector takes one argument; it is unused.
        existing = self.trackingAreas()
        if existing is not None:
            for area in existing:
                self.removeTrackingArea_(area)
        controller = getattr(self, "controller", None)
        if controller is not None:
            area = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                self.bounds(),
                NSTrackingMouseEnteredAndExited | NSTrackingActiveAlways,
                controller, None)
            self.addTrackingArea_(area)

    def drawRect_(self, rect):
        ctrl = getattr(self, "controller", None)
        if ctrl is None:
            return
        width = self.bounds().size.width
        height = self.bounds().size.height
        phos = PHOSPHOR.get(ctrl.state, PHOSPHOR["idle"])
        side = getattr(ctrl, "chat_side", "above")
        radius = getattr(ctrl, "chat_radius", glass.RADII["chat"])

        body = glass.body_rect(width, height, side)
        bx, by, bw, bh = body
        target = getattr(ctrl, "_chat_nub_target", (0.0, 0.0))
        glass.paint_frame(width, height, side, radius, target=target)   # neutral glass only, no colour

        if getattr(ctrl, "voice_chip_visible", False):
            self._draw_mic_chip(bx, by, bw, bh)   # even with an empty conversation

        pending = list(getattr(ctrl, "pending_attachments", None) or ())
        strip = strip_h(len(pending), self._field_h(), self._toolbar_h())
        if pending:
            self._draw_pending_chips(by, bw)

        if getattr(self, "_drag_over", False):
            drag_rgb = (HELLO_KITTY_MIC_OFF_RGB
                        if is_hellokitty_skin(getattr(ctrl, "_skin", None))
                        else PHOSPHOR.get(ctrl.state, PHOSPHOR["idle"]))
            NSColor.colorWithSRGBRed_green_blue_alpha_(
                drag_rgb[0], drag_rgb[1], drag_rgb[2], 0.65).set()
            path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(1.5, 1.5, width - 3, height - 3), radius, radius)
            path.setLineWidth_(2.0)
            path.stroke()

        transcript = getattr(ctrl, "transcript", None)
        if transcript is None or not transcript.events:
            return                        # the field placeholder is the whole invite

        # Only the chrome is drawn here now. The conversation itself lives in the
        # NSScrollView's document view (transcript_view.TranscriptView), which is
        # what makes it scroll instead of being tail-clipped.
        div_y = by + strip + GAP
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.10).set()
        NSBezierPath.fillRect_(NSMakeRect(bx + PAD, div_y, bw - 2 * PAD, 1))

    # ---------- pending attachment chips ----------
    # Pasted/dropped files wait in a chip row under the input field until the
    # message is sent. Image chips show a thumbnail; other files a [file] label.
    @objc.python_method
    def _draw_pending_chips(self, by, bw):
        ctrl = getattr(self, "controller", None)
        pending = list(getattr(ctrl, "pending_attachments", None) or ())
        thumbs = getattr(ctrl, "pending_thumbs", None) or {}
        text_rgb = chat_text_rgb_override(getattr(ctrl, "_skin", None))
        chip_rgb = text_rgb if text_rgb is not None else PHOSPHOR["idle"]
        x = float(PAD)
        y = by + 10 + self._toolbar_h() + self._field_h() + 2
        frames = []
        for att in pending:
            label = attachments.describe(att)
            thumb = thumbs.get(att["path"])
            if thumb is not None:
                side = CHIP_H - 8
                thumb.drawInRect_fromRect_operation_fraction_(
                    NSMakeRect(x, y, side, side), NSZeroRect,
                    NSCompositingOperationSourceOver, 1.0)
                name_att = self._attributed(label, FONT_PT - 2, chip_rgb, 0.75)
                name_att.drawWithRect_options_(
                    NSMakeRect(x + side + 5, y + 2, bw - x - side - 5, CHIP_H - 8),
                    NSStringDrawingUsesLineFragmentOrigin)
                w = side + 5 + name_att.size().width + 8
            else:
                text_att = self._attributed(f"[file] {label}", FONT_PT - 2,
                                            chip_rgb, 0.75)
                text_att.drawWithRect_options_(
                    NSMakeRect(x, y + 2, bw - x, CHIP_H - 8),
                    NSStringDrawingUsesLineFragmentOrigin)
                w = text_att.size().width + 10
            frames.append((NSMakeRect(x - 2, y - 2, w, CHIP_H - 2), len(frames)))
            x += w
        self._chip_frames = frames

    # ---------- mic control ----------
    @objc.python_method
    def _mic_chip_event_hit(self, event):
        """Whether this mouse event landed on the visible mic chip."""
        ctrl = getattr(self, "controller", None)
        if ctrl is None or not getattr(ctrl, "voice_chip_visible", False):
            return False
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        body = glass.body_rect(self.bounds().size.width, self.bounds().size.height,
                               getattr(ctrl, "chat_side", "above"))
        return mic_chip_hit((point.x, point.y), body, self._field_h(), self._toolbar_h())

    @objc.python_method
    def _draw_mic_chip(self, bx, by, bw, bh):
        """The voice-mode control: a hairline pill on the input row.

        Its label is the session state and its colour is the phosphor the face
        wears (the controller folds the voice state into `ctrl.state`), so the
        control and the pet always agree. Hello Kitty styles `[mic] off` pink.
        """
        ctrl = getattr(self, "controller", None)
        state = str(getattr(ctrl, "voice_chip_state", "off"))
        x, y, w, h = mic_chip_rect((bx, by, bw, bh), self._field_h(), self._toolbar_h())
        skin = getattr(ctrl, "_skin", None)
        face_state = getattr(ctrl, "state", "idle")
        chip_rgb = mic_chip_rgb_for(skin, state, face_state)
        hk_off = is_hellokitty_skin(skin) and mic_chip_label(state) == "[mic] off"
        live = state in ("listening", "thinking", "speaking")
        pressed = bool(getattr(self, "_mic_pressed", False)
                       and getattr(self, "_mic_pressed_inside", False))
        NSGraphicsContext.saveGraphicsState()
        try:
            if pressed:
                cx, cy = x + w * 0.5, y + h * 0.5
                t = NSAffineTransform.transform()
                t.translateXBy_yBy_(cx, cy)
                t.scaleBy_(0.95)
                t.translateXBy_yBy_(-cx, -cy)
                t.concat()
            path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(x, y, w, h), h / 2.0, h / 2.0)
            if hk_off:
                NSColor.colorWithSRGBRed_green_blue_alpha_(
                    chip_rgb[0], chip_rgb[1], chip_rgb[2],
                    0.20 if pressed else 0.08).set()
                path.fill()
                stroke_alpha = 0.95 if pressed else 0.78
                text_alpha = 1.0 if pressed else 0.92
            else:
                if pressed:
                    NSColor.colorWithSRGBRed_green_blue_alpha_(
                        chip_rgb[0], chip_rgb[1], chip_rgb[2], 0.14).set()
                    path.fill()
                stroke_alpha = 0.9 if (live or pressed) else 0.45
                text_alpha = 1.0 if (live or pressed) else 0.7
            NSColor.colorWithSRGBRed_green_blue_alpha_(
                chip_rgb[0], chip_rgb[1], chip_rgb[2], stroke_alpha).set()
            path.setLineWidth_(1.0)
            path.stroke()
            att = self._attributed(mic_chip_label(state), FONT_PT - 2, chip_rgb,
                                   text_alpha)
            att.drawWithRect_options_(NSMakeRect(x + 7, y + 3, w - 14, h - 6),
                                      NSStringDrawingUsesLineFragmentOrigin)
        finally:
            NSGraphicsContext.restoreGraphicsState()

    def rightMouseDown_(self, event):
        """Right-click on a pending chip drops that attachment again."""
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        ctrl = getattr(self, "controller", None)
        if self._mic_chip_event_hit(event):
            # Stop stays reachable from the control itself: a right-click ends
            # capture and playback, whatever the turn is doing.
            ctrl.voice_chip_right_click()
            return
        for frame, index in getattr(self, "_chip_frames", ()):
            if NSBezierPath.bezierPathWithRect_(frame).containsPoint_(point):
                ctrl.remove_pending_attachment(index)
                return
        if ctrl is not None:
            ctrl.show_menu(event, self)

    def paste_(self, sender):
        """Paste with files or an image becomes an attachment; a text paste
        falls through to the responder chain as before."""
        ctrl = getattr(self, "controller", None)
        if ctrl is not None and ctrl.paste_attachments_if_any():
            return
        objc.super(ChatBubbleView, self).paste_(sender)

    # ---------- drag and drop ----------
    # Registering on this view (not the subviews) means a drop anywhere on the
    # glass lands here: AppKit walks up from the deepest hit view, and neither
    # the scroll view nor the text field accepts file drags.
    def draggingEntered_(self, sender):
        paths, _ = read_pasteboard_attachments(sender.draggingPasteboard())
        self._drag_over = bool(paths)
        self.setNeedsDisplay_(True)
        return NSDragOperationCopy if self._drag_over else NSDragOperationNone

    def draggingUpdated_(self, sender):
        return NSDragOperationCopy if getattr(self, "_drag_over", False) \
            else NSDragOperationNone

    def draggingExited_(self, sender):
        self._drag_over = False
        self.setNeedsDisplay_(True)

    def prepareForDragOperation_(self, sender):
        return bool(getattr(self, "_drag_over", False))

    def performDragOperation_(self, sender):
        paths, _ = read_pasteboard_attachments(sender.draggingPasteboard())
        self._drag_over = False
        self.setNeedsDisplay_(True)
        ctrl = getattr(self, "controller", None)
        if ctrl is not None and paths:
            ctrl.attach_file_urls(paths)
            return True
        return False



_RESIZE_POSITIONS = {"top": "NSCursorFrameResizePositionTop",
                     "bottom": "NSCursorFrameResizePositionBottom",
                     "left": "NSCursorFrameResizePositionLeft",
                     "right": "NSCursorFrameResizePositionRight",
                     "top-left": "NSCursorFrameResizePositionTopLeft",
                     "top-right": "NSCursorFrameResizePositionTopRight",
                     "bottom-left": "NSCursorFrameResizePositionBottomLeft",
                     "bottom-right": "NSCursorFrameResizePositionBottomRight"}
_resize_cursors = {}


def _rect_tuple(rect):
    return (float(rect.origin.x), float(rect.origin.y),
            float(rect.size.width), float(rect.size.height))


def _resize_cursor(handle):
    """The system's frame-resize cursor for `handle` — an edge or a corner
    (macOS 15+) — else the crosshair: an older system must not lose resizing
    over a missing cursor."""
    cursor = _resize_cursors.get(handle)
    if cursor is None:
        import AppKit
        try:
            position = getattr(AppKit, _RESIZE_POSITIONS[handle])
            cursor = NSCursor.frameResizeCursorFromPosition_inDirections_(
                position, AppKit.NSCursorFrameResizeDirectionsAll)
        except Exception:
            cursor = None
        cursor = cursor or NSCursor.crosshairCursor()
        _resize_cursors[handle] = cursor
    return cursor


# What the chat cloud accepts for drag-and-drop: files, Finder copies, and the
# file URLs a paste carries.
FILE_DRAG_TYPES = [NSPasteboardTypeFileURL]


def read_pasteboard_attachments(pasteboard=None):
    """What a paste or drop carries right now: a list of file paths from a
    Finder copy, or raw image data from a screenshot.

    Returns (paths, image) where image is ("png"|"tiff", data) or None.
    Screenshots paste as PNG, so a PNG always wins over text; other image data
    (TIFF from document apps) only attaches when there is no text to paste —
    copying a paragraph from Pages must paste the words, not the bitmap.
    """
    pb = pasteboard or NSPasteboard.generalPasteboard()
    urls = pb.readObjectsForClasses_options_(
        [NSURL], {NSPasteboardURLReadingFileURLsOnlyKey: True}) or ()
    paths = [u.path() for u in urls if u.path()]
    if paths:
        return paths, None
    png = pb.dataForType_(NSPasteboardTypePNG)
    if png is not None:
        return [], ("png", png)
    text = pb.stringForType_(NSPasteboardTypeString) or ""
    tiff = pb.dataForType_(NSPasteboardTypeTIFF)
    if tiff is not None and not text.strip():
        return [], ("tiff", tiff)
    return [], None


class PasteFieldEditor(NSTextView):
    """The chat input's field editor.

    NSTextField routes editing through a window-provided NSTextView; giving the
    chat window its own subclass is where a paste can be intercepted without
    touching paste anywhere else in the app. Text pastes behave exactly as
    before — files and images become attachments instead.
    """

    def paste_(self, sender):
        ctrl = getattr(self, "chat_controller", None)
        if ctrl is not None and ctrl.paste_attachments_if_any():
            return
        objc.super(PasteFieldEditor, self).paste_(sender)

    def doCommandBySelector_(self, selector):
        """Give the chat's own controller first refusal of editing commands.

        A field editor's direct delegate is its NSTextField. Routing here as well
        as through NSControlTextEditingDelegate keeps real key events on the same
        path as AppKit's control callback, including Esc and prompt-history arrows.
        """
        ctrl = getattr(self, "chat_controller", None)
        if (ctrl is not None and ctrl.control_textView_doCommandBySelector_(
                ctrl.chat_field, self, selector)):
            return
        objc.super(PasteFieldEditor, self).doCommandBySelector_(selector)

    def menuForEvent_(self, event):
        menu = objc.super(PasteFieldEditor, self).menuForEvent_(event)
        ctrl = getattr(self, "chat_controller", None)
        if ctrl is not None and hasattr(ctrl, "augment_text_context_menu"):
            return ctrl.augment_text_context_menu(menu)
        return menu
