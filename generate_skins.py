#!/usr/bin/env python3
"""Generator for the 8 non-main pet skins' SVGs (Cassette is hand-authored and kept intact).

Each character has a dedicated `render_<skin>(state, color)` builder producing a
self-contained 200x200 SVG compatible with macOS AppKit / CoreSVG (`NSImage`),
dual light/dark desktop backgrounds, 96pt display scale, horizontal mirroring,
and `face-contract.json` phosphor colours.

Re-run any time after editing a character builder or PHOSPHOR_HEX:
    python3 generate_skins.py
"""
import os
from pathlib import Path

from skins import PHOSPHOR_HEX, STATES          # both from face-contract.json

HERE = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------------------
# Shared vector primitives
# ---------------------------------------------------------------------------

def _ground_shadow(cx=100, cy=182, rx=52, ry=8):
    """Soft two-layer ambient ground shadow matching Cassette's grounding."""
    return (
        f'<ellipse cx="{cx}" cy="{cy}" rx="{rx * 1.15:.1f}" ry="{ry * 1.15:.1f}" '
        f'fill="#12101a" opacity=".10"/>'
        f'<ellipse cx="{cx}" cy="{cy}" rx="{rx:.1f}" ry="{ry:.1f}" '
        f'fill="#12101a" opacity=".20"/>'
    )


def _kawaii_eye(cx, cy, rx, ry, outline="#1f1926", iris_color="#4b3556",
                look_dx=0.0, look_dy=0.0, sparkle=1.0):
    """Glossy expressive dark kawaii eye with lower iris sheen and catchlights."""
    ix = cx + look_dx
    iy = cy + ry * 0.28 + look_dy * 0.4
    hx1 = cx - rx * 0.30 + look_dx * 0.35
    hy1 = cy - ry * 0.32 + look_dy * 0.35
    hx2 = cx + rx * 0.34 + look_dx * 0.35
    hy2 = cy + ry * 0.38 + look_dy * 0.35
    return (
        f'<ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="{rx:.1f}" ry="{ry:.1f}" fill="{outline}"/>'
        f'<ellipse cx="{ix:.1f}" cy="{iy:.1f}" rx="{rx * 0.68:.1f}" ry="{ry * 0.42:.1f}" '
        f'fill="{iris_color}" opacity=".85"/>'
        f'<ellipse cx="{hx1:.1f}" cy="{hy1:.1f}" rx="{rx * 0.36 * sparkle:.1f}" '
        f'ry="{ry * 0.34 * sparkle:.1f}" fill="#ffffff"/>'
        f'<circle cx="{hx2:.1f}" cy="{hy2:.1f}" r="{max(1.1, rx * 0.16 * sparkle):.1f}" '
        f'fill="#ffffff" opacity=".92"/>'
    )


def _sweatdrop(x, y, scale=1.0):
    """Dainty anime sweatdrop for flustered error states."""
    return (
        f'<g transform="translate({x:.1f},{y:.1f}) scale({scale:.2f})">'
        f'<path d="M0 -8 C4 -2 6 2 6 5 A6 6 0 1 1 -6 5 C-6 2 -4 -2 0 -8 Z" '
        f'fill="#9de8ff" stroke="#3b6e8c" stroke-width="1.6" stroke-linejoin="round"/>'
        f'<ellipse cx="-1.8" cy="3.5" rx="1.5" ry="2.4" fill="#ffffff" opacity=".85"/>'
        f'</g>'
    )


def _state_emote(cx, cy, state, color, outline, scale=1.0, motif="spark"):
    """Crisp, 100%-opaque floating state emblem in exact PHOSPHOR_HEX[state].

    Always placed in an un-opacified `<g>` so AppKit/CoreSVG renders solid
    contract-colour pixels (`alpha == 255`) for `test_face_render.py`.
    """
    if state == "idle":
        if motif == "bolt":
            shape = (
                f'<path d="M3 -12 L-8 1 L-1 1 L-4 12 L9 -1 L2 -1 Z" '
                f'fill="{color}" stroke="{outline}" stroke-width="1.8" stroke-linejoin="round"/>'
            )
        elif motif == "star":
            shape = (
                f'<path d="M0 -11 L3.3 -3.6 L11 -2.5 L5.2 2.8 L6.8 10.5 L0 6.6 '
                f'L-6.8 10.5 L-5.2 2.8 L-11 -2.5 L-3.3 -3.6 Z" '
                f'fill="{color}" stroke="{outline}" stroke-width="1.8" stroke-linejoin="round"/>'
                f'<circle cx="-2.4" cy="-2.8" r="1.8" fill="#ffffff" opacity=".8"/>'
            )
        elif motif == "heart":
            shape = (
                f'<path d="M0 10.2 C-5.5 6.0 -11.2 1.8 -11.2 -3.6 '
                f'C-11.2 -7.6 -8.0 -10.2 -4.5 -10.2 C-2.2 -10.2 -0.6 -8.8 0 -7.2 '
                f'C0.6 -8.8 2.2 -10.2 4.5 -10.2 C8.0 -10.2 11.2 -7.6 11.2 -3.6 '
                f'C11.2 1.8 5.5 6.0 0 10.2 Z" '
                f'fill="{color}" stroke="{outline}" stroke-width="1.9" stroke-linejoin="round"/>'
                f'<ellipse cx="-4.8" cy="-4.6" rx="2.0" ry="1.3" transform="rotate(-24 -4.8 -4.6)" '
                f'fill="#ffffff" opacity=".78"/>'
            )
        else:
            shape = (
                f'<path d="M0 -10.5 Q1.8 -1.8 10.5 0 Q1.8 1.8 0 10.5 Q-1.8 1.8 -10.5 0 Q-1.8 -1.8 0 -10.5 Z" '
                f'fill="{color}" stroke="{outline}" stroke-width="1.7" stroke-linejoin="round"/>'
                f'<circle cx="-9" cy="8" r="2.8" fill="{color}" stroke="{outline}" stroke-width="1.4"/>'
            )
    elif state == "listening":
        shape = (
            f'<circle cx="-5" cy="2" r="4.3" fill="{color}" stroke="{outline}" stroke-width="1.7"/>'
            f'<path d="M1 -5 A9.5 9.5 0 0 1 1 9" fill="none" stroke="{color}" stroke-width="3.4" stroke-linecap="round"/>'
            f'<path d="M6.5 -10 A15.5 15.5 0 0 1 6.5 14" fill="none" stroke="{color}" stroke-width="3.2" stroke-linecap="round"/>'
        )
    elif state == "thinking":
        shape = (
            f'<circle cx="-7" cy="9" r="3.0" fill="{color}" stroke="{outline}" stroke-width="1.5"/>'
            f'<circle cx="-1" cy="2" r="4.5" fill="{color}" stroke="{outline}" stroke-width="1.6"/>'
            f'<circle cx="7" cy="-6" r="6.5" fill="{color}" stroke="{outline}" stroke-width="1.7"/>'
            f'<circle cx="5" cy="-8" r="1.8" fill="#ffffff" opacity=".75"/>'
        )
    elif state == "talking":
        shape = (
            f'<path d="M-4 -9.5 C4.5 -10.5 10.5 -4.5 9.5 3 C8.5 8.5 3 11.5 -3 10.5 L-9.5 13.5 L-7.2 7 '
            f'C-11.5 3 -10.5 -7 -4 -9.5 Z" fill="{color}" stroke="{outline}" stroke-width="1.8" stroke-linejoin="round"/>'
            f'<circle cx="-3.2" cy="1" r="1.6" fill="#ffffff"/>'
            f'<circle cx="1.4" cy="1" r="1.6" fill="#ffffff"/>'
            f'<circle cx="6.0" cy="1" r="1.6" fill="#ffffff"/>'
        )
    elif state == "error":
        shape = (
            f'<path d="M-2.8 -11.5 L2.8 -11.5 L2.0 2.5 L-2.0 2.5 Z" fill="{color}" stroke="{outline}" stroke-width="1.6" stroke-linejoin="round"/>'
            f'<circle cx="0" cy="8.5" r="3.2" fill="{color}" stroke="{outline}" stroke-width="1.6"/>'
        )
    elif state == "sleeping":
        shape = (
            f'<path d="M-11 3 H-3 L-11 11 H-3" fill="none" stroke="{color}" stroke-width="2.8" '
            f'stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M0 -9 H11 L0 3 H11" fill="none" stroke="{color}" stroke-width="3.2" '
            f'stroke-linecap="round" stroke-linejoin="round"/>'
        )
    else:  # offline
        shape = (
            f'<rect x="-10" y="-5.5" width="20" height="11" rx="5.5" fill="{color}" stroke="{outline}" stroke-width="1.7"/>'
            f'<rect x="-4.5" y="-1.6" width="9" height="3.2" rx="1.6" fill="#ffffff" opacity=".75"/>'
        )
    return f'<g transform="translate({cx:.1f},{cy:.1f}) scale({scale:.2f})">{shape}</g>'


# ---------------------------------------------------------------------------
# 1. PIKACHU — Warm golden chibi companion with curved ears, bolt tail & cheeks
# ---------------------------------------------------------------------------

