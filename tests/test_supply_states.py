"""供水状态与分支选择的反例均来自视觉条件，不依据文件名或样本编号。"""
import json
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from backend.modules.inspection.image_evidence import conflicting_facility_evidence
from backend.modules.inspection.panel_lamps import lamp_strip
from backend.modules.inspection.supply_states import (
    valve_reading, mode_reading, reconcile, selector_crops, review_states, record_state_readings,
)
from backend.modules.inspection.evidence_summary import render_evidence
from backend.modules.inspection.water_supply import VALVE, MODE, DAMAGE, RUST, matches_supply


def test_pipe_and_valve_challenge_connector_only_at_same_location():
    def box(name, conf=.9, loc=(.15, .2, .35, .4)):
        return dict(className=name, confidence=conf, bboxNorm=loc)

    def rival(*rows):
        return conflicting_facility_evidence("water_pump_connector", [.1, .1, .7, .8], {"detections": rows})
    valve = box("消防供水设施/管网蝶阀")
    pipe = box("消防供水设施/消防给水管道")
    assert rival(valve, pipe) == "water_supply"
    assert not rival(valve, valve)
    assert not rival(valve, box(pipe["className"], .31))
    assert not rival(valve, box(pipe["className"], loc=(.81, .4, .87, .9)))
    assert not rival(valve, pipe, box("消防水泵接合器/本体"), box("消防水泵接合器/消防接口"))


def lever(**fields):
    return dict({"device":"lever_butterfly","role":"network","axis":"vertical","lever":"horizontal",
                 "relation":"perpendicular","clear":True,"plate":"unknown","indicator":"unknown"}, **fields)


@pytest.mark.parametrize("why", [
    {"device":"wheel"}, {"device":"gear"}, {"axis":"unknown"}, {"clear":False},
    {"relation":"parallel"}, {"relation":"oblique"}, {"role":"drain"}, {"clear":"true"},
    {"indicator":"open"}, {"device":"unknown","plate":"normally_open"},
])
def test_cannot_infer_valve_from_unreliable_cues(why):
    assert valve_reading(lever(**why)) is None


def test_open_vs_closed_and_design_override():
    assert valve_reading(lever()).state == "supported"
    assert valve_reading(lever(axis="horizontal", relation="parallel")).state == "refuted"
    assert valve_reading(lever(plate="normally_closed")).state == "refuted"
    assert valve_reading(lever(plate=" 常闭 ")) == valve_reading(lever(plate="normally_closed"))
    assert valve_reading(lever(plate="常开")).state == "supported"
    assert valve_reading(lever(plate="常开或常闭")) is None
    assert valve_reading(lever(plate="normally_closed",lever="vertical",relation="parallel")).state == "supported"
    assert valve_reading(dict(device="wheel", clear=True,role="network",indicator="closed",
                              indicator_source="window")).state == "supported"


def panel(**fields):
    return dict({"device":"pump_panel","clear":True,"service":"normal","manual_light":"off",
                 "auto_light":"on","auto_text":"自动指示","manual_text":"手动指示"}, **fields)


def test_panel_requires_unambiguous_mode():
    assert mode_reading(panel()).state == "refuted"
    assert mode_reading(panel(auto_light="off",manual_light="on")).state == "supported"
    for bad in [{"auto_text":"电源指示"}, {"manual_light":"on"}, {"manual_light":"unknown"},
                {"device":"alarm"}, {"service":"maintenance"}, {"clear":False},
                {"pointer":"manual","pointer_text":"手动"}]:
        assert mode_reading(panel(**bad)) is None
    selector = dict(device="pump_panel",clear=True,service="normal",pointer="manual",pointer_text="手动")
    assert mode_reading(selector).state=="supported"
    assert mode_reading({**selector,"pointer_text":"手动自动"}) is None


def test_switch_detail_is_local_to_one_cabinet():
    panel = dict(part="控制柜", bbox=[.2,.1,.8,.85])
    switch = dict(className="消防供水设施/水泵控制柜/手动自动状态转换开关",
                  confidence=.9, bboxNorm=[.35,.3,.45,.5])
    regions = selector_crops({"T1":panel}, {"detections":[switch]})
    assert len(regions) == 1 and regions[0]["bbox"][1] == .1
    assert not selector_crops({"T1":panel, "T2":panel}, {"detections":[switch]})
    assert not selector_crops({"T1":panel}, {"detections":[switch,switch]})


