import json
import math
import pytest
from ayra_pet_mac import Roamer, Config, WindowSampler


class FakeConfig:
    def __init__(self, data=None):
        self.data = data or {}

    def get(self, *path, default=None):
        node = self.data
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    def pct(self, name):
        val = self.get("avoid", name, default=0)
        return max(0.0, float(val or 0)) / 100.0


SCREEN = (0.0, 0.0, 1512.0, 982.0)
VISIBLE = (0.0, 30.0, 1512.0, 952.0)


def test_existing_config_gets_new_avoidance_defaults_but_explicit_zero_wins(tmp_path):
    path = tmp_path / "old-config.json"
    path.write_text(json.dumps({"avoid": {"visible_text": 0}}))
    cfg = Config(str(path))
    assert cfg.pct("visible_text") == 0.0
    assert cfg.pct("focused_control") == 1.0
    assert cfg.pct("ai_regions") == 0.75


def test_roamer_disabled_holds_position():
    cfg = FakeConfig({
        "motion": {"roam_enabled": False, "speed_pt_s": 25, "pause_min_s": 0.0, "pause_max_s": 0.0},
        "pet": {"size_pt": 96},
    })
    sampler = WindowSampler()
    roamer = Roamer(cfg, sampler)
    roamer.x, roamer.y = 500.0, 500.0
    roamer.target = (600.0, 600.0)
    roamer.pause = 0.0

    roamer.step(0.1, "idle", SCREEN, VISIBLE)
    assert roamer.x == 500.0
    assert roamer.y == 500.0


def test_roamer_slow_speed_step():
    cfg = FakeConfig({
        "motion": {"roam_enabled": True, "speed_pt_s": 25, "pause_min_s": 0.0, "pause_max_s": 0.0},
        "pet": {"size_pt": 96},
    })
    sampler = WindowSampler()
    roamer = Roamer(cfg, sampler)
    roamer.x, roamer.y = 500.0, 500.0
    roamer.target = (600.0, 500.0)
    roamer.pause = 0.0

    roamer.step(0.1, "idle", SCREEN, VISIBLE)
    # At 25 pt/s, dt=0.1 advances exactly 2.5 pt
    assert math.isclose(roamer.x, 502.5, abs_tol=1e-3)
    assert roamer.y == 500.0


def test_front_window_and_reading_area_cost():
    cfg = FakeConfig({
        "avoid": {"front_window": 80, "reading_area": 60},
        "pet": {"size_pt": 96},
    })
    sampler = WindowSampler()
    # Front window covers (100, 100, 600, 500)
    sampler.front = (100.0, 100.0, 600.0, 500.0)
    roamer = Roamer(cfg, sampler)

    # 1. Point completely outside front window
    cost_outside = roamer.cost(800.0, 800.0, SCREEN, VISIBLE)

    # 2. Point on the outer margin of front window (e.g. far left edge, outside central 70%)
    # Reading area width: 600 * 0.7 = 420. Left margin: 100 to 190.
    # At x=105, y=200: inside front window, but mostly outside reading area (starts at 190)
    cost_margin = roamer.cost(105.0, 200.0, SCREEN, VISIBLE)

    # 3. Point directly in the center reading area (x=300, y=300)
    cost_reading = roamer.cost(300.0, 300.0, SCREEN, VISIBLE)

    assert cost_outside == 0.0
    assert cost_margin > 0.0
    # Reading area adds significant cost on top of front_window
    assert cost_reading > cost_margin


def test_cursor_avoidance(monkeypatch):
    cfg = FakeConfig({
        "avoid": {"cursor": 90},
        "pet": {"size_pt": 96},
    })
    sampler = WindowSampler()
    roamer = Roamer(cfg, sampler)

    # Mouse pointer at (500, 500)
    monkeypatch.setattr(roamer, "mouse_location", lambda: (500.0, 500.0))

    # Point right under the cursor
    cost_near = roamer.cost(452.0, 452.0, SCREEN, VISIBLE)  # center is at (500, 500)

    # Point 400pt away (beyond radius 240)
    cost_far = roamer.cost(100.0, 100.0, SCREEN, VISIBLE)

    assert cost_near > 0.8
    assert cost_far == 0.0