def _render_pikachu(state, color):
    outline = "#5e380a"

    # Subtle organic ear tilt per state (kept clear of floating emote)
    ear_angles = {
        "idle": (-18, 18),
        "listening": (-11, 11),
        "thinking": (-12, 26),
        "talking": (-16, 16),
        "error": (-30, 26),
        "sleeping": (-45, 45),
        "offline": (-28, 24),
    }
    la, ra = ear_angles[state]

    defs = f"""<defs>
      <radialGradient id="pika_body" cx="42%" cy="32%" r="68%">
        <stop offset="0%" stop-color="#fff494"/>
        <stop offset="55%" stop-color="#ffd83b"/>
        <stop offset="100%" stop-color="#f0ad16"/>
      </radialGradient>
      <linearGradient id="pika_ear" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#ffeb75"/>
        <stop offset="100%" stop-color="#f7be22"/>
      </linearGradient>
      <linearGradient id="pika_tail" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#ffea68"/>
        <stop offset="100%" stop-color="#f4b41a"/>
      </linearGradient>
      <radialGradient id="pika_cheek" cx="38%" cy="35%" r="65%">
        <stop offset="0%" stop-color="#ff7466"/>
        <stop offset="100%" stop-color="#e33329"/>
      </radialGradient>
      <clipPath id="pika_ear_l_clip">
        <path d="M0 0 C-9 -16 -12 -39 -2 -53 C8 -39 11 -16 5 0 Z"/>
      </clipPath>
      <clipPath id="pika_ear_r_clip">
        <path d="M0 0 C-5 -16 -8 -39 2 -53 C12 -39 9 -16 0 0 Z"/>
      </clipPath>
    </defs>"""

    # Classic stepped lightning bolt tail peeking behind left side
    tail = f"""
      <g stroke="{outline}" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round">
        <path d="M62 146 L42 138 L46 124 L25 115 L32 95 L18 89 L28 69 L53 81 L43 99 L59 107 L51 122 L65 129 L61 139 L70 142 Z"
              fill="url(#pika_tail)"/>
        <path d="M62 146 L46 139 L49 129 L63 135 L68 142 Z" fill="#9a5520" stroke="none"/>
      </g>
    """

    # Curved organic ears with crisp clipped black tips + subtle sheen
    left_ear = f"""
      <g transform="translate(69,63) rotate({la})">
        <g clip-path="url(#pika_ear_l_clip)">
          <path d="M0 0 C-9 -16 -12 -39 -2 -53 C8 -39 11 -16 5 0 Z" fill="url(#pika_ear)"/>
          <path d="M-15 -32 Q-2 -27 13 -35 L13 -58 L-15 -58 Z" fill="#25202b"/>
          <path d="M-4 -36 Q-2 -45 0 -49" stroke="#453d52" stroke-width="2.0" stroke-linecap="round" fill="none"/>
        </g>
        <path d="M0 0 C-9 -16 -12 -39 -2 -53 C8 -39 11 -16 5 0 Z"
              fill="none" stroke="{outline}" stroke-width="2.7" stroke-linejoin="round"/>
      </g>
    """
    right_ear = f"""
      <g transform="translate(131,63) rotate({ra})">
        <g clip-path="url(#pika_ear_r_clip)">
          <path d="M0 0 C-5 -16 -8 -39 2 -53 C12 -39 9 -16 0 0 Z" fill="url(#pika_ear)"/>
          <path d="M-13 -35 Q2 -27 15 -32 L15 -58 L-13 -58 Z" fill="#25202b"/>
          <path d="M0 -49 Q2 -45 4 -36" stroke="#453d52" stroke-width="2.0" stroke-linecap="round" fill="none"/>
        </g>
        <path d="M0 0 C-5 -16 -8 -39 2 -53 C12 -39 9 -16 0 0 Z"
              fill="none" stroke="{outline}" stroke-width="2.7" stroke-linejoin="round"/>
      </g>
    """

    # Chibi head + plump torso silhouette
    body = f"""
      <path d="M100 47
               C128 47 149 63 152 87
               C157 98 160 112 152 123
               C148 128 144 132 141 135
               C147 146 147 162 136 170
               C127 176 113 176 100 176
               C87 176 73 176 64 170
               C53 162 53 146 59 135
               C56 132 52 128 48 123
               C40 112 43 98 48 87
               C51 63 72 47 100 47 Z"
            fill="url(#pika_body)" stroke="{outline}" stroke-width="2.8" stroke-linejoin="round"/>
      <path d="M76 59 Q100 50 124 59" fill="none" stroke="#fff9c4" stroke-width="3.2" stroke-linecap="round" opacity=".65"/>
    """

    # Peeking little feet + tucked paws
    feet_paws = f"""
      <ellipse cx="75" cy="173" rx="11" ry="5.5" fill="#f7be22" stroke="{outline}" stroke-width="2.4"/>
      <ellipse cx="125" cy="173" rx="11" ry="5.5" fill="#f7be22" stroke="{outline}" stroke-width="2.4"/>
      <path d="M67 143 C71 156 84 159 88 150 C90 145 86 139 80 139"
            fill="#ffd83b" stroke="{outline}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M133 143 C129 156 116 159 112 150 C110 145 114 139 120 139"
            fill="#ffd83b" stroke="{outline}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
    """

    # Iconic rosy cheeks with soft gloss
    cheeks = """
      <circle cx="62" cy="113" r="11.5" fill="url(#pika_cheek)"/>
      <ellipse cx="58.5" cy="109" rx="3.4" ry="2.0" fill="#ffb8b0" opacity=".55"/>
      <circle cx="138" cy="113" r="11.5" fill="url(#pika_cheek)"/>
      <ellipse cx="134.5" cy="109" rx="3.4" ry="2.0" fill="#ffb8b0" opacity=".55"/>
    """

    # Sweet nose
    nose = f'<ellipse cx="100" cy="104" rx="2.7" ry="1.8" fill="{outline}"/>'

    # 7 distinct, super sweet facial expressions
    lx, rx, ey = 79.0, 121.0, 93.0
    if state == "idle":
        face_expr = (
            _kawaii_eye(lx, ey, 8.7, 9.5, outline=outline, iris_color="#704210")
            + _kawaii_eye(rx, ey, 8.7, 9.5, outline=outline, iris_color="#704210")
            + nose
            + f'<path d="M90.5 110.5 Q95.2 115.5 100 111.0 Q104.8 115.5 109.5 110.5" '
              f'fill="none" stroke="{outline}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    elif state == "listening":
        face_expr = (
            _kawaii_eye(lx, ey - 1, 9.0, 10.6, outline=outline, iris_color="#704210", sparkle=1.1)
            + _kawaii_eye(rx, ey - 1, 9.0, 10.6, outline=outline, iris_color="#704210", sparkle=1.1)
            + nose
            + f'<ellipse cx="100" cy="114.0" rx="4.4" ry="5.0" fill="#d44252" stroke="{outline}" stroke-width="2.1"/>'
            + '<ellipse cx="100" cy="116.3" rx="2.6" ry="2.0" fill="#ff8fa3"/>'
        )
    elif state == "thinking":
        face_expr = (
            _kawaii_eye(lx, ey, 8.4, 9.2, outline=outline, iris_color="#704210", look_dx=1.8, look_dy=-1.4)
            + _kawaii_eye(rx, ey, 8.4, 9.2, outline=outline, iris_color="#704210", look_dx=1.8, look_dy=-1.4)
            + f'<path d="M113 80 Q122 76 129 81" fill="none" stroke="{outline}" stroke-width="2.3" stroke-linecap="round"/>'
            + nose
            + f'<path d="M94 113.5 Q98 110.5 102 113.5 Q105 115.5 108 112.5" '
              f'fill="none" stroke="{outline}" stroke-width="2.4" stroke-linecap="round"/>'
        )
    elif state == "talking":
        face_expr = (
            f'<path d="M70 95 Q79 83 88 95" fill="none" stroke="{outline}" stroke-width="3.2" stroke-linecap="round"/>'
            f'<path d="M112 95 Q121 83 130 95" fill="none" stroke="{outline}" stroke-width="3.2" stroke-linecap="round"/>'
            + nose
            + f'<path d="M89.5 110.0 Q95 114.0 100 110.0 Q105 114.0 110.5 110.0 '
              f'C110 119.5 105.5 123.5 100 123.5 C94.5 123.5 90 119.5 89.5 110.0 Z" '
              f'fill="#d44252" stroke="{outline}" stroke-width="2.2" stroke-linejoin="round"/>'
            + '<path d="M94 119.0 Q100 115.5 106 119.0 Q103 122.5 100 122.5 Q97 122.5 94 119.0 Z" fill="#ff8fa3"/>'
        )
    elif state == "error":
        face_expr = (
            f'<path d="M72 87 L85 93 L72 99" fill="none" stroke="{outline}" stroke-width="3.0" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M128 87 L115 93 L128 99" fill="none" stroke="{outline}" stroke-width="3.0" stroke-linecap="round" stroke-linejoin="round"/>'
            + nose
            + f'<path d="M91 114.5 Q95.5 110.5 100 114.5 Q104.5 118.5 109 114.5" '
              f'fill="none" stroke="{outline}" stroke-width="2.5" stroke-linecap="round"/>'
            + _sweatdrop(49, 77, scale=0.95)
        )
    elif state == "sleeping":
        face_expr = (
            f'<path d="M71 94 Q79 101 87 94" fill="none" stroke="{outline}" stroke-width="2.8" stroke-linecap="round"/>'
            f'<path d="M113 94 Q121 101 129 94" fill="none" stroke="{outline}" stroke-width="2.8" stroke-linecap="round"/>'
            + nose
            + f'<circle cx="100" cy="113.5" r="2.8" fill="#d44252" stroke="{outline}" stroke-width="1.9"/>'
        )
    else:  # offline
        face_expr = (
            f'<path d="M71 94 H87" fill="none" stroke="{outline}" stroke-width="2.8" stroke-linecap="round"/>'
            f'<path d="M113 94 H129" fill="none" stroke="{outline}" stroke-width="2.8" stroke-linecap="round"/>'
            + nose
            + f'<path d="M94 113.5 H106" fill="none" stroke="{outline}" stroke-width="2.4" stroke-linecap="round"/>'
        )

    # Integrated solid PHOSPHOR_HEX[state] collar bell + floating electric spark/emote
    collar_and_bell = f"""
      <path d="M76 136 Q100 144 124 136" fill="none" stroke="{outline}" stroke-width="4.4" stroke-linecap="round"/>
      <path d="M76 136 Q100 144 124 136" fill="none" stroke="#e04b3a" stroke-width="2.2" stroke-linecap="round"/>
      <circle cx="100" cy="145.5" r="7.5" fill="{color}" stroke="{outline}" stroke-width="2.2"/>
      <line x1="94.5" y1="145.5" x2="105.5" y2="145.5" stroke="{outline}" stroke-width="1.5"/>
      <circle cx="97.5" cy="142.8" r="1.8" fill="#ffffff" opacity=".8"/>
    """
    emote_pos = (134, 22) if state == "sleeping" else (172, 56)
    emote = _state_emote(emote_pos[0], emote_pos[1], state, color, outline, scale=1.05, motif="bolt")

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'{defs}'
        f'{_ground_shadow(100, 181, 50, 7.5)}'
        f'{tail}{left_ear}{right_ear}{body}{feet_paws}{cheeks}{face_expr}{collar_and_bell}{emote}'
        f'</svg>\n'
    )


# ---------------------------------------------------------------------------
# 2. KIRBY — Cotton-candy puffball with iconic blue-iris eyes & berry shoes
# ---------------------------------------------------------------------------

def _kirby_eye(cx, cy, rx=8.2, ry=15.5, look_dx=0.0, look_dy=0.0, eye_id="l"):
    """Authentic tall Kirby eye with deep indigo top, sky-blue iris crescent, and crisp catchlight."""
    clip_id = f"kirby_eye_{eye_id}"
    return (
        f'<defs>'
        f'  <clipPath id="{clip_id}">'
        f'    <ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="{rx:.1f}" ry="{ry:.1f}"/>'
        f'  </clipPath>'
        f'  <linearGradient id="{clip_id}_iris" x1="0" y1="0" x2="0" y2="1">'
        f'    <stop offset="0%" stop-color="#1e6ee6"/>'
        f'    <stop offset="100%" stop-color="#69dbff"/>'
        f'  </linearGradient>'
        f'</defs>'
        f'<g clip-path="url(#{clip_id})">'
        f'  <ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="{rx:.1f}" ry="{ry:.1f}" fill="#171b3b"/>'
        f'  <ellipse cx="{cx + look_dx:.1f}" cy="{cy + ry * 0.44 + look_dy * 0.4:.1f}" '
        f'           rx="{rx * 0.88:.1f}" ry="{ry * 0.56:.1f}" fill="url(#{clip_id}_iris)"/>'
        f'  <ellipse cx="{cx + look_dx * 0.35:.1f}" cy="{cy - ry * 0.08 + look_dy * 0.35:.1f}" '
        f'           rx="{rx * 0.54:.1f}" ry="{ry * 0.38:.1f}" fill="#171b3b"/>'
        f'  <ellipse cx="{cx - rx * 0.14 + look_dx * 0.4:.1f}" cy="{cy - ry * 0.38 + look_dy * 0.4:.1f}" '
        f'           rx="{rx * 0.54:.1f}" ry="{ry * 0.38:.1f}" fill="#ffffff"/>'
        f'  <circle cx="{cx + rx * 0.25 + look_dx * 0.4:.1f}" cy="{cy + ry * 0.52 + look_dy * 0.4:.1f}" '
        f'          r="{rx * 0.16:.1f}" fill="#ffffff" opacity=".88"/>'
        f'</g>'
        f'<ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="{rx:.1f}" ry="{ry:.1f}" '
        f'fill="none" stroke="#171b3b" stroke-width="1.4"/>'
    )


def _render_kirby(state, color):
    outline = "#8c2952"
    shoe_outline = "#6e1635"
    eye_stroke = "#4b1633"

    defs = f"""<defs>
      <radialGradient id="kirby_body" cx="38%" cy="30%" r="68%">
        <stop offset="0%" stop-color="#ffe3ef"/>
        <stop offset="52%" stop-color="#ff9ec2"/>
        <stop offset="100%" stop-color="#ef6e9e"/>
      </radialGradient>
      <radialGradient id="kirby_arm" cx="40%" cy="35%" r="65%">
        <stop offset="0%" stop-color="#ffd9e8"/>
        <stop offset="100%" stop-color="#f57aa8"/>
      </radialGradient>
      <linearGradient id="kirby_shoe" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#f74c7b"/>
        <stop offset="60%" stop-color="#cc1d4d"/>
        <stop offset="100%" stop-color="#940e34"/>
      </linearGradient>
      <radialGradient id="kirby_cheek" cx="40%" cy="35%" r="65%">
        <stop offset="0%" stop-color="#ff6b98"/>
        <stop offset="100%" stop-color="#f2497d"/>
      </radialGradient>
    </defs>"""

    # Iconic plump berry-red shoes
    shoes = f"""
      <g transform="translate(68,159) rotate(-14)">
        <ellipse cx="0" cy="0" rx="23" ry="13.5" fill="url(#kirby_shoe)" stroke="{shoe_outline}" stroke-width="2.6"/>
        <path d="M-12 -5 Q-2 -10 10 -5" fill="none" stroke="#ff9db9" stroke-width="2.6" stroke-linecap="round" opacity=".7"/>
      </g>
      <g transform="translate(132,159) rotate(14)">
        <ellipse cx="0" cy="0" rx="23" ry="13.5" fill="url(#kirby_shoe)" stroke="{shoe_outline}" stroke-width="2.6"/>
        <path d="M-10 -5 Q2 -10 12 -5" fill="none" stroke="#ff9db9" stroke-width="2.6" stroke-linecap="round" opacity=".7"/>
      </g>
    """

    # Stubby arms behind/beside body per state
    arm_poses = {
        "idle":      ((41, 110, -24), (159, 96, 38)),
        "listening": ((40, 99, -40),  (160, 99, 40)),
        "thinking":  ((44, 119, -15), (153, 86, 52)),
        "talking":   ((41, 86, -34),  (159, 86, 34)),
        "error":     ((40, 90, -38),  (160, 90, 38)),
        "sleeping":  ((46, 123, -12), (154, 123, 12)),
        "offline":   ((46, 122, -14), (154, 122, 14)),
    }
    l_arm, r_arm = arm_poses[state]
    arms_back = ""
    if l_arm:
        arms_back += (
            f'<ellipse cx="0" cy="0" rx="18" ry="12.5" fill="url(#kirby_arm)" '
            f'stroke="{outline}" stroke-width="2.6" transform="translate({l_arm[0]},{l_arm[1]}) rotate({l_arm[2]})"/>'
        )
    if r_arm:
        arms_back += (
            f'<ellipse cx="0" cy="0" rx="18" ry="12.5" fill="url(#kirby_arm)" '
            f'stroke="{outline}" stroke-width="2.6" transform="translate({r_arm[0]},{r_arm[1]}) rotate({r_arm[2]})"/>'
        )

    # Plump round marshmallow body
    body = f"""
      <circle cx="100" cy="105" r="57" fill="url(#kirby_body)" stroke="{outline}" stroke-width="2.8"/>
      <path d="M68 66 Q98 51 128 64" fill="none" stroke="#fff3f8" stroke-width="3.4" stroke-linecap="round" opacity=".75"/>
    """

    front_arm = ""

    # Rosy oval cheeks
    cheeks = """
      <ellipse cx="62" cy="113" rx="10.5" ry="6.0" fill="url(#kirby_cheek)" opacity=".88"/>
      <ellipse cx="138" cy="113" rx="10.5" ry="6.0" fill="url(#kirby_cheek)" opacity=".88"/>
    """

    # 7 distinct sweet Kirby facial expressions
    lx, rx, ey = 83.0, 117.0, 91.0
    if state == "idle":
        face_expr = (
            _kirby_eye(lx, ey, eye_id="idle_l")
            + _kirby_eye(rx, ey, eye_id="idle_r")
            + f'<path d="M93.5 113.5 Q100 119.5 106.5 113.5" fill="none" '
              f'stroke="{eye_stroke}" stroke-width="2.6" stroke-linecap="round"/>'
        )
    elif state == "listening":
        face_expr = (
            _kirby_eye(lx, ey - 1, rx=8.5, ry=16.5, eye_id="list_l")
            + _kirby_eye(rx, ey - 1, rx=8.5, ry=16.5, eye_id="list_r")
            + f'<ellipse cx="100" cy="116.5" rx="5.5" ry="6.5" fill="#c92a55" stroke="{eye_stroke}" stroke-width="2.2"/>'
            + '<ellipse cx="100" cy="119.2" rx="3.4" ry="2.6" fill="#ff85ad"/>'
        )
    elif state == "thinking":
        face_expr = (
            _kirby_eye(lx, ey, look_dx=1.8, look_dy=-2.2, eye_id="think_l")
            + _kirby_eye(rx, ey, look_dx=1.8, look_dy=-2.2, eye_id="think_r")
            + f'<circle cx="104.5" cy="115.5" r="3.4" fill="#c92a55" stroke="{eye_stroke}" stroke-width="2.0"/>'
        )
    elif state == "talking":
        face_expr = (
            f'<path d="M74 95 Q83 80 92 95" fill="none" stroke="{eye_stroke}" stroke-width="3.4" stroke-linecap="round"/>'
            f'<path d="M108 95 Q117 80 126 95" fill="none" stroke="{eye_stroke}" stroke-width="3.4" stroke-linecap="round"/>'
            f'<path d="M89 110.5 Q100 112.5 111 110.5 C111 124.5 105.5 127.5 100 127.5 '
            f'C94.5 127.5 89 124.5 89 110.5 Z" fill="#c92a55" stroke="{eye_stroke}" stroke-width="2.3" stroke-linejoin="round"/>'
            f'<path d="M93 121.5 Q100 117.5 107 121.5 Q104 126.2 100 126.2 Q96 126.2 93 121.5 Z" fill="#ff85ad"/>'
        )
    elif state == "error":
        face_expr = (
            f'<path d="M75 84 L89 91 L75 98" fill="none" stroke="{eye_stroke}" stroke-width="3.3" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M125 84 L111 91 L125 98" fill="none" stroke="{eye_stroke}" stroke-width="3.3" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M90 115 Q95 111 100 115 Q105 119 110 115" fill="none" stroke="{eye_stroke}" stroke-width="2.6" stroke-linecap="round"/>'
            + _sweatdrop(51, 69, scale=0.95)
        )
    elif state == "sleeping":
        face_expr = (
            f'<path d="M74 93 Q83 101 92 93" fill="none" stroke="{eye_stroke}" stroke-width="3.0" stroke-linecap="round"/>'
            f'<path d="M108 93 Q117 101 126 93" fill="none" stroke="{eye_stroke}" stroke-width="3.0" stroke-linecap="round"/>'
            f'<circle cx="100" cy="115" r="3.2" fill="#c92a55" stroke="{eye_stroke}" stroke-width="2.0"/>'
        )
    else:  # offline
        face_expr = (
            f'<path d="M74 93 H92" fill="none" stroke="{eye_stroke}" stroke-width="3.0" stroke-linecap="round"/>'
            f'<path d="M108 93 H126" fill="none" stroke="{eye_stroke}" stroke-width="3.0" stroke-linecap="round"/>'
            f'<path d="M94 115 H106" fill="none" stroke="{eye_stroke}" stroke-width="2.6" stroke-linecap="round"/>'
        )

    # Integrated solid PHOSPHOR_HEX[state] Warp Star companion / state emote
    emote = _state_emote(165, 42, state, color, outline, scale=1.18, motif="star")

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'{defs}'
        f'{_ground_shadow(100, 181, 52, 7.5)}'
        f'{shoes}{arms_back}{body}{cheeks}{face_expr}{front_arm}{emote}'
        f'</svg>\n'
    )


