import copy
import json
import math
import threading
import time

import pytest

import space_awareness as sa


def test_intrusion_counts_covering_a_small_text_line_as_full_occupancy():
    pet = (100, 100, 96, 96)
    one_line = (104, 140, 80, 18)
    assert sa.intrusion(pet, one_line) == pytest.approx(1.0)
    assert sa.intrusion(pet, (500, 500, 20, 20)) == 0.0
    assert sa.intrusion(pet, (100, 100, 0, 20)) == 0.0


def test_ax_tree_reads_geometry_and_roles_but_never_text_values():
    tree = {
        "role": "AXWindow", "rect": (100, 100, 800, 600), "children": [
            {"role": "AXStaticText", "rect": (140, 160, 300, 18),
             "value": "never send this readable text"},
            {"role": "AXTextField", "rect": (140, 200, 300, 28), "focused": True},
            {"role": "AXButton", "rect": (460, 200, 90, 28)},
            {"role": "AXGroup", "rect": (0, 0, 800, 600), "children": [
                {"role": "AXStaticText", "rect": (140, 950, 300, 18)},
            ]},
        ]
    }
    regions = sa.regions_from_tree(tree, screen_h=1000)
    assert [(r.kind, r.rect) for r in regions] == [
        ("text", (140, 822, 300, 18)),
        ("focused", (140, 772, 300, 28)),
        ("control", (460, 772, 90, 28)),
    ]
    assert all(r.source == "accessibility" for r in regions)
    payload = sa.ai_payload(sa.Layout(window=(100, 300, 800, 600), regions=regions))
    encoded = json.dumps(payload)
    assert "never send" not in encoded
    assert "value" not in encoded
    assert payload["regions"][0]["role"] == "AXStaticText"


def test_reading_containers_and_media_are_occupied_even_without_text_values():
    tree = {"role": "AXWindow", "rect": (0, 0, 800, 600), "children": [
        {"role": "AXWebArea", "rect": (20, 20, 500, 400)},
        {"role": "AXImage", "rect": (550, 20, 200, 150)},
    ]}
    regions = sa.regions_from_tree(tree, screen_h=800)
    assert [r.kind for r in regions] == ["text", "occupied"]
    assert regions[1].rect == (550, 630, 200, 150)


def test_coordinate_conversion_clips_regions_to_the_active_window():
    tree = {"role": "AXStaticText", "rect": (80, 90, 300, 40)}
    regions = sa.regions_from_tree(tree, screen_h=1000,
                                   window=(100, 100, 200, 200))
    assert regions[0].rect == (100, 870, 200, 30)


def test_ai_parser_accepts_only_bounded_strict_normalized_json():
    window = (100, 300, 1000, 500)
    regions = sa.parse_ai_regions(json.dumps({"regions": [{
        "x": 0.1, "y": 0.2, "width": 0.4, "height": 0.1,
        "kind": "text", "strength": 0.8,
    }]}), window)
    assert regions == (sa.Region((200, 650, 400, 50), "text", 0.8, "ai"),)

    bad = [
        "```json\n{\"regions\": []}\n```",
        '{"regions": [{"x": -0.1, "y": 0, "width": 0.4, "height": 0.1}]}',
        '{"regions": [{"x": 0.8, "y": 0, "width": 0.4, "height": 0.1}]}',
        '{"regions": [{"x": NaN, "y": 0, "width": 0.4, "height": 0.1}]}',
        '{"regions": [{"x": 0, "y": 0, "width": 0, "height": 0.1}]}',
        '{"regions": [{"x": 0, "y": 0, "width": 1, "height": 1, "kind": "unknown"}]}',
    ]
    for raw in bad:
        with pytest.raises(sa.LayoutError):
            sa.parse_ai_regions(raw, window)


class FakeConfig:
    def __init__(self):
        self.data = {
            "space_awareness": {"enabled": True, "ai_enabled": True,
                                "scan_interval_s": 1, "ai_interval_s": 30},
            "model": {"provider": "deepseek", "model_name": "deepseek-flash",
                      "system_prompt": "private persona", "max_tokens": 9999},
        }

    def get(self, *path, default=None):
        node = self.data
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node


class FakeScanner:
    def __init__(self):
        self.calls = 0
        self.scanned = threading.Event()

    def scan(self, screen_h):
        self.calls += 1
        self.scanned.set()
        return sa.Scan(window=(0, 0, 1000, 800), tree={
            "role": "AXStaticText", "rect": (100, 100, 300, 20),
            "value": "local-only private text",
        })


def wait_for(event):
    assert event.wait(2), "background awareness task did not finish"


def wait_until(predicate):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("background awareness state did not arrive")


def test_service_keeps_local_fallback_when_ai_fails_and_backs_off():
    cfg = FakeConfig()
    scanner = FakeScanner()
    calls = []
    answered = threading.Event()

    def fail(provider, model_cfg, key, messages, timeout):
        calls.append((provider, model_cfg, messages, timeout))
        answered.set()
        raise RuntimeError("offline")

    clock = [100.0]
    service = sa.SpaceAwareness(cfg, scanner=scanner, sender=fail,
                                clock=lambda: clock[0])
    try:
        service.tick(1000)
        wait_for(scanner.scanned)
        wait_until(lambda: len(service.regions) == 1)
        assert len(service.regions) == 1
        service.tick(1000)                 # scan result schedules the AI pass
        wait_for(answered)
        assert len(service.regions) == 1  # local geometry survives the failure
        assert calls[0][0] == "deepseek"
        assert calls[0][1]["model_name"] == "deepseek-flash"
        assert calls[0][1]["max_tokens"] <= 1400
        assert calls[0][1]["system_prompt"] != "private persona"
        assert "local-only private text" not in json.dumps(calls[0][2])
        for now in (101, 110, 120):
            clock[0] = now
            service.tick(1000, force=True)
        assert len(calls) == 1
    finally:
        service.close()


def test_service_allows_one_ai_call_and_uses_current_model_settings():
    cfg = FakeConfig()
    scanner = FakeScanner()
    release = threading.Event()
    started = threading.Event()
    calls = []

    def send(provider, model_cfg, key, messages, timeout):
        calls.append(copy.deepcopy(model_cfg))
        started.set()
        release.wait(2)
        return '{"regions": []}'

    service = sa.SpaceAwareness(cfg, scanner=scanner, sender=send)
    try:
        service.tick(1000)
        wait_for(scanner.scanned)
        wait_until(lambda: len(service.regions) == 1)
        service.tick(1000)
        wait_for(started)
        service.tick(1000, force=True)
        assert len(calls) == 1
        cfg.data["model"]["model_name"] = "another-model"
        release.set()
        deadline = time.monotonic() + 2
        while service._ai_inflight and time.monotonic() < deadline:
            time.sleep(0.01)
        started.clear()
        service.tick(1000, force=True)
        wait_for(started)
        assert calls[-1]["model_name"] == "another-model"
    finally:
        release.set()
        service.close()
