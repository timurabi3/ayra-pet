#!/usr/bin/env python3
"""Shared "liquid glass" chrome for the pet's two bubbles.

Both bubbles — the click-to-chat cloud (``chat_bubble.ChatBubbleView``) and the
DU/AYRA transcript caption (``ayra_pet_mac.BubbleView``) — used to paint their own
near-opaque fill (``skins.GLASS`` at alpha ~0.95) plus phosphor scanlines. That
never blurred anything behind them; it was a flat dark box with a CRT texture.

This module swaps that for a real macOS vibrancy surface: an ``NSVisualEffectView``
in ``.behindWindow`` blending mode. That is the WindowServer's own
GPU-composited backdrop blur — the same machinery behind Control Center, the
menu bar and iOS 26 "Liquid Glass" — and it is close to free on Apple Silicon
because the blur is a compositor effect, not per-frame CPU work (no
``requestAnimationFrame``-style convolution like CSS ``backdrop-filter``). The
old code just never asked the OS for it.

MLX, for the record, is unrelated: that is Apple's *model-inference* array
framework (LLMs on the GPU/ANE). The UI-side "special Apple way" for expensive
blur is exactly this ``NSVisualEffectView`` path.

Everything above the divider is pure geometry — no AppKit types — and is unit
tested in ``tests/test_glass.py``. The functions below the divider are the
AppKit half (an ``NSVisualEffectView`` factory, a mask-image renderer, two
bezier builders).

This module imports neither ``chat_bubble`` nor ``ayra_pet_mac``. A lazy
cross-import between the drawing modules re-executes one of them as a second
module object under a script start, which makes PyObjC register its NSView
subclasses twice and crashes the app (see the note in ``skins.py``).
"""

# nub geometry, shared so the views, the mask and the placement math all agree
NUB = 8          # pt — how far the pointer sticks out past the panel edge
NUB_HALF = 6     # pt — half the width of the nub where it meets the panel

# Corner radii, per bubble. Big and iOS-26-ish; the transcript caption is a
# touch tighter because it is the smaller of the two. Both are overridable live
# from pet-behaviour.json (`chat.radius_pt` / `bubble.radius_pt`).
RADII = {"chat": 16.0, "transcript": 12.0}

# Which cloud side puts the nub on which panel edge.
#   "above"  -> cloud sits above the pet  -> nub points DOWN  -> bottom edge
#   "below"  -> cloud sits below the pet  -> nub points UP    -> top edge
#   "right"  -> cloud sits right of pet   -> nub points LEFT  -> left edge
#   "left"   -> cloud sits left of pet    -> nub points RIGHT -> right edge
_NUB_EDGE = {"above": "bottom", "below": "top", "right": "left", "left": "right"}


def nub_margins(side, nub=NUB):
    """Reserved strip on each edge for the nub, as ``(top, right, bottom, left)``.

    Only the one edge the nub sits on is non-zero. The panel body is drawn inside
    what is left.
    """
    edge = _NUB_EDGE.get(side, "bottom")
    return (
        nub if edge == "top" else 0.0,
        nub if edge == "right" else 0.0,
        nub if edge == "bottom" else 0.0,
        nub if edge == "left" else 0.0,
    )


def body_rect(width, height, side, nub=NUB):
    """The panel-body rectangle as ``(x, y, w, h)`` — the full view bounds minus
    the nub margin, then inset half a point so a 1 pt stroke lands on the pixel
    grid instead of straddling it.
    """
    top, right, bottom, left = nub_margins(side, nub)
    return (
        left + 0.5,
        top + 0.5,
        width - left - right - 1.0,
        height - top - bottom - 1.0,
    )