# ---------------------------------------------------------------------------
# 3. CLIPPY — Sculpted 3D chrome paperclip with big expressive eyes & brows
# ---------------------------------------------------------------------------

def _render_clippy(state, color):
    outline = "#334155"
    brow_col = "#243044"

    defs = """<defs>
      <linearGradient id="clippy_metal" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#f8fafc"/>
        <stop offset="35%" stop-color="#d5dee9"/>
        <stop offset="72%" stop-color="#9aa9bc"/>
        <stop offset="100%" stop-color="#e4ebf2"/>
      </linearGradient>
      <linearGradient id="clippy_sclera" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#ffffff"/>
        <stop offset="75%" stop-color="#f1f5f9"/>
        <stop offset="100%" stop-color="#d9e2ec"/>
      </linearGradient>
    </defs>"""

    # Authentic continuous coiled paperclip spiral:
    # inner leg up -> top inner arch -> inner right down -> bottom wide loop ->
    # outer left up -> top outer arch -> outer right down
    wire_d = (
        "M83 128 L83 68 "
        "A17 17 0 0 1 117 68 "
        "L117 140 "
        "C117 174 66 174 66 140 "
        "L66 56 "
        "A34 34 0 0 1 134 56 "
        "L134 134"
    )
    wire = f"""
      <path d="{wire_d}" fill="none" stroke="{outline}" stroke-width="15.5"
            stroke-linecap="round" stroke-linejoin="round"/>
      <path d="{wire_d}" fill="none" stroke="url(#clippy_metal)" stroke-width="10.2"
            stroke-linecap="round" stroke-linejoin="round"/>
      <path d="{wire_d}" fill="none" stroke="#ffffff" stroke-width="2.6"
            stroke-linecap="round" stroke-linejoin="round" opacity=".78"/>
    """

    # Sleek colored status grip sleeve on lower-right stem in solid PHOSPHOR_HEX[state]
    grip = f"""
      <rect x="125.5" y="102" width="17" height="24" rx="7.5"
            fill="{color}" stroke="{outline}" stroke-width="2.3"/>
      <line x1="130" y1="106.5" x2="130" y2="121.5" stroke="#ffffff"
            stroke-width="2.0" stroke-linecap="round" opacity=".75"/>
    """

    # Big glossy sclerae
    lx, rx, ey = 82.0, 118.0, 70.0
    sclerae = (
        f'<ellipse cx="{lx}" cy="{ey}" rx="15.0" ry="18.2" fill="url(#clippy_sclera)" '
        f'stroke="{outline}" stroke-width="2.5"/>'
        f'<ellipse cx="{rx}" cy="{ey}" rx="15.0" ry="18.2" fill="url(#clippy_sclera)" '
        f'stroke="{outline}" stroke-width="2.5"/>'
    )

    def _pupil(px, py, r_x=6.8, r_y=7.8):
        return (
            f'<ellipse cx="{px:.1f}" cy="{py:.1f}" rx="{r_x:.1f}" ry="{r_y:.1f}" fill="#1b2436"/>'
            f'<ellipse cx="{px:.1f}" cy="{py + r_y * 0.28:.1f}" rx="{r_x * 0.66:.1f}" ry="{r_y * 0.36:.1f}" fill="#3b5275"/>'
            f'<circle cx="{px - r_x * 0.32:.1f}" cy="{py - r_y * 0.34:.1f}" r="{r_x * 0.34:.1f}" fill="#ffffff"/>'
            f'<circle cx="{px + r_x * 0.34:.1f}" cy="{py + r_y * 0.34:.1f}" r="{max(1.1, r_x * 0.16):.1f}" fill="#ffffff" opacity=".9"/>'
        )

    if state == "idle":
        eyes_and_brows = (
            sclerae
            + _pupil(lx + 1.0, ey + 1.0)
            + _pupil(rx - 1.0, ey + 1.0)
            + f'<path d="M68 46 Q82 39 95 46" fill="none" stroke="{brow_col}" stroke-width="4.4" stroke-linecap="round"/>'
            + f'<path d="M105 46 Q118 39 132 46" fill="none" stroke="{brow_col}" stroke-width="4.4" stroke-linecap="round"/>'
        )
    elif state == "listening":
        eyes_and_brows = (
            sclerae
            + _pupil(lx + 0.5, ey - 1.0, r_x=7.4, r_y=8.8)
            + _pupil(rx - 0.5, ey - 1.0, r_x=7.4, r_y=8.8)
            + f'<path d="M67 42 Q82 32 95 42" fill="none" stroke="{brow_col}" stroke-width="4.4" stroke-linecap="round"/>'
            + f'<path d="M105 42 Q118 32 133 42" fill="none" stroke="{brow_col}" stroke-width="4.4" stroke-linecap="round"/>'
        )
    elif state == "thinking":
        eyes_and_brows = (
            sclerae
            + _pupil(lx + 3.4, ey - 3.6, r_x=6.4, r_y=7.4)
            + _pupil(rx + 3.4, ey - 3.6, r_x=6.4, r_y=7.4)
            + f'<path d="M68 47 Q82 46 95 48" fill="none" stroke="{brow_col}" stroke-width="4.4" stroke-linecap="round"/>'
            + f'<path d="M105 41 Q118 30 133 40" fill="none" stroke="{brow_col}" stroke-width="4.4" stroke-linecap="round"/>'
        )
    elif state == "talking":
        eyes_and_brows = (
            sclerae
            + f'<path d="M73 72 Q82 60 91 72" fill="none" stroke="#1b2436" stroke-width="3.8" stroke-linecap="round"/>'
            + f'<path d="M109 72 Q118 60 127 72" fill="none" stroke="#1b2436" stroke-width="3.8" stroke-linecap="round"/>'
            + f'<path d="M68 44 Q82 34 95 43" fill="none" stroke="{brow_col}" stroke-width="4.5" stroke-linecap="round"/>'
            + f'<path d="M105 43 Q118 34 132 44" fill="none" stroke="{brow_col}" stroke-width="4.5" stroke-linecap="round"/>'
        )
    elif state == "error":
        eyes_and_brows = (
            sclerae
            + f'<path d="M76 64 L88 76 M88 64 L76 76" fill="none" stroke="#1b2436" stroke-width="3.2" stroke-linecap="round"/>'
            + f'<path d="M112 64 L124 76 M124 64 L112 76" fill="none" stroke="#1b2436" stroke-width="3.2" stroke-linecap="round"/>'
            + f'<path d="M68 48 L95 42" fill="none" stroke="{brow_col}" stroke-width="4.4" stroke-linecap="round"/>'
            + f'<path d="M105 42 L132 48" fill="none" stroke="{brow_col}" stroke-width="4.4" stroke-linecap="round"/>'
            + _sweatdrop(48, 56, scale=0.9)
        )
    elif state == "sleeping":
        eyes_and_brows = (
            sclerae
            + f'<path d="M73 71 Q82 78 91 71" fill="none" stroke="#1b2436" stroke-width="3.2" stroke-linecap="round"/>'
            + f'<path d="M109 71 Q118 78 127 71" fill="none" stroke="#1b2436" stroke-width="3.2" stroke-linecap="round"/>'
            + f'<path d="M69 48 Q82 45 94 48" fill="none" stroke="{brow_col}" stroke-width="4.0" stroke-linecap="round"/>'
            + f'<path d="M106 48 Q118 45 131 48" fill="none" stroke="{brow_col}" stroke-width="4.0" stroke-linecap="round"/>'
        )
    else:  # offline
        eyes_and_brows = (
            sclerae
            + f'<path d="M73 70 H91" fill="none" stroke="#1b2436" stroke-width="3.2" stroke-linecap="round"/>'
            + f'<path d="M109 70 H127" fill="none" stroke="#1b2436" stroke-width="3.2" stroke-linecap="round"/>'
            + f'<path d="M69 47 H94" fill="none" stroke="{brow_col}" stroke-width="4.0" stroke-linecap="round"/>'
            + f'<path d="M106 47 H131" fill="none" stroke="{brow_col}" stroke-width="4.0" stroke-linecap="round"/>'
        )

    emote = _state_emote(162, 42, state, color, outline, scale=1.08, motif="spark")

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'{defs}'
        f'{_ground_shadow(100, 181, 42, 7)}'
        f'{wire}{grip}{eyes_and_brows}{emote}'
        f'</svg>\n'
    )


# ---------------------------------------------------------------------------
# 4. NYAN CAT — Toasted strawberry Pop-Tart kitty with pastel rainbow trail
# ---------------------------------------------------------------------------

