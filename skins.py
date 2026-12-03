#!/usr/bin/env python3
"""Skin registry for the Ayra pet — which character art is currently shown.

Pure module, no AppKit — `ayra_pet_mac.py` and `generate_skins.py` both import this
for the single list of skin ids/labels and the one path-resolution rule.
"""
import json
import os
import sys

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
_BUNDLED_CONTRACT = os.path.join(HERE, "face-contract.json")
CONTRACT_PATH = (
    _BUNDLED_CONTRACT
    if os.path.exists(_BUNDLED_CONTRACT)
    else os.path.join(HERE, "..", "face-contract.json")
)

# What the pet drew before face-contract.json existed. Used only if the contract
# cannot be read, so a missing data file degrades the pet instead of killing it.
_PRE_CONTRACT = {"states": [
    {"name": "idle", "phosphor": "#ffb02e", "roam": True, "bob": 5},
    {"name": "listening", "phosphor": "#3fe0f0", "roam": False, "bob": 3},
    {"name": "thinking", "phosphor": "#b48cff", "roam": False, "bob": 3.5},
    {"name": "talking", "phosphor": "#ff9142", "roam": False, "bob": 2},
    {"name": "error", "phosphor": "#ff5566", "roam": False, "bob": 6},
]}


def _load_contract(path=CONTRACT_PATH):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        print(f"[ayra-pet] face contract unreadable ({exc}) - five pre-contract faces only",
              flush=True)
        return _PRE_CONTRACT


_CONTRACT = _load_contract()
STATES = tuple(s["name"] for s in _CONTRACT["states"])
PHOSPHOR_HEX = {s["name"]: s["phosphor"] for s in _CONTRACT["states"]}
FALLBACK = {s["name"]: s["fallback"] for s in _CONTRACT["states"] if s.get("fallback")}
BEHAVIOUR = {s["name"]: {"roam": s["roam"], "bob": s["bob"]} for s in _CONTRACT["states"]}
LIVENESS = dict(_CONTRACT.get("liveness", {}))

SKINS = [
    {"id": "cassette",   "label": "Cassette"},
    {"id": "clippy",     "label": "Clippy"},
    {"id": "pikachu",    "label": "Pikachu"},
    {"id": "kirby",      "label": "Kirby"},
    {"id": "nyancat",    "label": "Nyan Cat"},
    {"id": "tamagotchi", "label": "Tamagotchi"},
    {"id": "dalek",      "label": "Dalek"},
    {"id": "tardis",     "label": "TARDIS"},
    {"id": "hellokitty", "label": "Hello Kitty"},
]
SKIN_IDS = [s["id"] for s in SKINS]
DEFAULT_SKIN = "cassette"

# Same phosphor values as the SVGs, the GNOME extension and the web CSS. Lives
# here — the one module both ayra_pet_mac.py and chat_bubble.py import — so the
# drawing modules never import each other (a lazy cross-import between them
# re-executes one of them as a second module object under a script start, which
# makes PyObjC try to register its NSView subclasses twice and crash the app).
PHOSPHOR = {name: tuple(round(int(code[i:i + 2], 16) / 255, 2) for i in (1, 3, 5))
            for name, code in PHOSPHOR_HEX.items()}
GLASS = (0.090, 0.078, 0.051)

HELLO_KITTY_SKIN_ID = "hellokitty"
HELLO_KITTY_TEXT_RGB = (1.0, 0.98, 0.99)
HELLO_KITTY_MIC_OFF_RGB = (1.0, 0.62, 0.78)


def is_hellokitty_skin(skin_id):
    return str(skin_id or "").strip().lower() == HELLO_KITTY_SKIN_ID


def chat_text_rgb_override(skin_id):
    return HELLO_KITTY_TEXT_RGB if is_hellokitty_skin(skin_id) else None


def mic_chip_rgb_for(skin_id, voice_state, face_state):
    if is_hellokitty_skin(skin_id) and str(voice_state or "off") not in (
        "listening", "thinking", "speaking", "error"
    ):
        return HELLO_KITTY_MIC_OFF_RGB
    return PHOSPHOR.get(face_state, PHOSPHOR["idle"])


def is_valid_skin(skin_id):
    return skin_id in SKIN_IDS


def skin_path(skin_id, state):
    """Absolute path to one state's SVG for one skin. Falls back to the default skin
    and/or "idle" on a bad value, so a stale/hand-edited config can never crash image
    loading — it just shows the closest valid thing."""
    if not is_valid_skin(skin_id):
        skin_id = DEFAULT_SKIN
    if state not in STATES:
        state = "idle"
    path = os.path.join(HERE, "assets", skin_id, f"pet-{state}.svg")
    tried = set()
    while not os.path.exists(path) and state in FALLBACK and state not in tried:
        tried.add(state)                         # a state with no art yet: the contract's
        state = FALLBACK[state]                  # fallback, never an empty pet
        path = os.path.join(HERE, "assets", skin_id, f"pet-{state}.svg")
    return path


def label_for(skin_id):
    for s in SKINS:
        if s["id"] == skin_id:
            return s["label"]
    return skin_id