def nub_triangle(width, height, side, nub=NUB, half=NUB_HALF, radius=0.0, target=None):
    """The three points of the nub wedge, in view coordinates.

    The wedge's base sits exactly on the body edge (so the two never read as a
    detached chevron) and its tip points at the pet. Views are flipped
    (origin top-left, y grows down), which is why "above" pushes the tip to a
    *larger* y.

    When the bubble is clamped against a screen edge, ``target=(dx, dy)`` is the
    pet's centre relative to the bubble's centre in screen coordinates (y-up).
    The nub slides along the edge toward the pet so the pointer always aims at
    Ayra, clamped clear of the rounded corners.
    """
    bx, by, bw, bh = body_rect(width, height, side, nub)
    edge = _NUB_EDGE.get(side, "bottom")
    r = max(0.0, min(float(radius), bw / 2.0, bh / 2.0))
    dx, dy = (float(target[0]), float(target[1])) if target is not None else (0.0, 0.0)
    pad_x = min(bw / 2.0, r + half + 2.0)
    pad_y = min(bh / 2.0, r + half + 2.0)
    cx = min(max(bx + bw / 2.0 + dx, bx + pad_x), bx + bw - pad_x)
    cy = min(max(by + bh / 2.0 - dy, by + pad_y), by + bh - pad_y)
    if edge == "bottom":
        base = by + bh
        return [(cx - half, base), (cx + half, base), (cx, base + nub)]
    if edge == "top":
        base = by
        return [(cx - half, base), (cx + half, base), (cx, base - nub)]
    if edge == "left":
        base = bx
        return [(base, cy - half), (base, cy + half), (base - nub, cy)]
    # right
    base = bx + bw
    return [(base, cy - half), (base, cy + half), (base + nub, cy)]


def chat_height(row_heights, *, empty_h, chrome_h, max_h, row_gap=4.0):
    """Content-driven height for the chat cloud.

    ``row_heights`` are the measured heights of the conversation rows that would
    be shown (already capped per row by the caller). ``chrome_h`` is the fixed
    part: the input strip plus the divider plus top/bottom padding. Empty
    conversation collapses to ``empty_h`` (just the input strip); otherwise the
    panel grows to fit, clamped to ``max_h``. The old panel was a flat 220 pt
    no matter what — that fixed cavern is the "why is there so much space"
    complaint.
    """
    if not row_heights:
        return float(empty_h)
    stacked = sum(row_heights) + row_gap * (len(row_heights) - 1)
    return float(min(max_h, chrome_h + stacked))


def rows_that_fit(row_heights, available, row_gap=4.0):
    """Given the drawable height ``available`` and the rows newest-last, how many
    of the most-recent rows fit. At least one row is always kept so a long single
    turn still shows (clipped by the mask) rather than vanishing.
    """
    if not row_heights:
        return 0
    kept, used = 0, 0.0
    for h in reversed(row_heights):
        step = h if kept == 0 else h + row_gap
        if used + step > available and kept >= 1:
            break
        used += step
        kept += 1
    return kept


# --------------------------------------------------------------------------- #
# AppKit half
# --------------------------------------------------------------------------- #

import objc
from AppKit import (
    NSBezierPath, NSColor, NSImage, NSMakeRect, NSMakeSize, NSVisualEffectView,
)

# Bridged lazily: the enum names moved around between PyObjC releases, and a
# missing constant should degrade (no vibrancy) rather than crash on import.
# FullScreenUI is the thickest/frostiest dark material (what fullscreen video
# controls use) — HUDWindow's blur is too thin to read as iOS-26 "Liquid Glass".
try:
    from AppKit import (
        NSVisualEffectMaterialFullScreenUI, NSVisualEffectBlendingModeBehindWindow,
        NSVisualEffectStateActive,
    )
except ImportError:                                       # pragma: no cover
    NSVisualEffectMaterialFullScreenUI = 15
    NSVisualEffectBlendingModeBehindWindow = 0
    NSVisualEffectStateActive = 1

BUBBLE_MATERIAL = NSVisualEffectMaterialFullScreenUI


def bezier_body(rect, radius):
    """Rounded-rect ``NSBezierPath`` for the panel body. ``rect`` is a
    ``(x, y, w, h)`` tuple from :func:`body_rect`.
    """
    x, y, w, h = rect
    r = max(0.0, min(radius, w / 2.0, h / 2.0))
    return NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(x, y, w, h), r, r)


def bezier_nub(points):
    """Closed triangular ``NSBezierPath`` from :func:`nub_triangle`'s 3 points.
    Kept for tests; the drawing path uses :func:`bubble_outline` so body and nub
    share one seam-free outline."""
    path = NSBezierPath.bezierPath()
    path.moveToPoint_(points[0])
    path.lineToPoint_(points[1])
    path.lineToPoint_(points[2])
    path.closePath()
    return path