def _render_nyancat(state, color):
    cat_outline = "#443d52"
    crust_outline = "#7c4f24"
    whisker_col = "#7a7290"

    defs = """<defs>
      <linearGradient id="nyan_crust" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#f9dc9e"/>
        <stop offset="100%" stop-color="#dea050"/>
      </linearGradient>
      <linearGradient id="nyan_icing" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#ffb5d8"/>
        <stop offset="100%" stop-color="#ff74af"/>
      </linearGradient>
      <radialGradient id="nyan_cat" cx="42%" cy="32%" r="68%">
        <stop offset="0%" stop-color="#e5e3ee"/>
        <stop offset="58%" stop-color="#b9b5c7"/>
        <stop offset="100%" stop-color="#938ea4"/>
      </radialGradient>
    </defs>"""

    # 6-band undulating pastel rainbow trail with clean wavy left edge (no gray box outline)
    rainbow_colors = ["#ff6b7a", "#ffa24c", "#ffe159", "#5ce08a", "#55bfff", "#a380ff"]
    bands = []
    for idx, rcol in enumerate(rainbow_colors):
        y0 = 80 + idx * 9.3
        y1 = y0 + 9.6
        bands.append(
            f'<path d="M12 {y0 + 3:.1f} Q26 {y0 - 4:.1f} 38 {y0 + 2:.1f} T60 {y0:.1f} '
            f'L60 {y1:.1f} T38 {y1 + 2:.1f} Q26 {y1 - 4:.1f} 12 {y1 + 3:.1f} '
            f'Q8 {(y0 + y1) / 2:.1f} 12 {y0 + 3:.1f} Z" fill="{rcol}"/>'
        )
    rainbow = f'<g>{"".join(bands)}</g>'

    # Trotting cat paws + curly tail
    paws_and_tail = f"""
      <path d="M44 126 C30 130 20 123 22 113 C23 108 30 108 32 114 C33 118 40 119 46 117"
            fill="url(#nyan_cat)" stroke="{cat_outline}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
      <ellipse cx="56" cy="150" rx="8.2" ry="10.8" fill="#b9b5c7" stroke="{cat_outline}" stroke-width="2.4" transform="rotate(14 56 150)"/>
      <ellipse cx="81" cy="152" rx="8.2" ry="10.8" fill="#b9b5c7" stroke="{cat_outline}" stroke-width="2.4" transform="rotate(-10 81 152)"/>
      <ellipse cx="109" cy="151" rx="8.2" ry="10.8" fill="#c9c5d6" stroke="{cat_outline}" stroke-width="2.4" transform="rotate(12 109 151)"/>
      <ellipse cx="131" cy="148" rx="8.2" ry="10.8" fill="#c9c5d6" stroke="{cat_outline}" stroke-width="2.4" transform="rotate(-14 131 148)"/>
    """

    # Golden toasted Pop-Tart body + scalloped pink frosting + sprinkles
    poptart = f"""
      <rect x="40" y="70" width="94" height="77" rx="18" fill="url(#nyan_crust)"
            stroke="{crust_outline}" stroke-width="2.7"/>
      <path d="M56 79 C66 76 76 80 86 77 C96 74 106 79 116 77 C124 76 127 85 126 95
               C128 106 127 119 125 130 C123 139 114 140 104 139 C93 137 83 140 73 138
               C61 136 51 139 50 128 C49 116 48 103 50 92 C50 84 51 80 56 79 Z"
            fill="url(#nyan_icing)" stroke="#cf538c" stroke-width="2.0" stroke-linejoin="round"/>
      <path d="M58 85 Q80 81 100 85" fill="none" stroke="#ffe1ef" stroke-width="2.4" stroke-linecap="round" opacity=".68"/>
      <g stroke-linecap="round" stroke-width="3.0">
        <line x1="60" y1="94" x2="66" y2="98" stroke="#fff3b0"/>
        <line x1="77" y1="90" x2="82" y2="95" stroke="#e03878"/>
        <line x1="59" y1="114" x2="65" y2="110" stroke="#75e3f5"/>
        <line x1="73" y1="126" x2="79" y2="129" stroke="#c09cff"/>
        <line x1="68" y1="106" x2="72" y2="111" stroke="#e03878"/>
        <line x1="84" y1="116" x2="88" y2="121" stroke="#fff3b0"/>
      </g>
    """

    # Plump kawaii silver-grey cat head (centered at x=120 so right side stays clear for emote)
    head = f"""
      <path d="M93 78 L86 52 Q85 48 90 50 L107 66 Z" fill="url(#nyan_cat)" stroke="{cat_outline}" stroke-width="2.6" stroke-linejoin="round"/>
      <path d="M147 78 L154 52 Q155 48 150 50 L133 66 Z" fill="url(#nyan_cat)" stroke="{cat_outline}" stroke-width="2.6" stroke-linejoin="round"/>
      <path d="M95 73 L91 57 L103 67 Z" fill="#ff9ebb"/>
      <path d="M145 73 L149 57 L137 67 Z" fill="#ff9ebb"/>
      <path d="M120 66
               C144 66 160 80 160 101
               C160 124 144 137 120 137
               C96 137 80 124 80 101
               C80 80 96 66 120 66 Z"
            fill="url(#nyan_cat)" stroke="{cat_outline}" stroke-width="2.7"/>
      <path d="M104 75 Q120 70 136 75" fill="none" stroke="#f5f4fa" stroke-width="2.2" stroke-linecap="round" opacity=".38"/>
      <g stroke="{whisker_col}" stroke-width="1.8" stroke-linecap="round">
        <line x1="77" y1="103" x2="86" y2="105"/>
        <line x1="76" y1="111" x2="86" y2="111"/>
        <line x1="154" y1="105" x2="164" y2="103"/>
        <line x1="154" y1="111" x2="165" y2="111"/>
      </g>
      <ellipse cx="95" cy="113" rx="7.2" ry="4.6" fill="#ff82aa" opacity=".82"/>
      <ellipse cx="145" cy="113" rx="7.2" ry="4.6" fill="#ff82aa" opacity=".82"/>
    """

    nose = f'<path d="M117.5 106 L122.5 106 L120 109.2 Z" fill="#ff6b98" stroke="{cat_outline}" stroke-width="1.4" stroke-linejoin="round"/>'
    lx, rx, ey = 104.0, 136.0, 99.0

    if state == "idle":
        face_expr = (
            _kawaii_eye(lx, ey, 6.6, 7.4, outline=cat_outline, iris_color="#494169")
            + _kawaii_eye(rx, ey, 6.6, 7.4, outline=cat_outline, iris_color="#494169")
            + nose
            + f'<path d="M111.5 113.5 Q115.8 118 120 113.5 Q124.2 118 128.5 113.5" '
              f'fill="none" stroke="{cat_outline}" stroke-width="2.3" stroke-linecap="round"/>'
        )
    elif state == "listening":
        face_expr = (
            _kawaii_eye(lx, ey - 1, 7.0, 8.4, outline=cat_outline, iris_color="#494169", sparkle=1.1)
            + _kawaii_eye(rx, ey - 1, 7.0, 8.4, outline=cat_outline, iris_color="#494169", sparkle=1.1)
            + nose
            + f'<ellipse cx="120" cy="116" rx="3.7" ry="4.2" fill="#d44252" stroke="{cat_outline}" stroke-width="1.9"/>'
        )
    elif state == "thinking":
        face_expr = (
            _kawaii_eye(lx, ey, 6.4, 7.2, outline=cat_outline, iris_color="#494169", look_dx=1.6, look_dy=-1.3)
            + _kawaii_eye(rx, ey, 6.4, 7.2, outline=cat_outline, iris_color="#494169", look_dx=1.6, look_dy=-1.3)
            + f'<path d="M129 86 Q136 82 142 86" fill="none" stroke="{cat_outline}" stroke-width="2.1" stroke-linecap="round"/>'
            + nose
            + f'<path d="M114 115 Q117.5 112.5 121 115 Q124 117 126.5 114" '
              f'fill="none" stroke="{cat_outline}" stroke-width="2.2" stroke-linecap="round"/>'
        )
    elif state == "talking":
        face_expr = (
            f'<path d="M96 100 Q104 90 112 100" fill="none" stroke="{cat_outline}" stroke-width="2.9" stroke-linecap="round"/>'
            f'<path d="M128 100 Q136 90 144 100" fill="none" stroke="{cat_outline}" stroke-width="2.9" stroke-linecap="round"/>'
            + nose
            + f'<path d="M111.5 112.5 Q115.8 116 120 112.5 Q124.2 116 128.5 112.5 '
              f'C128 121 124.2 124 120 124 C115.8 124 112 121 111.5 112.5 Z" '
              f'fill="#d44252" stroke="{cat_outline}" stroke-width="2.0" stroke-linejoin="round"/>'
            + '<path d="M115 120 Q120 117 125 120 Q122.5 123 120 123 Q117.5 123 115 120 Z" fill="#ff8fa3"/>'
        )
    elif state == "error":
        face_expr = (
            f'<path d="M97 94 L108 99 L97 104" fill="none" stroke="{cat_outline}" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M143 94 L132 99 L143 104" fill="none" stroke="{cat_outline}" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>'
            + nose
            + f'<path d="M111 116 Q115.5 112.5 120 116 Q124.5 119.5 129 116" '
              f'fill="none" stroke="{cat_outline}" stroke-width="2.2" stroke-linecap="round"/>'
            + _sweatdrop(78, 82, scale=0.88)
        )
    elif state == "sleeping":
        face_expr = (
            f'<path d="M96 100 Q104 106 112 100" fill="none" stroke="{cat_outline}" stroke-width="2.6" stroke-linecap="round"/>'
            f'<path d="M128 100 Q136 106 144 100" fill="none" stroke="{cat_outline}" stroke-width="2.6" stroke-linecap="round"/>'
            + nose
            + f'<circle cx="120" cy="115.5" r="2.5" fill="#d44252" stroke="{cat_outline}" stroke-width="1.8"/>'
        )
    else:  # offline
        face_expr = (
            f'<path d="M96 100 H112" fill="none" stroke="{cat_outline}" stroke-width="2.6" stroke-linecap="round"/>'
            f'<path d="M128 100 H144" fill="none" stroke="{cat_outline}" stroke-width="2.6" stroke-linecap="round"/>'
            + nose
            + f'<path d="M114 115.5 H126" fill="none" stroke="{cat_outline}" stroke-width="2.2" stroke-linecap="round"/>'
        )

    # Integrated solid PHOSPHOR_HEX[state] kawaii floating starlight + state emote (clear of ears!)
    mini_star = (
        f'<path d="M36 44 L38.5 50.5 L45 53 L38.5 55.5 L36 62 L33.5 55.5 L27 53 L33.5 50.5 Z" '
        f'fill="{color}" stroke="{cat_outline}" stroke-width="1.8" stroke-linejoin="round"/>'
    )
    emote = _state_emote(176, 40, state, color, cat_outline, scale=1.05, motif="star")

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'{defs}'
        f'{_ground_shadow(96, 181, 56, 7.5)}'
        f'{rainbow}{paws_and_tail}{poptart}{head}{face_expr}{mini_star}{emote}'
        f'</svg>\n'
    )


# ---------------------------------------------------------------------------
# 5. TAMAGOTCHI — Pastel mint-pearl egg handheld with glowing mini virtual pet
# ---------------------------------------------------------------------------