def test_bubble_overlap_front_window():
    cfg = FakeConfig({
        "avoid": {"front_window": 80, "bubble_clipped": 0},
        "pet": {"size_pt": 96},
        "bubble": {"width_pt": 300, "max_height_pt": 130, "gap_pt": 10},
    })
    sampler = WindowSampler()
    # Front window is at (400, 500, 400, 400)
    sampler.front = (400.0, 500.0, 400.0, 400.0)
    roamer = Roamer(cfg, sampler)

    # Pet is placed below the front window at y=360.
    # Pet itself (y=360, size=96 -> top=456) is OUTSIDE the window (y >= 500).
    # But its bubble (y=456+10=466 to 596) extends into the window (y >= 500)!
    cost_with_bubble_overlap = roamer.cost(450.0, 380.0, SCREEN, VISIBLE)

    # Pet placed far away (y=100) where neither pet nor bubble touches the window
    cost_far = roamer.cost(450.0, 100.0, SCREEN, VISIBLE)

    assert cost_with_bubble_overlap > cost_far


def test_proactive_avoidance_wakes_pet_when_occupied():
    cfg = FakeConfig({
        "avoid": {"front_window": 90},
        "motion": {"roam_enabled": True, "speed_pt_s": 25, "pause_min_s": 2.0, "pause_max_s": 5.0},
        "pet": {"size_pt": 96},
    })
    sampler = WindowSampler()
    roamer = Roamer(cfg, sampler)
    # Pet is currently resting at (300, 300) with a pause
    roamer.x, roamer.y = 300.0, 300.0
    roamer.target = (300.0, 300.0)
    roamer.pause = 4.0

    # User opens front window covering (250, 250, 500, 500)
    sampler.front = (250.0, 250.0, 500.0, 500.0)

    # Calling step() notices current spot has high cost (front window overlap)
    roamer.step(0.04, "idle", SCREEN, VISIBLE)

    # Pause should have been cleared immediately to vacate the occupied space
    assert roamer.pause == 0.0 or roamer.target != (300.0, 300.0)


def _occupied_roamer(avoid=None):
    from space_awareness import Region
    cfg = FakeConfig({
        "avoid": avoid or {"visible_text": 100, "focused_control": 100},
        "pet": {"size_pt": 96},
        "bubble": {"width_pt": 300, "max_height_pt": 130, "gap_pt": 10},
        "motion": {"roam_enabled": True, "speed_pt_s": 100,
                   "pause_min_s": 2, "pause_max_s": 5},
    })
    sampler = WindowSampler()
    sampler.regions = [Region((300, 400, 180, 18), "text", 1.0, "accessibility")]
    return Roamer(cfg, sampler)


def test_covering_one_real_text_line_triggers_evacuation_even_in_a_large_window():
    roamer = _occupied_roamer()
    roamer.x, roamer.y = 320, 330
    roamer.target = (320, 330)
    roamer.pause = 4
    # The pet covers only a small fraction of a front window, but all of a line.
    roamer.sampler.front = (0, 30, 1512, 952)
    roamer.step(0.04, "idle", SCREEN, VISIBLE)
    assert roamer.pause == 0.0
    assert roamer.target != (320, 330)


def test_dynamic_regions_also_score_the_caption_bubble():
    roamer = _occupied_roamer()
    # Pet ends at y=370; its 130pt caption starts at y=380 and covers the line.
    over_text = roamer.cost(200, 244, SCREEN, VISIBLE)
    clear = roamer.cost(700, 100, SCREEN, VISIBLE)
    assert over_text > clear


def test_target_scoring_penalises_crossing_text_on_the_way():
    roamer = _occupied_roamer({"visible_text": 100, "path_crossing": 100})
    roamer.x, roamer.y = 200, 380
    crossing = roamer.path_cost(500, 380)
    around = roamer.path_cost(200, 700)
    assert crossing > around
    assert around == 0.0


def test_media_crossing_uses_the_occupied_space_weight():
    from space_awareness import Region
    roamer = _occupied_roamer({
        "occupied_space": 100, "controls": 0, "path_crossing": 100,
    })
    roamer.sampler.regions = [
        Region((300, 400, 180, 80), "occupied", 1.0, "accessibility"),
    ]
    roamer.x, roamer.y = 200, 380
    assert roamer.path_cost(500, 380) > 0.0


def test_clear_destination_outranks_lower_legacy_cost(monkeypatch):
    from space_awareness import Region
    roamer = _occupied_roamer({"visible_text": 100, "path_crossing": 100})
    roamer.sampler.regions = [
        Region((0, 30, 1390, 900), "text", 1.0, "accessibility"),
    ]
    roamer.x, roamer.y = 100, 400
    # Deliberately make every occupied spot cheaper in the legacy cost field.
    # The deterministic right-edge refuge must still win.
    monkeypatch.setattr(roamer, "cost", lambda x, y, screen, visible:
                        100.0 if x >= 1390 else 0.0)
    roamer.pick_target(SCREEN, VISIBLE)
    assert roamer.occupied_cost(*roamer.target) < 0.05