def paint_frame(width, height, side, radius, nub=NUB, target=None):
    """The whole bubble frame, into the current focus context — nothing but
    neutral glass. A barely-there white wash, a 1 pt light rim, and a hair of
    top-edge light for the lens edge (the design-taste 'Liquid Glass' spec:
    inner border white/10 + inset 0 1 0 white/10).

    NO phosphor here. The dark blurry NSVisualEffectView behind this view is the
    whole look; the state colour reads off the pet's own face 10 px away. An
    earlier pass stroked this outline in amber at 0.9 alpha — a saturated
    coloured border is the one thing Liquid Glass never has, and it blew out on
    dark backgrounds.

    The blurry NSVisualEffectView material shines through cleanly with a thin rim."""
    outline = bubble_outline(width, height, side, radius, nub, target=target)
    NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.035).set()
    outline.fill()
    NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.11).set()
    outline.setLineWidth_(1.0)
    outline.stroke()
    x, y, w, _ = body_rect(width, height, side, nub)
    NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.10).set()
    if side == "below":
        p0, p1, _ = nub_triangle(width, height, side, nub, radius=radius, target=target)
        left_w = max(0.0, p0[0] - (x + radius))
        if left_w > 0:
            NSBezierPath.fillRect_(NSMakeRect(x + radius, y + 1.0, left_w, 1.0))
        right_w = max(0.0, (x + w - radius) - p1[0])
        if right_w > 0:
            NSBezierPath.fillRect_(NSMakeRect(p1[0], y + 1.0, right_w, 1.0))
    else:
        NSBezierPath.fillRect_(NSMakeRect(x + radius, y + 1.0, w - 2 * radius, 1.0))


def bubble_outline(width, height, side, radius, nub=NUB, target=None):
    """The whole bubble — rounded body **and** nub — as ONE closed ``NSBezierPath``.

    Drawing the body as a full rounded rect and the nub as a second shape leaves a
    hairline across the nub's mouth (the body's own edge), so the nub reads as a
    detached chevron. Walking the perimeter once and detouring out to the nub tip
    on the correct edge gives a single seam-free outline — used for the stroke,
    the state wash fill, and the vibrancy mask alike.
    """
    x, y, w, h = body_rect(width, height, side, nub)
    r = max(0.0, min(radius, w / 2.0, h / 2.0))
    tl, tr, br, bl = (x, y), (x + w, y), (x + w, y + h), (x, y + h)
    p0, p1, p2 = nub_triangle(width, height, side, nub, radius=r, target=target)   # p0,p1 on the edge; p2 tip

    path = NSBezierPath.bezierPath()
    path.moveToPoint_((x + r, y))
    if side == "below":                                   # nub on the top edge
        path.lineToPoint_(p0); path.lineToPoint_(p2); path.lineToPoint_(p1)
    path.appendBezierPathWithArcFromPoint_toPoint_radius_(tr, br, r)
    if side == "left":                                    # nub on the right edge
        path.lineToPoint_(p0); path.lineToPoint_(p2); path.lineToPoint_(p1)
    path.appendBezierPathWithArcFromPoint_toPoint_radius_(br, bl, r)
    if side == "above":                                   # nub on the bottom edge
        path.lineToPoint_(p1); path.lineToPoint_(p2); path.lineToPoint_(p0)
    path.appendBezierPathWithArcFromPoint_toPoint_radius_(bl, tl, r)
    if side == "right":                                   # nub on the left edge
        path.lineToPoint_(p1); path.lineToPoint_(p2); path.lineToPoint_(p0)
    path.appendBezierPathWithArcFromPoint_toPoint_radius_(tl, tr, r)
    path.closePath()
    return path


def outline_contains(point, width, height, side, radius, nub=NUB, target=None):
    """True if ``point`` falls inside the drawn bubble — rounded body or nub.

    ``point`` is ``(x, y)`` in the flipped, y-down space :func:`bubble_outline`
    is authored in. The panel underneath the bubble is a plain rectangle, so
    this is what tells the bubble itself apart from the transparent corners and
    the strips either side of the nub — the parts that should stay click-through.
    """
    return bool(bubble_outline(width, height, side, radius, nub, target=target)
                .containsPoint_(tuple(point)))