def _render_tamagotchi(state, color):
    shell_outline = "#327061"
    metal_outline = "#425466"
    screen_bg = "#14211e"

    defs = """<defs>
      <radialGradient id="tama_shell" cx="36%" cy="28%" r="72%">
        <stop offset="0%" stop-color="#f2fffb"/>
        <stop offset="48%" stop-color="#b6efe0"/>
        <stop offset="100%" stop-color="#76cfb8"/>
      </radialGradient>
      <linearGradient id="tama_plate" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#fffdf7"/>
        <stop offset="100%" stop-color="#f2ead9"/>
      </linearGradient>
      <linearGradient id="tama_ring" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#f8fafc"/>
        <stop offset="55%" stop-color="#cbd5e1"/>
        <stop offset="100%" stop-color="#94a3b8"/>
      </linearGradient>
    </defs>"""

    # Silver keychain ring & top clasp loop
    keychain = f"""
      <circle cx="100" cy="18" r="9.5" fill="none" stroke="{metal_outline}" stroke-width="5.2"/>
      <circle cx="100" cy="18" r="9.5" fill="none" stroke="url(#tama_ring)" stroke-width="2.6"/>
      <rect x="92" y="24" width="16" height="10" rx="4.5" fill="#92decb" stroke="{shell_outline}" stroke-width="2.4"/>
    """

    # Glossy sculpted pastel mint-pearl egg shell
    shell = f"""
      <path d="M100 31
               C139 31 167 74 167 115
               C167 156 139 175 100 175
               C61 175 33 156 33 115
               C33 74 61 31 100 31 Z"
            fill="url(#tama_shell)" stroke="{shell_outline}" stroke-width="2.8"/>
      <path d="M58 64 Q74 44 100 41" fill="none" stroke="#ffffff" stroke-width="3.6" stroke-linecap="round" opacity=".78"/>
      <circle cx="52" cy="75" r="2.6" fill="#ffffff" opacity=".72"/>
    """

    # Double-bezel warm-cream inner faceplate + recessed midnight-pine LCD screen
    faceplate = f"""
      <path d="M100 45
               C130 45 151 74 151 103
               C151 129 133 139 100 139
               C67 139 49 129 49 103
               C49 74 70 45 100 45 Z"
            fill="url(#tama_plate)" stroke="#62b39f" stroke-width="2.2"/>
      <path d="M62 50 L63.5 53.5 L67 55 L63.5 56.5 L62 60 L60.5 56.5 L57 55 L60.5 53.5 Z" fill="#f5b83d"/>
      <path d="M138 50 L139.5 53.5 L143 55 L139.5 56.5 L138 60 L136.5 56.5 L133 55 L136.5 53.5 Z" fill="#f26d94"/>
      <rect x="57" y="61" width="86" height="66" rx="13" fill="{screen_bg}" stroke="#2b4a42" stroke-width="2.6"/>
      <path d="M65 66 H135" fill="none" stroke="#ffffff" stroke-width="2.0" stroke-linecap="round" opacity=".10"/>
    """

    # Glowing solid PHOSPHOR_HEX[state] mini virtual-pet buddy inside the backlit screen!
    if state == "idle":
        screen_pet = (
            f'<g fill="{color}">'
            f'  <ellipse cx="86" cy="79" rx="5.5" ry="9" transform="rotate(-14 86 79)"/>'
            f'  <ellipse cx="114" cy="79" rx="5.5" ry="9" transform="rotate(14 114 79)"/>'
            f'  <ellipse cx="100" cy="99" rx="22" ry="18"/>'
            f'  <circle cx="77" cy="102" r="5"/><circle cx="123" cy="102" r="5"/>'
            f'</g>'
            f'<circle cx="91" cy="96" r="3.2" fill="{screen_bg}"/>'
            f'<circle cx="109" cy="96" r="3.2" fill="{screen_bg}"/>'
            f'<circle cx="90" cy="94.8" r="1.1" fill="#ffffff"/>'
            f'<circle cx="108" cy="94.8" r="1.1" fill="#ffffff"/>'
            f'<path d="M95 103 Q100 107.5 105 103" fill="none" stroke="{screen_bg}" stroke-width="2.3" stroke-linecap="round"/>'
            f'<path d="M131 72 C131 69 135 69 135 72 C135 69 139 69 139 72 C139 76 135 79 135 79 C135 79 131 76 131 72 Z" fill="{color}"/>'
        )
    elif state == "listening":
        screen_pet = (
            f'<g fill="{color}">'
            f'  <ellipse cx="86" cy="76" rx="5.2" ry="11" transform="rotate(-8 86 76)"/>'
            f'  <ellipse cx="114" cy="76" rx="5.2" ry="11" transform="rotate(8 114 76)"/>'
            f'  <ellipse cx="100" cy="99" rx="21.5" ry="18.5"/>'
            f'  <circle cx="77" cy="100" r="5"/><circle cx="123" cy="100" r="5"/>'
            f'</g>'
            f'<ellipse cx="91" cy="95" rx="3.1" ry="4.4" fill="{screen_bg}"/>'
            f'<ellipse cx="109" cy="95" rx="3.1" ry="4.4" fill="{screen_bg}"/>'
            f'<circle cx="90" cy="93.5" r="1.1" fill="#ffffff"/>'
            f'<circle cx="108" cy="93.5" r="1.1" fill="#ffffff"/>'
            f'<circle cx="100" cy="104.5" r="3.2" fill="{screen_bg}"/>'
            f'<path d="M130 71 A6 6 0 0 1 130 81" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round"/>'
            f'<path d="M134 68 A10 10 0 0 1 134 84" fill="none" stroke="{color}" stroke-width="2.0" stroke-linecap="round"/>'
        )
    elif state == "thinking":
        screen_pet = (
            f'<g fill="{color}">'
            f'  <ellipse cx="86" cy="79" rx="5.5" ry="9" transform="rotate(-14 86 79)"/>'
            f'  <ellipse cx="115" cy="81" rx="5.5" ry="9" transform="rotate(28 115 81)"/>'
            f'  <ellipse cx="99" cy="99" rx="21.5" ry="18"/>'
            f'  <circle cx="77" cy="103" r="4.8"/><circle cx="118" cy="106" r="4.8"/>'
            f'</g>'
            f'<circle cx="92" cy="94.5" r="3.1" fill="{screen_bg}"/>'
            f'<circle cx="109" cy="94.5" r="3.1" fill="{screen_bg}"/>'
            f'<circle cx="92.8" cy="93.2" r="1.1" fill="#ffffff"/>'
            f'<circle cx="109.8" cy="93.2" r="1.1" fill="#ffffff"/>'
            f'<path d="M96 104.5 Q99 102.5 102 104.5 Q104.5 106 106.5 104" fill="none" stroke="{screen_bg}" stroke-width="2.1" stroke-linecap="round"/>'
            f'<circle cx="128" cy="79" r="2.0" fill="{color}"/>'
            f'<circle cx="134" cy="73" r="3.2" fill="{color}"/>'
        )
    elif state == "talking":
        screen_pet = (
            f'<g fill="{color}">'
            f'  <ellipse cx="85" cy="77" rx="5.5" ry="9.5" transform="rotate(-18 85 77)"/>'
            f'  <ellipse cx="115" cy="77" rx="5.5" ry="9.5" transform="rotate(18 115 77)"/>'
            f'  <ellipse cx="100" cy="98" rx="22" ry="18"/>'
            f'  <circle cx="75" cy="93" r="5"/><circle cx="125" cy="93" r="5"/>'
            f'</g>'
            f'<path d="M86 96 Q91 90 96 96" fill="none" stroke="{screen_bg}" stroke-width="2.5" stroke-linecap="round"/>'
            f'<path d="M104 96 Q109 90 114 96" fill="none" stroke="{screen_bg}" stroke-width="2.5" stroke-linecap="round"/>'
            f'<path d="M93 102 H107 C107 109 103.5 111 100 111 C96.5 111 93 109 93 102 Z" fill="{screen_bg}"/>'
            f'<circle cx="128" cy="80" r="2.4" fill="{color}"/>'
            f'<path d="M130 80 V71 L136 73" fill="none" stroke="{color}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    elif state == "error":
        screen_pet = (
            f'<g fill="{color}">'
            f'  <ellipse cx="84" cy="82" rx="5.2" ry="8.5" transform="rotate(-30 84 82)"/>'
            f'  <ellipse cx="116" cy="82" rx="5.2" ry="8.5" transform="rotate(30 116 82)"/>'
            f'  <ellipse cx="100" cy="99" rx="21.5" ry="17.5"/>'
            f'  <circle cx="76" cy="96" r="4.8"/><circle cx="124" cy="96" r="4.8"/>'
            f'</g>'
            f'<path d="M87 92 L94 98 M94 92 L87 98" fill="none" stroke="{screen_bg}" stroke-width="2.4" stroke-linecap="round"/>'
            f'<path d="M106 92 L113 98 M113 92 L106 98" fill="none" stroke="{screen_bg}" stroke-width="2.4" stroke-linecap="round"/>'
            f'<path d="M93 105.5 Q96.5 102.5 100 105.5 Q103.5 108.5 107 105.5" fill="none" stroke="{screen_bg}" stroke-width="2.2" stroke-linecap="round"/>'
            f'<rect x="132" y="68" width="3.5" height="8.5" rx="1.6" fill="{color}"/>'
            f'<circle cx="133.8" cy="80.5" r="2.0" fill="{color}"/>'
        )
    elif state == "sleeping":
        screen_pet = (
            f'<g fill="{color}">'
            f'  <ellipse cx="84" cy="84" rx="5.2" ry="8" transform="rotate(-36 84 84)"/>'
            f'  <ellipse cx="116" cy="84" rx="5.2" ry="8" transform="rotate(36 116 84)"/>'
            f'  <ellipse cx="100" cy="102" rx="22" ry="16.5"/>'
            f'</g>'
            f'<path d="M87 99 Q91 103 95 99" fill="none" stroke="{screen_bg}" stroke-width="2.2" stroke-linecap="round"/>'
            f'<path d="M105 99 Q109 103 113 99" fill="none" stroke="{screen_bg}" stroke-width="2.2" stroke-linecap="round"/>'
            f'<circle cx="100" cy="106.5" r="2.1" fill="{screen_bg}"/>'
            f'<path d="M124 76 H129 L124 81 H129" fill="none" stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M131 69 H138 L131 76 H138" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    else:  # offline
        screen_pet = (
            f'<g fill="{color}">'
            f'  <ellipse cx="86" cy="82" rx="5" ry="8" transform="rotate(-22 86 82)"/>'
            f'  <ellipse cx="114" cy="82" rx="5" ry="8" transform="rotate(22 114 82)"/>'
            f'  <ellipse cx="100" cy="101" rx="21.5" ry="17"/>'
            f'</g>'
            f'<path d="M87 98 H95" fill="none" stroke="{screen_bg}" stroke-width="2.3" stroke-linecap="round"/>'
            f'<path d="M105 98 H113" fill="none" stroke="{screen_bg}" stroke-width="2.3" stroke-linecap="round"/>'
            f'<path d="M96 106 H104" fill="none" stroke="{screen_bg}" stroke-width="2.1" stroke-linecap="round"/>'
            f'<rect x="126" y="72" width="12" height="5" rx="2.5" fill="{color}"/>'
        )

    # 3 tactile candy buttons (A, B, C) in a gentle smile curve
    buttons = """
      <g>
        <circle cx="74" cy="149" r="7.2" fill="#ff8aa8" stroke="#8c3b54" stroke-width="2.2"/>
        <circle cx="71.8" cy="146.5" r="2.0" fill="#ffffff" opacity=".7"/>
        <circle cx="100" cy="154" r="7.2" fill="#ffd66b" stroke="#8c6a1f" stroke-width="2.2"/>
        <circle cx="97.8" cy="151.5" r="2.0" fill="#ffffff" opacity=".7"/>
        <circle cx="126" cy="149" r="7.2" fill="#9cb8ff" stroke="#42588c" stroke-width="2.2"/>
        <circle cx="123.8" cy="146.5" r="2.0" fill="#ffffff" opacity=".7"/>
      </g>
    """

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'{defs}'
        f'{_ground_shadow(100, 182, 46, 7.5)}'
        f'{keychain}{shell}{faceplate}{screen_pet}{buttons}'
        f'</svg>\n'
    )


# ---------------------------------------------------------------------------
# Temporary legacy builders for remaining 5 skins (replaced one by one next)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 6. DALEK — Sculpted chibi bronze-gold collectible with glowing optic & ears
# ---------------------------------------------------------------------------

def _dalek_stud(cx, cy, r=5.6):
    return (
        f'<circle cx="{cx:.1f}" cy="{cy + 0.9:.1f}" r="{r:.1f}" fill="#4d3210" opacity=".65"/>'
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="url(#dalek_stud)" stroke="#4f3311" stroke-width="1.3"/>'
        f'<circle cx="{cx - r * 0.32:.1f}" cy="{cy - r * 0.34:.1f}" r="{r * 0.30:.1f}" fill="#fff6d6" opacity=".88"/>'
    )


def _render_dalek(state, color):
    outline = "#2c1e0d"

    defs = """<defs>
      <linearGradient id="dalek_metal" x1="0" y1="0" x2="1" y2="0">
        <stop offset="0%" stop-color="#7c521b"/>
        <stop offset="28%" stop-color="#d8a54e"/>
        <stop offset="48%" stop-color="#f7da8c"/>
        <stop offset="74%" stop-color="#b88334"/>
        <stop offset="100%" stop-color="#6b4514"/>
      </linearGradient>
      <radialGradient id="dalek_dome" cx="42%" cy="32%" r="68%">
        <stop offset="0%" stop-color="#fae19c"/>
        <stop offset="50%" stop-color="#cf9942"/>
        <stop offset="100%" stop-color="#7d521a"/>
      </radialGradient>
      <radialGradient id="dalek_stud" cx="35%" cy="30%" r="70%">
        <stop offset="0%" stop-color="#ffe8a6"/>
        <stop offset="60%" stop-color="#dfa94e"/>
        <stop offset="100%" stop-color="#9e6d24"/>
      </radialGradient>
      <radialGradient id="dalek_plunger" cx="38%" cy="32%" r="68%">
        <stop offset="0%" stop-color="#73665c"/>
        <stop offset="100%" stop-color="#382f29"/>
      </radialGradient>
    </defs>"""

    # Twin glowing dome-light lantern ears in solid PHOSPHOR_HEX[state]
    dome_lights = f"""
      <g transform="translate(65,48) rotate(-26)">
        <rect x="-5.5" y="0" width="11" height="6" rx="2" fill="#4f371b" stroke="{outline}" stroke-width="2.0"/>
        <path d="M-4.5 0 V-7 A4.5 4.5 0 0 1 4.5 -7 V0 Z" fill="{color}" stroke="{outline}" stroke-width="2.0"/>
        <circle cx="-1.5" cy="-7" r="1.4" fill="#ffffff" opacity=".82"/>
      </g>
      <g transform="translate(135,48) rotate(26)">
        <rect x="-5.5" y="0" width="11" height="6" rx="2" fill="#4f371b" stroke="{outline}" stroke-width="2.0"/>
        <path d="M-4.5 0 V-7 A4.5 4.5 0 0 1 4.5 -7 V0 Z" fill="{color}" stroke="{outline}" stroke-width="2.0"/>
        <circle cx="-1.5" cy="-7" r="1.4" fill="#ffffff" opacity=".82"/>
      </g>
    """

    # Rounded sculpted dome
    dome = f"""
      <path d="M60 85 A40 42 0 0 1 140 85 Z" fill="url(#dalek_dome)" stroke="{outline}" stroke-width="2.7" stroke-linejoin="round"/>
      <path d="M72 64 Q85 48 106 47" fill="none" stroke="#fff4cc" stroke-width="3.0" stroke-linecap="round" opacity=".62"/>
    """

    # Machined neck grille + upper/lower bronze collar bands
    neck = f"""
      <rect x="65" y="85" width="70" height="22" rx="3" fill="#271e15" stroke="{outline}" stroke-width="2.4"/>
      <g stroke="#52402b" stroke-width="2.2" stroke-linecap="round">
        <line x1="76" y1="88" x2="76" y2="104"/>
        <line x1="88" y1="88" x2="88" y2="104"/>
        <line x1="100" y1="88" x2="100" y2="104"/>
        <line x1="112" y1="88" x2="112" y2="104"/>
        <line x1="124" y1="88" x2="124" y2="104"/>
      </g>
      <rect x="59" y="82" width="82" height="6" rx="3" fill="url(#dalek_metal)" stroke="{outline}" stroke-width="2.0"/>
      <rect x="57" y="104" width="86" height="7" rx="3.5" fill="url(#dalek_metal)" stroke="{outline}" stroke-width="2.2"/>
    """

    # Compact chibi plunger arm (left) + gunstick emitter arm (right)
    arms = f"""
      <g stroke="{outline}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round">
        <circle cx="58" cy="117" r="6.5" fill="url(#dalek_stud)"/>
        <line x1="56" y1="117" x2="34" y2="109" stroke="#7d7268" stroke-width="5.2"/>
        <line x1="56" y1="117" x2="34" y2="109" stroke="{outline}" stroke-width="5.2" opacity=".35"/>
        <line x1="56" y1="116" x2="35" y2="108" stroke="#b3a79c" stroke-width="2.4"/>
        <path d="M35 100 C25 100 22 115 33 117 Z" fill="url(#dalek_plunger)"/>

        <circle cx="142" cy="117" r="6.5" fill="url(#dalek_stud)"/>
        <line x1="144" y1="117" x2="169" y2="109" stroke="#aba197" stroke-width="4.6"/>
        <line x1="144" y1="116" x2="168" y2="108" stroke="#e3ddd5" stroke-width="1.8"/>
        <circle cx="171" cy="108.5" r="3.6" fill="#d9a64e"/>
      </g>
    """

    # 3D tapered armored skirt + fender + hemispherical studs
    studs = (
        "".join(_dalek_stud(x, 125) for x in (73, 91, 109, 127))
        + "".join(_dalek_stud(x, 142) for x in (63, 81.5, 100, 118.5, 137))
        + "".join(_dalek_stud(x, 159) for x in (59, 79.5, 100, 120.5, 141))
    )
    skirt = f"""
      <path d="M56 111 L144 111 L154 170 Q154 175 148 175 L52 175 Q46 175 46 170 Z"
            fill="url(#dalek_metal)" stroke="{outline}" stroke-width="2.7" stroke-linejoin="round"/>
      <g stroke="#543814" stroke-width="1.4" opacity=".38">
        <line x1="82" y1="112" x2="78" y2="168"/>
        <line x1="100" y1="112" x2="100" y2="168"/>
        <line x1="118" y1="112" x2="122" y2="168"/>
      </g>
      <path d="M48 168 L152 168 L154 173 Q154 177 148 177 L52 177 Q46 177 46 173 Z"
            fill="#3b2c1a" stroke="{outline}" stroke-width="2.4" stroke-linejoin="round"/>
      {studs}
    """

    # Centered big chibi optic lens housing + luminous state-expressive iris in solid PHOSPHOR_HEX[state]
    ox, oy = 100.0, 64.0
    lens_housing = f"""
      <circle cx="{ox}" cy="{oy}" r="16.2" fill="#3a2c1c" stroke="{outline}" stroke-width="2.6"/>
      <circle cx="{ox}" cy="{oy}" r="13.2" fill="#c9953e" stroke="{outline}" stroke-width="1.6"/>
      <circle cx="{ox}" cy="{oy}" r="10.8" fill="#121015"/>
    """

    if state == "idle":
        optic = (
            f'<circle cx="{ox}" cy="{oy}" r="8.2" fill="{color}"/>'
            f'<circle cx="{ox}" cy="{oy}" r="4.0" fill="#121015" opacity=".35"/>'
            f'<circle cx="{ox - 3.2}" cy="{oy - 3.4}" r="2.6" fill="#ffffff" opacity=".88"/>'
        )
        side_emote = ""
    elif state == "listening":
        optic = (
            f'<circle cx="{ox}" cy="{oy}" r="9.6" fill="{color}"/>'
            f'<circle cx="{ox}" cy="{oy}" r="6.2" fill="none" stroke="#ffffff" stroke-width="1.6" opacity=".65"/>'
            f'<circle cx="{ox - 3.4}" cy="{oy - 3.6}" r="2.8" fill="#ffffff" opacity=".92"/>'
        )
        side_emote = _state_emote(168, 36, state, color, outline, scale=0.95)
    elif state == "thinking":
        optic = (
            f'<path d="M{ox} {oy - 9.2} L{ox + 3.2} {oy - 3.2} L{ox + 9.2} {oy} '
            f'L{ox + 3.2} {oy + 3.2} L{ox} {oy + 9.2} L{ox - 3.2} {oy + 3.2} '
            f'L{ox - 9.2} {oy} L{ox - 3.2} {oy - 3.2} Z" fill="{color}" transform="rotate(20 {ox} {oy})"/>'
            f'<circle cx="{ox - 2.4}" cy="{oy - 2.6}" r="2.0" fill="#ffffff" opacity=".82"/>'
        )
        side_emote = _state_emote(168, 34, state, color, outline, scale=0.95)
    elif state == "talking":
        optic = (
            f'<circle cx="{ox}" cy="{oy}" r="9.8" fill="{color}"/>'
            f'<circle cx="{ox}" cy="{oy}" r="4.8" fill="#ffffff" opacity=".45"/>'
            f'<circle cx="{ox - 3.4}" cy="{oy - 3.4}" r="2.6" fill="#ffffff" opacity=".92"/>'
        )
        side_emote = _state_emote(168, 36, state, color, outline, scale=0.95)
    elif state == "error":
        optic = (
            f'<path d="M{ox - 5.8} {oy - 5.8} L{ox + 5.8} {oy + 5.8} '
            f'M{ox + 5.8} {oy - 5.8} L{ox - 5.8} {oy + 5.8}" '
            f'fill="none" stroke="{color}" stroke-width="3.6" stroke-linecap="round"/>'
        )
        side_emote = _state_emote(168, 36, state, color, outline, scale=0.95)
    elif state == "sleeping":
        optic = (
            f'<path d="M{ox - 8.6} {oy + 1} A8.6 8.6 0 0 0 {ox + 8.6} {oy + 1} Z" fill="{color}"/>'
            f'<path d="M{ox - 9.8} {oy + 1} Q{ox} {oy + 4} {ox + 9.8} {oy + 1}" '
            f'fill="none" stroke="#c9953e" stroke-width="2.2" stroke-linecap="round"/>'
        )
        side_emote = _state_emote(166, 30, state, color, outline, scale=0.95)
    else:  # offline
        optic = f'<rect x="{ox - 7.5}" y="{oy - 1.8}" width="15" height="3.6" rx="1.8" fill="{color}"/>'
        side_emote = ""

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'{defs}'
        f'{_ground_shadow(100, 182, 56, 7.5)}'
        f'{dome_lights}{arms}{skirt}{neck}{dome}{lens_housing}{optic}{side_emote}'
        f'</svg>\n'
    )