def test_one_open_valve_does_not_clear_other_valves():
    open_valve=valve_reading(lever(lever="vertical",relation="parallel"))
    shut=valve_reading(lever())
    assert reconcile([open_valve,None]) == "uncertain"
    assert reconcile([open_valve,shut]) == "supported"
    assert reconcile([open_valve,open_valve]) == "refuted"
    assert reconcile([]) == "uncertain"


def test_caption_and_lamp_center_must_correspond():
    strip = {"centers": ["on", "off", "on"]}
    labels = ["电源指示", "手动指示", "自动指示"]
    assert mode_reading(panel(lamp_labels=labels), strip).state == "refuted"
    for names in (labels[:2], [labels[0], labels[2], labels[1]], [labels[1], *labels[1:]], [], None):
        assert mode_reading(panel(lamp_labels=names), strip) is None
    assert mode_reading(panel(lamp_labels=labels), {"centers": ["off","on","off"]}) is None


def test_same_green_rim_is_not_the_light_reading(monkeypatch):
    picture = Image.new("RGB", (280, 100), "black")
    draw = ImageDraw.Draw(picture)
    for x, center in [(60, "black"), (100, "white"), (140, "gray"), (180, "black")]:
        draw.ellipse((x-10,40,x+10,60), fill="lime")
        draw.ellipse((x-5,45,x+5,55), fill=center)
    monkeypatch.setattr("backend.modules.inspection.panel_lamps._open_image", lambda _: picture)
    strip = lamp_strip("image", [0,0,1,1])
    assert strip["centers"] == ["off", "on", "unknown", "off"]
    assert lamp_strip("image", [.75,0,1,1]) is None


def test_real_knob_position_beats_unrelated_button_captions():
    switch = dict(device="pump_panel", clear=True, service="normal",
                  pointer="auto", pointer_text="自动挡", manual_text="手动启动按钮")
    assert mode_reading(switch).state == "refuted"
    assert mode_reading({**switch, "service":"maintenance"}) is None
    assert mode_reading({**switch, "manual_light":"on"}) is None
    assert mode_reading({**switch, "pointer_text":"手动"}) is None
    assert mode_reading({**switch, "pointer_text":"unknown"}) is None


def test_two_valves_with_one_unresolved_and_duplicate_model_ids():
    areas = [dict(part="控制阀", bbox=b) for b in [[.1,.1,.3,.4], [.7,.2,.9,.4]]]
    review = dict(supplyRegions=areas, captureContext="onsite", observations=[], checks=[],
                  uncertain=[VALVE], labels=[], verdict="无法判断")
    rows = [lever(id="T1", axis="horizontal", relation="parallel"), lever(id="T2"),
            lever(id="T2"), lever(id="T99")]
    model = Mock()
    model.invoke.return_value = SimpleNamespace(content=json.dumps({"items":rows}), usage={})
    review_states(model, "image", review, {}, {})
    assert review["checks"] == [dict(label=VALVE, state="uncertain", evidence_ids=[])]
    _, body = render_evidence(review, "消防供水设施")
    assert "左侧" in body and "开启" in body and "其余控制阀" in body
    assert "疑似关闭" not in body


def test_closed_valve_without_plate_does_not_invent_conflict():
    review = dict(observations=[dict(id="v", text="蝶阀手柄与管道垂直，外观呈关闭")],
                  checks=[dict(label=VALVE, state="supported", evidence_ids=["v"])],
                  uncertain=[], labels=[VALVE], verdict="不合规")
    _, report = render_evidence(review, "消防供水设施")
    assert "疑似关闭" in report and "挂牌不符" not in report


