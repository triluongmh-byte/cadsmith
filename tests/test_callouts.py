"""Part labels: LABELS in model.py names what each part is, and the viewer points an arrow at it."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from cadsmith.loader import ModelError, load_model
from cadsmith.web.agent import system_prompt
from cadsmith.web.pipeline import build_version
from cadsmith.web.server import review_prompt

PAGE = Path(__file__).resolve().parents[1] / "src" / "cadsmith" / "web" / "static" / "index.html"
MODEL = """import cadquery as cq
BOUGHT = {"mcu"}
LABELS = {"mcu": "ESP32-C3 SuperMini", "shell": "  "}
def parts():
    return {"shell": cq.Workplane("XY").box(40, 40, 4), "mcu": cq.Workplane("XY").workplane(offset=10).box(18, 22, 3),
            "lid": cq.Workplane("XY").workplane(offset=30).box(40, 40, 2)}
"""


def test_labels_reach_the_parts_and_the_report(tmp_path):
    (tmp_path / "model.py").write_text(MODEL)
    labels = {part.name: part.label for part in load_model(tmp_path / "model.py").parts}
    assert labels == {"shell": None, "mcu": "ESP32-C3 SuperMini", "lid": None}  # a blank label is no label
    report = build_version(tmp_path, 1, "x1c")
    assert {p["name"]: p["label"] for p in report["parts"]}["mcu"] == "ESP32-C3 SuperMini"


@pytest.mark.parametrize("setting, error", [('LABELS = {"wheel": "Wheel"}', "LABELS names unknown parts ['wheel']"),
                                            ('LABELS = ["mcu"]', "LABELS must be a dict")])
def test_labels_must_name_real_parts(tmp_path, setting, error):
    (tmp_path / "model.py").write_text(MODEL.replace('LABELS = {"mcu": "ESP32-C3 SuperMini", "shell": "  "}', setting))
    with pytest.raises(ModelError, match=re.escape(error)):
        load_model(tmp_path / "model.py")


def test_the_agent_is_told_to_label_the_parts():
    assert 'LABELS = {"name": "ESP32-C3 SuperMini"}' in system_prompt()


def _function(name: str) -> str:
    script = PAGE.read_text(encoding="utf-8")
    start = script.index(f"function {name}(")
    depth = 0
    for index in range(script.index("{", start), len(script)):
        depth += {"{": 1, "}": -1}.get(script[index], 0)
        if depth == 0:
            return script[start:index + 1]
    raise AssertionError(f"{name} has no end")


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page script")
def test_labels_sit_beside_the_model_in_order_without_overlapping():
    # Eight parts crowded on the left of a model spanning x 300..700 in an 1000 x 400 view, two on the right.
    tips = [(320 + i, 150 + i * 3) for i in range(8)] + [(690, 60), (650, 390)]
    script = _function("layoutCallouts") + f"""
const shown = {json.dumps([{"tip": {"x": x, "y": y}, "w": 120, "name": i} for i, (x, y) in enumerate(tips)])};
layoutCallouts(shown, 300, 700, 1000, 400);
console.log(JSON.stringify(shown));"""
    placed = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    left = sorted((c for c in placed if c["tip"]["x"] < 500), key=lambda c: c["y"])
    right = [c for c in placed if c["tip"]["x"] >= 500]
    assert [c["name"] for c in left] == list(range(8))  # same order as the parts, top to bottom
    assert all(b["y"] - a["y"] >= 26 for a, b in zip(left, left[1:]))
    assert all(14 <= c["y"] <= 386 for c in placed)
    assert all(c["x"] + c["w"] <= 300 - 40 and c["knee"] > c["end"] for c in left)  # clear of the model, arrow inward
    assert all(c["x"] >= 700 and c["x"] + c["w"] <= 990 and c["knee"] < c["end"] for c in right)


def _report(*parts):
    return {"version": 3, "size": [40, 40, 30], "preview": "preview.png",
            "parts": [{"name": name, "bought": bought, "label": label, "check": {"warnings": []}}
                      for name, bought, label in parts]}


def test_the_review_asks_for_labels_until_the_model_has_some():
    unlabelled = _report(("shell", False, None), ("esp32", True, None), ("servo_left", True, None),
                         ("screw_1", True, None), ("nut_1", True, None), ("horn_left", True, None))
    prompt = review_prompt(unlabelled, "a pet robot")
    assert "Add LABELS to model.py" in prompt and "esp32, servo_left\n" in prompt  # no screws, nuts or horns
    labelled = _report(("shell", False, None), ("esp32", True, "ESP32 DevKit"), ("servo_left", True, None))
    assert "LABELS" not in review_prompt(labelled, "a pet robot")
    assert "LABELS" not in review_prompt(_report(("shell", False, None), ("screw_1", True, None)), "a box")