# ---------------------------------------------------------------------------
# 7. TARDIS — Authentic BBC Police Box with glowing beacon, windows & badges
# ---------------------------------------------------------------------------

def _render_tardis(state, color):
    outline = "#06162b"
    rim = "#6cb2fa"

    win_palettes = {
        "idle":      ("#fff9de", "#ffe184", "#0e3e75", 0.48),
        "listening": ("#ebfdff", "#7eeefa", "#0e3e75", 0.52),
        "thinking":  ("#f5edff", "#c7a6ff", "#0e3e75", 0.48),
        "talking":   ("#fff3db", "#ffaa52", "#0e3e75", 0.60),
        "error":     ("#ffe9ec", "#ff7b8a", "#0e3e75", 0.54),
        "sleeping":  ("#334470", "#1e2a4a", "#4a6691", 0.20),
        "offline":   ("#222d3d", "#141c27", "#3f5573", 0.00),
    }
    win_top, win_bot, mullion, aura_op = win_palettes[state]

    defs = f"""<defs>
      <linearGradient id="tardis_body" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#216ec7"/>
        <stop offset="52%" stop-color="#0a4a91"/>
        <stop offset="100%" stop-color="#052f5e"/>
      </linearGradient>
      <linearGradient id="tardis_pillar_l" x1="0" y1="0" x2="1" y2="0">
        <stop offset="0%" stop-color="#2b7cd6"/>
        <stop offset="55%" stop-color="#0e529e"/>
        <stop offset="100%" stop-color="#063366"/>
      </linearGradient>
      <linearGradient id="tardis_pillar_r" x1="0" y1="0" x2="1" y2="0">
        <stop offset="0%" stop-color="#145aa8"/>
        <stop offset="55%" stop-color="#093f7d"/>
        <stop offset="100%" stop-color="#062c59"/>
      </linearGradient>
      <linearGradient id="tardis_roof" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#2b7cd6"/>
        <stop offset="60%" stop-color="#0d5099"/>
        <stop offset="100%" stop-color="#063161"/>
      </linearGradient>
      <linearGradient id="tardis_win" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="{win_top}"/>
        <stop offset="100%" stop-color="{win_bot}"/>
      </linearGradient>
      <radialGradient id="tardis_aura" cx="50%" cy="50%" r="50%">
        <stop offset="0%" stop-color="{color}" stop-opacity="{aura_op:.2f}"/>
        <stop offset="100%" stop-color="{color}" stop-opacity="0"/>
      </radialGradient>
    </defs>"""

    # Roof beacon aura + sculpted lantern housing with solid PHOSPHOR_HEX[state] glass
    aura = (
        f'<circle cx="100" cy="23" r="22" fill="url(#tardis_aura)"/>'
        if aura_op > 0 else ""
    )
    lantern = f"""
      {aura}
      <rect x="91" y="28.5" width="18" height="4.5" rx="1.4" fill="url(#tardis_roof)" stroke="{outline}" stroke-width="2.0"/>
      <rect x="93" y="18" width="14" height="11" rx="2.0" fill="{color}" stroke="{outline}" stroke-width="2.1"/>
      <line x1="96.2" y1="20" x2="96.2" y2="27" stroke="#ffffff" stroke-width="1.6" stroke-linecap="round" opacity=".82"/>
      <line x1="100" y1="18.2" x2="100" y2="28.8" stroke="{outline}" stroke-width="1.1" opacity=".45"/>
      <path d="M90.5 18.5 Q100 12.2 109.5 18.5 Z" fill="url(#tardis_roof)" stroke="{outline}" stroke-width="2.0" stroke-linejoin="round"/>
      <line x1="100" y1="13.5" x2="100" y2="10.2" stroke="{outline}" stroke-width="2.2" stroke-linecap="round"/>
    """

    # Tiered pyramid roof + overhanging cornice molding
    roof = f"""
      <path d="M74 37 L82 32.5 H118 L126 37 Z" fill="url(#tardis_roof)" stroke="{outline}" stroke-width="2.3" stroke-linejoin="round"/>
      <path d="M54 45.5 L66 37 H134 L146 45.5 Z" fill="url(#tardis_roof)" stroke="{outline}" stroke-width="2.4" stroke-linejoin="round"/>
      <line x1="68" y1="38.8" x2="132" y2="38.8" stroke="{rim}" stroke-width="1.4" stroke-linecap="round" opacity=".58"/>
      <rect x="46" y="44.5" width="108" height="5.2" rx="1.8" fill="url(#tardis_roof)" stroke="{outline}" stroke-width="2.3"/>
      <line x1="49" y1="46.0" x2="151" y2="46.0" stroke="{rim}" stroke-width="1.4" stroke-linecap="round" opacity=".58"/>
    """

    # Backlit "POLICE BOX" top fascia with crisp geometric vector glyphs
    sign_box = f"""
      <rect x="48" y="49.5" width="104" height="13.5" rx="2.0" fill="url(#tardis_body)" stroke="{outline}" stroke-width="2.4"/>
      <rect x="53.5" y="51.8" width="93" height="8.8" rx="1.4" fill="#070e1c" stroke="#2866b0" stroke-width="1.0"/>
      <g fill="none" stroke="#f4f8ff" stroke-width="1.25" stroke-linecap="round" stroke-linejoin="round">
        <path d="M68.5 58.3 V53.9 H70.9 C72.2 53.9 72.2 56.2 70.9 56.2 H68.5"/>
        <ellipse cx="76.5" cy="56.1" rx="2.0" ry="2.2"/>
        <path d="M81.5 53.9 V58.3 H84.4"/>
        <path d="M87.2 53.9 V58.3"/>
        <path d="M93.5 54.4 C91.8 53.4 90.0 54.3 90.0 56.1 C90.0 57.9 91.8 58.8 93.5 57.8"/>
        <path d="M99.2 53.9 H96.3 V58.3 H99.2 M96.3 56.1 H98.7"/>
        <path d="M107.0 58.3 V53.9 H109.4 C110.7 53.9 110.7 56.0 109.3 56.0 H107.0 M109.3 56.0 C110.9 56.0 110.9 58.3 109.4 58.3 H107.0"/>
        <ellipse cx="115.2" cy="56.1" rx="2.0" ry="2.2"/>
        <path d="M120.2 53.9 L123.8 58.3 M123.8 53.9 L120.2 58.3"/>
      </g>
    """

    # Main Police Box shell, fluted corner pillars & stepped plinth
    box_shell = f"""
      <rect x="50" y="62.5" width="100" height="104.5" fill="url(#tardis_body)" stroke="{outline}" stroke-width="2.5"/>
      <rect x="50" y="62.5" width="10.5" height="104.5" fill="url(#tardis_pillar_l)" stroke="{outline}" stroke-width="2.2"/>
      <line x1="54.2" y1="65" x2="54.2" y2="164" stroke="{rim}" stroke-width="1.3" stroke-linecap="round" opacity=".46"/>
      <rect x="139.5" y="62.5" width="10.5" height="104.5" fill="url(#tardis_pillar_r)" stroke="{outline}" stroke-width="2.2"/>
      <line x1="143.8" y1="65" x2="143.8" y2="164" stroke="#3c82cf" stroke-width="1.2" stroke-linecap="round" opacity=".42"/>
      <rect x="45.5" y="166.5" width="109" height="5.2" rx="1.6" fill="#0d4a8c" stroke="{outline}" stroke-width="2.3"/>
      <line x1="48" y1="168.0" x2="152" y2="168.0" stroke="{rim}" stroke-width="1.2" stroke-linecap="round" opacity=".50"/>
      <rect x="41.5" y="171.2" width="117" height="6.0" rx="2.0" fill="#082d59" stroke="{outline}" stroke-width="2.4"/>
      <line x1="44" y1="172.5" x2="156" y2="172.5" stroke="#2d77c7" stroke-width="1.0" stroke-linecap="round" opacity=".40"/>
    """

    # Center door stile (glowing doorway crack during talking!)
    seam_glow = (
        f'<line x1="100" y1="65" x2="100" y2="165" stroke="{color}" stroke-width="3.4" stroke-linecap="round" opacity=".45"/>'
        f'<line x1="100" y1="65" x2="100" y2="165" stroke="{color}" stroke-width="1.8" stroke-linecap="round"/>'
        f'<line x1="100" y1="66" x2="100" y2="164" stroke="#fff7e6" stroke-width="0.8" stroke-linecap="round" opacity=".82"/>'
        if state == "talking"
        else f'<line x1="100" y1="64" x2="100" y2="166" stroke="{outline}" stroke-width="2.0"/>'
    )

    # Row 1: 3x2 frosted glass window grids with crisp dark mullions
    def _window_block(wx, wy):
        panes = []
        for col in range(3):
            for row in range(2):
                px = wx + 2.2 + col * 9.5
                py = wy + 2.2 + row * 11.4
                panes.append(
                    f'<rect x="{px:.1f}" y="{py:.1f}" width="8.0" height="9.8" rx="0.9" fill="url(#tardis_win)"/>'
                    f'<line x1="{px + 1.4:.1f}" y1="{py + 1.6:.1f}" x2="{px + 3.4:.1f}" y2="{py + 1.6:.1f}" '
                    f'stroke="#ffffff" stroke-width="1.0" stroke-linecap="round" opacity=".35"/>'
                )
        return (
            f'<rect x="{wx:.1f}" y="{wy:.1f}" width="31.4" height="25.6" rx="1.5" '
            f'fill="{mullion}" stroke="{outline}" stroke-width="1.9"/>'
            + "".join(panes)
        )

    windows = _window_block(64.5, 67.5) + _window_block(104.1, 67.5)

    # Row 2: Authentic "PULL TO OPEN" plate (left door) & St. John Ambulance roundel (right door)
    row2_doors = f"""
      <rect x="64.5" y="98.0" width="31.4" height="23.0" rx="1.4" fill="#063366" stroke="{outline}" stroke-width="1.6"/>
      <line x1="66.5" y1="119.8" x2="94.0" y2="119.8" stroke="#3684db" stroke-width="1.1" opacity=".48"/>
      <rect x="68.5" y="101.2" width="23.4" height="16.4" rx="1.3" fill="#f4f7fb" stroke="{outline}" stroke-width="1.3"/>
      <g stroke="#112847" stroke-linecap="round">
        <line x1="72.0" y1="105.0" x2="88.0" y2="105.0" stroke-width="1.5"/>
        <line x1="73.5" y1="108.3" x2="86.5" y2="108.3" stroke-width="1.2"/>
        <line x1="72.2" y1="111.5" x2="87.8" y2="111.5" stroke-width="1.3"/>
        <line x1="74.5" y1="114.6" x2="85.5" y2="114.6" stroke-width="1.1"/>
      </g>
      <rect x="96.0" y="106.5" width="2.2" height="7.5" rx="1.0" fill="#dce6f2" stroke="{outline}" stroke-width="0.9"/>

      <rect x="104.1" y="98.0" width="31.4" height="23.0" rx="1.4" fill="#063366" stroke="{outline}" stroke-width="1.6"/>
      <line x1="106.1" y1="119.8" x2="133.6" y2="119.8" stroke="#3684db" stroke-width="1.1" opacity=".48"/>
      <circle cx="119.8" cy="109.5" r="7.2" fill="#091a33" stroke="#eef4fc" stroke-width="1.5"/>
      <path d="M119.8 104.2 L121.7 107.6 L125.1 109.5 L121.7 111.4 L119.8 114.8 L117.9 111.4 L114.5 109.5 L117.9 107.6 Z"
            fill="#f4f8ff"/>
      <circle cx="106.8" cy="109.5" r="1.5" fill="#dce6f2" stroke="{outline}" stroke-width="0.8"/>
    """

    # Row 3 & Row 4: Carved recessed bevel panels
    lower_panels = []
    for px in (64.5, 104.1):
        for py in (125.5, 145.5):
            lower_panels.append(
                f'<rect x="{px:.1f}" y="{py:.1f}" width="31.4" height="16.5" rx="1.4" '
                f'fill="#073569" stroke="{outline}" stroke-width="1.6"/>'
                f'<line x1="{px + 2.0:.1f}" y1="{py + 15.2:.1f}" x2="{px + 29.4:.1f}" y2="{py + 15.2:.1f}" '
                f'stroke="#3684db" stroke-width="1.1" opacity=".48"/>'
            )

    emote = _state_emote(170, 34, state, color, outline, scale=1.02, motif="spark")

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'{defs}'
        f'{_ground_shadow(100, 181.5, 55, 7.5)}'
        f'{lantern}{roof}{box_shell}{sign_box}{seam_glow}{windows}{row2_doors}{"".join(lower_panels)}{emote}'
        f'</svg>\n'
    )