def mask_image(width, height, side, radius, nub=NUB, target=None):
    """An opaque-white body+nub silhouette on a clear ground, sized to the view.

    Handed to ``NSVisualEffectView.setMaskImage_`` so the vibrancy takes the
    bubble shape (and, with ``NSPanel.setHasShadow_(True)``, so the panel's
    shadow follows that shape). Redrawn on every geometry change — one CoreGraphics
    fill, not a per-frame cost.
    """
    image = NSImage.alloc().initWithSize_(NSMakeSize(width, height))
    # lockFocusFlipped_(True), NOT lockFocus(): a plain NSImage context is y-up,
    # but bubble_outline() is authored in the bubble views' `isFlipped` y-down
    # space. Rendering it y-up mirrors the silhouette vertically — the nub lands
    # on the edge AWAY from the pet while the stroked outline stays correct, so
    # you see two arrows and an 8 pt body offset. Horizontal nubs are unaffected,
    # which is why left/right looked fine and above/below did not.
    image.lockFocusFlipped_(True)
    NSColor.clearColor().set()
    NSBezierPath.fillRect_(NSMakeRect(0, 0, width, height))
    NSColor.whiteColor().set()
    bubble_outline(width, height, side, radius, nub, target=target).fill()
    image.unlockFocus()
    return image


class ShapedEffectView(NSVisualEffectView):
    """A vibrancy view whose hit region is the bubble silhouette, not its frame.

    The panel underneath is a plain rectangle, so an ordinary view keeps
    swallowing clicks in the transparent corners and on the flanks of the nub —
    places where you can see straight through to the app behind. This answers
    hit tests against the very outline :func:`apply_shape` last cut into the
    mask, so what you can click is exactly what you can see.
    """

    def hitTest_(self, point):
        shape = getattr(self, "shape", None)
        if shape is None:                       # not cut yet: behave normally
            return objc.super(ShapedEffectView, self).hitTest_(point)
        side, radius, nub = shape[:3]
        target = shape[3] if len(shape) > 3 else None
        local = self.convertPoint_fromView_(point, self.superview())
        size = self.bounds().size
        # bubble_outline() is authored y-down; NSVisualEffectView is not flipped.
        y = local.y if self.isFlipped() else size.height - local.y
        if not outline_contains((local.x, y), size.width, size.height,
                                side, radius, nub, target=target):
            return None
        return objc.super(ShapedEffectView, self).hitTest_(point)


def make_effect_view(width, height, shaped=False):
    """A configured dark vibrancy view (``BUBBLE_MATERIAL`` = FullScreenUI, the
    thickest/frostiest dark material), ready to be a panel's content view.

    ``state = active`` is the load-bearing setting: these panels are almost never
    key, and the default (follow window active state) would drop the blur to a
    flat grey whenever focus is elsewhere — i.e. always.
    """
    cls = ShapedEffectView if shaped else NSVisualEffectView
    view = cls.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))
    view.setMaterial_(BUBBLE_MATERIAL)
    view.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
    view.setState_(NSVisualEffectStateActive)
    view.setEmphasized_(False)
    view.setWantsLayer_(True)
    return view


_SHAPE_SIGS = {}


def _view_key(effect_view):
    try:
        return int(objc.pyobjc_id(effect_view))
    except Exception:
        return id(effect_view)


def apply_shape(effect_view, width, height, side, radius, nub=NUB, target=None):
    """Resize a vibrancy view and re-cut its mask to the current bubble shape."""
    norm_target = ((round(float(target[0]), 1), round(float(target[1]), 1))
                   if target is not None else None)
    sig = (round(float(width), 2), round(float(height), 2), side,
           round(float(radius), 2), round(float(nub), 2), norm_target)
    key = _view_key(effect_view)
    cached = _SHAPE_SIGS.get(key)
    has_mask = effect_view.maskImage() is not None if hasattr(effect_view, "maskImage") else True
    has_size = True
    if hasattr(effect_view, "frame"):
        fsize = effect_view.frame().size
        has_size = (round(float(fsize.width), 2), round(float(fsize.height), 2)) == (sig[0], sig[1])
    if cached != sig or not has_mask or not has_size:
        effect_view.setFrameSize_(NSMakeSize(width, height))
        effect_view.setMaskImage_(mask_image(width, height, side, radius, nub, target=target))
        if len(_SHAPE_SIGS) > 256:
            _SHAPE_SIGS.clear()
        _SHAPE_SIGS[key] = sig
    if isinstance(effect_view, ShapedEffectView):
        effect_view.shape = (side, radius, nub, target)     # same cut, for hit testing


__all__ = [
    "NUB", "NUB_HALF", "RADII", "BUBBLE_MATERIAL",
    "nub_margins", "body_rect", "nub_triangle", "chat_height", "rows_that_fit",
    "bezier_body", "bezier_nub", "bubble_outline", "outline_contains",
    "paint_frame", "mask_image", "ShapedEffectView", "make_effect_view",
    "apply_shape",
]