@pytest.mark.parametrize("position,expected", [
    ([.12, .12, .18, .17], "supported"),
    ([.1, .1, .2, .2], "uncertain"),
    ([.7, .7, .8, .75], "uncertain"),
    (None, "uncertain"),
])
def test_distant_plate_must_belong_to_valve(position, expected):
    observations = [] if not position else [
        dict(id="plate", text="阀门挂牌为常闭", kind="reading", readable=True, bbox=position)]
    review = dict(captureContext="onsite", observations=observations, checks=[], suggestions=[])
    targets = {"T1": dict(part="控制阀", bbox=[.1, .1, .2, .2])}
    row = lever(id="T1", axis="horizontal", tip="right", relation="parallel", plate="常闭")
    record_state_readings(review, targets, [row], {})
    assert review["checks"][0]["state"] == expected
    assert "开启" in review["stateReadings"][0]["result"]
    if expected == "uncertain":
        assert review["unverifiedPlates"] == ["T1"]
        assert not review["checks"][0]["evidence_ids"]


def test_state_read_and_appearance_overlap_without_double_count(monkeypatch):
    from backend.modules.inspection import evidence_gate as gate

    # 用屏障确认两个读图任务实际重叠，不依赖机器快慢或睡眠时长。
    started = Barrier(2, timeout=5)
    model = Mock()

    def answer(data, tokens):
        return SimpleNamespace(content=json.dumps(data), usage={"total_tokens": tokens})

    def read_states(*args):
        started.wait()
        targets = {"T1": dict(part="控制阀", bbox=[.1, .1, .5, .6])}
        return targets, {}, {}, answer({"items": [lever(id="T1")]}, 5)

    def invoke(*args):
        if model.invoke.call_count == 1:
            return answer({"parts": [{"part": "控制阀", "bbox": [.1, .1, .5, .6]}]}, 2)
        started.wait()
        return answer({"capture_context": "onsite"}, 3)

    monkeypatch.setattr(gate, "read_states", read_states)
    monkeypatch.setattr(gate, "review_gaps", lambda *args: ({"checks": []}, {"total_tokens": 7}))
    model.invoke.side_effect = invoke
    _, _, audit, usage = gate.review_image_evidence(
        model, "image", "water_supply", "消防供水设施", "", {}, parallel_states=True)
    assert audit["parallelStates"] and VALVE in audit["labels"]
    assert usage == {"total_tokens": 17} and model.invoke.call_count == 2
    assert {"appearance", "inventory", "followUp", "stateJoin", "total"} <= audit["timingMs"].keys()


def test_prefetch_is_bounded_and_releases_slot_on_failure(monkeypatch):
    from backend.modules.inspection import evidence_gate as gate
    from backend.modules.inspection.availability import ComponentUnavailable

    reader = Mock(side_effect=[ComponentUnavailable("模型 3"), "next"])
    monkeypatch.setattr(gate, "read_states", reader)
    with pytest.raises(ComponentUnavailable):
        with gate._prefetch_states(True, None, "", {}) as pending:
            with gate._prefetch_states(True, None, "", {}) as busy:
                assert busy is None
            pending.result()
    with gate._prefetch_states(True, None, "", {}) as fresh:
        assert fresh.result() == "next"
    assert reader.call_count == 2


@pytest.mark.parametrize("fields,expected", [
    (dict(tip="right"), "supported"),
    (dict(tip="up"), "uncertain"),
    (dict(tip="unknown"), "uncertain"),
    (dict(tip="left", relation="parallel"), "uncertain"),
    (dict(tip="right", plate="常闭"), "refuted"),
    (dict(tip="left", role="drain"), "uncertain"),
])
def test_distant_tip_and_valve_role(fields, expected):
    review = dict(captureContext="onsite", observations=[], checks=[], suggestions=[])
    targets = {"T1": dict(part="控制阀", bbox=[.1,.1,.2,.2])}
    record_state_readings(review, targets, [lever(id="T1", **fields)], {})
    assert review["checks"][0]["state"] == expected
    if fields.get("role") == "drain":
        assert "小阀" in review["suggestions"][0] and not review["checks"][0]["evidence_ids"]


@pytest.mark.parametrize("label,text", [
    (RUST,"管道表面部分区域可见锈斑"),
    (DAMAGE,"水泵漆皮剥落，属破损"), (RUST,"管道支吊架表面有锈迹"), (RUST,"泵体仅有轻微锈斑"),
])
def test_surface_cues_are_not_structural_damage(label, text):
    assert not matches_supply(label, True, dict(text=text,kind="visual"))