# ---------------------------------------------------------------------------
# 8. HELLO KITTY — Detailed horizontally mirrored kawaii plush Hugging Tiny Chum
# ---------------------------------------------------------------------------

def _render_hellokitty(state, color):
    outline = "#3a282c"
    muted = (state == "offline")

    head_hi = "#f4eff5" if muted else "#ffffff"
    head_mid = "#ebe3ed" if muted else "#fffafc"
    head_sh = "#d6ccd9" if muted else "#f0e1eb"

    pink_hi = "#dfbecb" if muted else "#ffc6dd"
    pink_mid = "#c99eb0" if muted else "#ff94bc"
    pink_lo = "#ae7f93" if muted else "#e66596"

    dress_hi = "#dcc0cc" if muted else "#ffb5d2"
    dress_mid = "#c598aa" if muted else "#ff8eb8"
    dress_lo = "#aa7a8f" if muted else "#e36394"

    bear_hi = "#d6c0aa" if muted else "#efc391"
    bear_mid = "#bd9f83" if muted else "#d59a63"
    bear_lo = "#9e7e62" if muted else "#b57743"
    bear_cream = "#efe5d5" if muted else "#fff7e5"
    bear_bow = "#dfc5d1" if muted else "#ffd4e5"

    nose_hi = "#dfd09f" if muted else "#ffe77a"
    nose_lo = "#bfa45e" if muted else "#f3b52e"
    blush_col = "#cfabb9" if muted else ("#ff94b8" if state == "talking" else "#ffb5ce")

    # Subtle posture shifts per state (always horizontally mirrored orientation)
    head_tilt = {
        "idle": -7.0,
        "listening": -5.0,
        "thinking": -10.0,
        "talking": -6.0,
        "error": -9.0,
        "sleeping": -11.0,
        "offline": -8.0,
    }[state]

    defs = f"""<defs>
      <radialGradient id="hk_head" cx="42%" cy="34%" r="68%">
        <stop offset="0%" stop-color="{head_hi}"/>
        <stop offset="68%" stop-color="{head_mid}"/>
        <stop offset="100%" stop-color="{head_sh}"/>
      </radialGradient>
      <linearGradient id="hk_pink" x1="20%" y1="0%" x2="80%" y2="100%">
        <stop offset="0%" stop-color="{pink_hi}"/>
        <stop offset="52%" stop-color="{pink_mid}"/>
        <stop offset="100%" stop-color="{pink_lo}"/>
      </linearGradient>
      <linearGradient id="hk_dress" x1="18%" y1="0%" x2="82%" y2="100%">
        <stop offset="0%" stop-color="{dress_hi}"/>
        <stop offset="55%" stop-color="{dress_mid}"/>
        <stop offset="100%" stop-color="{dress_lo}"/>
      </linearGradient>
      <radialGradient id="hk_bear" cx="38%" cy="32%" r="68%">
        <stop offset="0%" stop-color="{bear_hi}"/>
        <stop offset="62%" stop-color="{bear_mid}"/>
        <stop offset="100%" stop-color="{bear_lo}"/>
      </radialGradient>
      <linearGradient id="hk_nose" x1="20%" y1="0%" x2="80%" y2="100%">
        <stop offset="0%" stop-color="{nose_hi}"/>
        <stop offset="100%" stop-color="{nose_lo}"/>
      </linearGradient>
    </defs>"""

    # Fluffy round tail on viewer's LEFT hip (mirror of right tail)
    tail = (
        f'<g>'
        f'<ellipse cx="48.5" cy="147.0" rx="14.5" ry="13.5" fill="url(#hk_head)" '
        f'stroke="{outline}" stroke-width="3.0"/>'
        f'<path d="M38 151 C41 157 52 158 58 152" fill="none" stroke="{head_sh}" '
        f'stroke-width="2.6" stroke-linecap="round"/>'
        f'</g>'
    )

    # Plump white feet tucked under dress hem
    feet = (
        f'<g>'
        f'<path d="M62 162 C52 165 51 177 68 178 C81 178 88 174 88 166 Z" '
        f'fill="url(#hk_head)" stroke="{outline}" stroke-width="3.0" stroke-linejoin="round"/>'
        f'<path d="M86 164 C84 174 91 179 109 178 C124 177 125 166 115 161 Z" '
        f'fill="url(#hk_head)" stroke="{outline}" stroke-width="3.0" stroke-linejoin="round"/>'
        f'<path d="M58 173 Q68 176 80 173" fill="none" stroke="{head_sh}" stroke-width="1.8" stroke-linecap="round"/>'
        f'<path d="M92 174 Q106 176 117 172" fill="none" stroke="{head_sh}" stroke-width="1.8" stroke-linecap="round"/>'
        f'</g>'
    )

    # Pleated pink dress with scalloped hem & neckline gem
    dress = (
        f'<g>'
        f'<path d="M68 117 C57 132 49 147 52 159 C54 166 64 168 74 165 '
        f'C83 170 96 170 105 165 C115 167 126 164 129 156 '
        f'C128 142 122 127 112 117 Z" '
        f'fill="url(#hk_dress)" stroke="{outline}" stroke-width="3.1" stroke-linejoin="round"/>'
        f'<path d="M74 165 Q75.5 156 75 150" fill="none" stroke="{outline}" stroke-width="2.3" stroke-linecap="round"/>'
        f'<path d="M104 165 Q102.5 157 103 151" fill="none" stroke="{outline}" stroke-width="2.3" stroke-linecap="round"/>'
        f'<path d="M63 142 C61 151 64 159 73 160" fill="none" stroke="#ffffff" stroke-width="2.0" '
        f'stroke-linecap="round" opacity=".32"/>'
        # Subtle scoop collar & 100% opaque contract heart/gem charm
        f'<path d="M76 119 Q90 128 106 119" fill="none" stroke="{outline}" stroke-width="2.2" stroke-linecap="round" opacity=".55"/>'
        f'<circle cx="91.0" cy="127.0" r="3.4" fill="{color}" stroke="{outline}" stroke-width="1.4"/>'
        f'</g>'
    )

    # Tiny Chum teddy bear hugged on viewer's RIGHT (exact mirror of left teddy)
    teddy = (
        f'<g>'
        # Bear stubby lower body & legs peeking bottom-right
        f'<ellipse cx="148.5" cy="159.5" rx="11.0" ry="8.4" transform="rotate(-18 148.5 159.5)" '
        f'fill="url(#hk_bear)" stroke="{outline}" stroke-width="2.9"/>'
        f'<ellipse cx="126.5" cy="158.0" rx="11.0" ry="7.8" transform="rotate(14 126.5 158.0)" '
        f'fill="url(#hk_bear)" stroke="{outline}" stroke-width="2.9"/>'
        f'<path d="M122 141 C136 135 156 142 155 155 C153 164 136 165 124 158 Z" '
        f'fill="url(#hk_bear)" stroke="{outline}" stroke-width="2.9" stroke-linejoin="round"/>'
        # Bear stubby front paw (viewer's right)
        f'<ellipse cx="157.0" cy="147.0" rx="8.2" ry="6.4" transform="rotate(24 157.0 147.0)" '
        f'fill="url(#hk_bear)" stroke="{outline}" stroke-width="2.8"/>'
        # Bear head & ears tilted slightly clockwise (mirrored bear tilt)
        f'<g transform="translate(145.5,130.5) rotate(13)">'
        f'  <circle cx="-15.5" cy="-16.5" r="8.0" fill="url(#hk_bear)" stroke="{outline}" stroke-width="2.8"/>'
        f'  <ellipse cx="-15.0" cy="-15.8" rx="4.1" ry="3.8" fill="{bear_cream}"/>'
        f'  <circle cx="16.5" cy="-15.5" r="8.4" fill="url(#hk_bear)" stroke="{outline}" stroke-width="2.8"/>'
        f'  <ellipse cx="15.8" cy="-15.0" rx="4.2" ry="4.0" fill="{bear_cream}"/>'
        f'  <ellipse cx="0.0" cy="0.0" rx="23.4" ry="19.0" fill="url(#hk_bear)" stroke="{outline}" stroke-width="3.0"/>'
        # Subtle upper fur sheen
        f'  <ellipse cx="-6.0" cy="-9.5" rx="9.5" ry="4.0" fill="#ffffff" opacity=".18"/>'
        # Cream muzzle + tiny nose & inverted-v mouth
        f'  <ellipse cx="-2.0" cy="5.5" rx="7.8" ry="6.2" fill="{bear_cream}"/>'
        f'  <ellipse cx="-2.0" cy="3.6" rx="2.6" ry="1.8" fill="{outline}"/>'
        f'  <path d="M-2.0 5.2 V7.0 M-4.3 8.3 L-2.0 6.8 L0.3 8.3" fill="none" stroke="{outline}" '
        f'  stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>'
        # Glossy bear eyes
        f'  <circle cx="-11.0" cy="0.8" r="2.6" fill="{outline}"/>'
        f'  <circle cx="-11.8" cy="-0.1" r="0.8" fill="#ffffff"/>'
        f'  <circle cx="7.8" cy="1.4" r="2.6" fill="{outline}"/>'
        f'  <circle cx="7.0" cy="0.5" r="0.8" fill="#ffffff"/>'
        # Soft rosy dot cheeks on bear
        f'  <ellipse cx="-14.2" cy="5.4" rx="2.8" ry="1.6" fill="{blush_col}" opacity=".6"/>'
        f'  <ellipse cx="10.2" cy="5.8" rx="2.8" ry="1.6" fill="{blush_col}" opacity=".6"/>'
        # Tiny pastel-pink mini-bow seated snugly on teddy's outer-RIGHT ear (mirrored)
        f'  <g transform="translate(15.2,-18.8) rotate(22)">'
        f'    <path d="M-2 -1.2 C-6 -6.8 -12.5 -4.8 -11.2 1.0 C-10.2 5.4 -4.5 4.8 -1.8 1.5 Z" '
        f'    fill="{bear_bow}" stroke="{outline}" stroke-width="2.1" stroke-linejoin="round"/>'
        f'    <path d="M2 -1.2 C6 -6.8 12.5 -4.8 11.2 1.0 C10.2 5.4 4.5 4.8 1.8 1.5 Z" '
        f'    fill="{bear_bow}" stroke="{outline}" stroke-width="2.1" stroke-linejoin="round"/>'
        f'    <circle cx="0" cy="0.2" r="3.1" fill="{bear_bow}" stroke="{outline}" stroke-width="2.0"/>'
        f'  </g>'
        f'</g>'
        f'</g>'
    )

    # Hello Kitty's pink puffed sleeve & white mitten paw hugging rightwards onto bear
    hugging_arm = (
        f'<g>'
        f'<path d="M99 121 C114 119 126 127 124 140 C116 144 103 141 96 131 Z" '
        f'fill="url(#hk_dress)" stroke="{outline}" stroke-width="3.0" stroke-linejoin="round"/>'
        f'<path d="M106 125 Q114 125 119 131" fill="none" stroke="#ffffff" stroke-width="1.8" '
        f'stroke-linecap="round" opacity=".4"/>'
        f'<path d="M120 128 C131 125 140 130 139 139 C137 148 124 150 118 142 '
        f'C115 137 116 131 120 128 Z" fill="url(#hk_head)" stroke="{outline}" stroke-width="3.0" '
        f'stroke-linejoin="round"/>'
        f'<path d="M124 127 C127 123 132 124 132 128" fill="url(#hk_head)" '
        f'stroke="{outline}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>'
        f'</g>'
    )

    # Eye expressions (authentically mouthless Hello Kitty across all 7 states!)
    if state == "idle":
        eyes = (
            f'<ellipse cx="-27.0" cy="4.5" rx="4.5" ry="6.2" fill="{outline}"/>'
            f'<ellipse cx="-28.3" cy="2.2" rx="1.4" ry="2.0" fill="#ffffff" opacity=".88"/>'
            f'<ellipse cx="27.0" cy="4.5" rx="4.5" ry="6.2" fill="{outline}"/>'
            f'<ellipse cx="25.7" cy="2.2" rx="1.4" ry="2.0" fill="#ffffff" opacity=".88"/>'
        )
    elif state == "listening":
        eyes = (
            f'<ellipse cx="-27.0" cy="4.0" rx="4.9" ry="6.8" fill="{outline}"/>'
            f'<circle cx="-28.5" cy="1.4" r="1.8" fill="#ffffff"/>'
            f'<circle cx="-25.4" cy="6.6" r="1.0" fill="{color}"/>'
            f'<ellipse cx="27.0" cy="4.0" rx="4.9" ry="6.8" fill="{outline}"/>'
            f'<circle cx="25.5" cy="1.4" r="1.8" fill="#ffffff"/>'
            f'<circle cx="28.6" cy="6.6" r="1.0" fill="{color}"/>'
        )
    elif state == "thinking":
        eyes = (
            f'<ellipse cx="-27.5" cy="3.2" rx="4.5" ry="5.8" fill="{outline}"/>'
            f'<circle cx="-29.2" cy="0.8" r="1.6" fill="#ffffff" opacity=".92"/>'
            f'<ellipse cx="26.5" cy="3.2" rx="4.5" ry="5.8" fill="{outline}"/>'
            f'<circle cx="24.8" cy="0.8" r="1.6" fill="#ffffff" opacity=".92"/>'
            f'<path d="M-33 -6.5 Q-27.5 -9.5 -21.5 -6.5" fill="none" stroke="{outline}" '
            f'stroke-width="2.1" stroke-linecap="round"/>'
            f'<path d="M21.5 -6.5 Q27.5 -9.5 33 -6.5" fill="none" stroke="{outline}" '
            f'stroke-width="2.1" stroke-linecap="round"/>'
        )
    elif state == "talking":
        eyes = (
            f'<path d="M-33.5 6.5 Q-27.0 -2.0 -20.5 6.5" fill="none" stroke="{outline}" '
            f'stroke-width="3.4" stroke-linecap="round"/>'
            f'<path d="M20.5 6.5 Q27.0 -2.0 33.5 6.5" fill="none" stroke="{outline}" '
            f'stroke-width="3.4" stroke-linecap="round"/>'
            f'<path d="M-43 -27 L-41.5 -23 L-37.5 -21.5 L-41.5 -20 L-43 -16 L-44.5 -20 L-48.5 -21.5 L-44.5 -23 Z" '
            f'fill="{color}"/>'
        )
    elif state == "error":
        eyes = (
            f'<path d="M-33.0 0.0 L-22.5 4.8 L-33.0 9.6" fill="none" stroke="{outline}" '
            f'stroke-width="3.3" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M33.0 0.0 L22.5 4.8 L33.0 9.6" fill="none" stroke="{outline}" '
            f'stroke-width="3.3" stroke-linecap="round" stroke-linejoin="round"/>'
            + _sweatdrop(-43.0, -14.0, 0.92)
        )
    elif state == "sleeping":
        eyes = (
            f'<path d="M-33.2 4.5 Q-27.0 10.5 -20.8 4.5" fill="none" stroke="{outline}" '
            f'stroke-width="3.1" stroke-linecap="round"/>'
            f'<path d="M20.8 4.5 Q27.0 10.5 33.2 4.5" fill="none" stroke="{outline}" '
            f'stroke-width="3.1" stroke-linecap="round"/>'
        )
    else:  # offline
        eyes = (
            f'<ellipse cx="-27.0" cy="6.2" rx="4.2" ry="3.2" fill="{outline}" opacity=".85"/>'
            f'<line x1="-32.5" y1="4.0" x2="-21.5" y2="4.0" stroke="{outline}" stroke-width="2.4" stroke-linecap="round"/>'
            f'<ellipse cx="27.0" cy="6.2" rx="4.2" ry="3.2" fill="{outline}" opacity=".85"/>'
            f'<line x1="21.5" y1="4.0" x2="32.5" y2="4.0" stroke="{outline}" stroke-width="2.4" stroke-linecap="round"/>'
        )

    # Signature cheeks with twin dark-cocoa hash marks (exact Image 1 detail!)
    blushes = (
        f'<g>'
        f'<ellipse cx="-30.8" cy="15.2" rx="7.6" ry="4.3" fill="{blush_col}" opacity=".75"/>'
        f'<line x1="-33.2" y1="14.2" x2="-31.4" y2="16.4" stroke="{outline}" stroke-width="1.5" stroke-linecap="round"/>'
        f'<line x1="-29.6" y1="14.2" x2="-27.8" y2="16.4" stroke="{outline}" stroke-width="1.5" stroke-linecap="round"/>'
        f'<ellipse cx="30.8" cy="15.2" rx="7.6" ry="4.3" fill="{blush_col}" opacity=".75"/>'
        f'<line x1="27.8" y1="14.2" x2="29.6" y2="16.4" stroke="{outline}" stroke-width="1.5" stroke-linecap="round"/>'
        f'<line x1="31.4" y1="14.2" x2="33.2" y2="16.4" stroke="{outline}" stroke-width="1.5" stroke-linecap="round"/>'
        f'</g>'
    )

    # Signature 6 crisp whiskers (3 per cheek)
    whiskers = (
        f'<g stroke="{outline}" stroke-width="2.9" stroke-linecap="round" fill="none">'
        f'<path d="M-47 -2 Q-58 -4 -67 -3"/>'
        f'<path d="M-49 7 Q-60 8 -68 11"/>'
        f'<path d="M-45 17 Q-55 20 -62 25"/>'
        f'<path d="M47 -2 Q58 -4 67 -3"/>'
        f'<path d="M49 7 Q60 8 68 11"/>'
        f'<path d="M45 17 Q55 20 62 25"/>'
        f'</g>'
    )

    # Golden-yellow oval nose with gloss
    nose = (
        f'<ellipse cx="0.0" cy="12.2" rx="5.8" ry="4.1" fill="url(#hk_nose)" '
        f'stroke="{outline}" stroke-width="2.2"/>'
        f'<ellipse cx="-1.7" cy="10.9" rx="1.7" ry="1.0" fill="#ffffff" opacity=".82"/>'
    )

    # Signature puffy pink bow on viewer's RIGHT ear (horizontally mirrored, plush Sanrio scale!)
    bow = (
        f'<g transform="translate(32.0,-33.5) rotate(22) scale(1.14)">'
        # Soft cast shadow onto white ear
        f'<ellipse cx="0" cy="4.2" rx="22.5" ry="11.5" fill="#d9bdd0" opacity=".32"/>'
        # Left bow lobe + inner fold crease
        f'<path d="M-5.5 -4.2 C-14.5 -16.8 -28.5 -12.5 -27.2 0.8 '
        f'C-26.2 13.5 -13.2 16.0 -5.2 4.8 Z" '
        f'fill="url(#hk_pink)" stroke="{outline}" stroke-width="2.8" stroke-linejoin="round"/>'
        f'<path d="M-11.5 -3.5 C-15.5 -2.2 -15.5 3.2 -11.2 4.2" '
        f'fill="none" stroke="{outline}" stroke-width="2.1" stroke-linecap="round"/>'
        f'<ellipse cx="-19.0" cy="-5.2" rx="4.0" ry="2.2" transform="rotate(-24 -19.0 -5.2)" '
        f'fill="#ffffff" opacity=".48"/>'
        # Right bow lobe + inner fold crease
        f'<path d="M5.5 -4.2 C14.5 -16.8 28.5 -12.5 27.2 0.8 '
        f'C26.2 13.5 13.2 16.0 5.2 4.8 Z" '
        f'fill="url(#hk_pink)" stroke="{outline}" stroke-width="2.8" stroke-linejoin="round"/>'
        f'<path d="M11.5 -3.5 C15.5 -2.2 15.5 3.2 11.2 4.2" '
        f'fill="none" stroke="{outline}" stroke-width="2.1" stroke-linecap="round"/>'
        f'<ellipse cx="18.2" cy="-5.5" rx="4.0" ry="2.2" transform="rotate(24 18.2 -5.5)" '
        f'fill="#ffffff" opacity=".48"/>'
        # Plump round center knot
        f'<circle cx="0.0" cy="0.4" r="9.4" fill="url(#hk_pink)" stroke="{outline}" stroke-width="2.8"/>'
        f'<ellipse cx="-2.6" cy="-3.2" rx="3.2" ry="1.9" transform="rotate(-22 -2.6 -3.2)" '
        f'fill="#ffffff" opacity=".52"/>'
        f'</g>'
    )

    # Full tilted head assembly
    gloss_op = ".26" if muted else ".68"
    head = (
        f'<g transform="translate(94.0,77.0) rotate({head_tilt:.1f})">'
        # Seamless plump cat head with rounded ears
        f'<path d="M-21 -38.5 C-28 -55.0 -41 -56.5 -45.5 -44.0 '
        f'C-48.5 -35.5 -49.5 -26.5 -48.5 -20.5 '
        f'C-56.0 -11.5 -58.5 1.0 -55.5 14.0 '
        f'C-51.0 33.0 -29.5 42.5 0.0 42.5 '
        f'C29.5 42.5 51.0 33.0 55.5 14.0 '
        f'C58.5 1.0 56.0 -11.5 48.5 -20.5 '
        f'C49.5 -26.5 48.5 -35.5 45.5 -44.0 '
        f'C41 -56.5 28 -55.0 21 -38.5 '
        f'C8.5 -42.5 -8.5 -42.5 -21 -38.5 Z" '
        f'fill="url(#hk_head)" stroke="{outline}" stroke-width="3.2" stroke-linejoin="round"/>'
        # Soft top-left porcelain gloss highlight
        f'<ellipse cx="-16" cy="-24" rx="18" ry="8" transform="rotate(-12 -16 -24)" '
        f'fill="#ffffff" opacity="{gloss_op}"/>'
        f'{bow}{blushes}{eyes}{nose}{whiskers}'
        f'</g>'
    )

    # Floating state emblem at top-LEFT (mirrored position of Image 1's top-right heart!)
    emote = _state_emote(26, 28, state, color, outline, scale=1.02, motif="heart")

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'{defs}'
        f'{_ground_shadow(97, 181.0, 56, 7.2)}'
        f'{tail}{feet}{dress}{teddy}{hugging_arm}{head}{emote}'
        f'</svg>\n'
    )


# skin_id -> {"render": (state, color) -> svg_str}
CHARACTERS = {
    "pikachu":    {"render": _render_pikachu},
    "kirby":      {"render": _render_kirby},
    "clippy":     {"render": _render_clippy},
    "nyancat":    {"render": _render_nyancat},
    "tamagotchi": {"render": _render_tamagotchi},
    "dalek":      {"render": _render_dalek},
    "tardis":     {"render": _render_tardis},
    "hellokitty": {"render": _render_hellokitty},
}


def _write_svg_file(target, svg):
    """Atomic write; resolves `target` on the write side as well, so the file
    touched is exactly the caller's validated path."""
    target = Path(target).resolve()
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(svg)
    os.replace(str(tmp), str(target))


# The only file names generate_all may ever write — built from the STATES
# constant, so a name can never smuggle directory components in.
_KNOWN_NAMES = {f"pet-{state}.svg" for state in STATES}


def generate_all(out_dir):
    written = []
    root = Path(out_dir).resolve()
    for skin_id, spec in CHARACTERS.items():
        skin_dir = root / skin_id
        skin_dir.mkdir(parents=True, exist_ok=True)
        render_fn = spec["render"]
        for state in STATES:
            svg = render_fn(state, PHOSPHOR_HEX[state])
            name = f"pet-{state}.svg"
            if name not in _KNOWN_NAMES:
                raise ValueError(f"unknown skin file name: {name!r}")
            target = (skin_dir / name).resolve()
            if not str(target).startswith(str(root) + os.sep):
                raise ValueError(f"refusing to write outside the assets dir: {target}")
            _write_svg_file(target, svg)
            written.append(str(target))
    return written


if __name__ == "__main__":
    files = generate_all(os.path.join(HERE, "assets"))
    print(f"generated {len(files)} skin SVGs")
