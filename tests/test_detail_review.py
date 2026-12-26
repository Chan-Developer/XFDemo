"""定位只决定看哪里，不能替代读数。"""
import base64
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from backend.modules.inspection.check_plan import build_check_plan
from backend.modules.inspection.detail_reads import ALARM, PIPE, alarm_pose, probe_alarm, probe_pressure
from backend.modules.inspection.image_evidence import inspection_focus, image_review_content
from backend.modules.inspection.supply_states import selector_crops, mode_reading, _retry_selector
from backend.modules.inspection.visual_claims import PRESSURE

GROUP = "湿式自动喷水灭火系统/湿式报警阀组"


def region(name, box, confidence=.92):
    return {"className":name, "confidence":confidence, "bboxNorm":box}


def test_use_unique_station_for_zoom_only():
    anchor = [.4,.5,.52,.7]
    group = [.33,.2,.67,.78]
    inlet = region(GROUP+"/进水口控制阀",[.42,.68,.51,.81])
    source = {"subjectBox":anchor,"detections":[inlet,region(GROUP,group)]}
    focused = inspection_focus(source, "wet_alarm_valve")
    assert source["subjectBox"] == focused["subjectBox"] == anchor
    items = build_check_plan("wet_alarm_valve", "", focused)
    assert inlet["className"] in next(i for i in items if i["label"]=="进出口控制阀关闭")["components"]
    assert inlet["className"] in image_review_content("", "", focused, checks=items)[1]["text"]
    source["detections"].append(region(GROUP,[.32,.3,.55,.8]))
    assert inspection_focus(source, "wet_alarm_valve").get("focusBox") is None
    assert inspection_focus(source, "fire_extinguisher").get("focusBox") is None


def test_panel_switch_only_belongs_to_one_cabinet():
    targets = {"T1":{"part":"控制柜","bbox":[.1,.1,.5,.9]}}
    switch = region("消防供水设施/水泵控制柜/手动自动状态转换开关",[.4,.4,.58,.6])
    assert not selector_crops(targets, {"detections":[switch]})


def test_unrelated_light_row_must_not_suppress_a_clear_selector():
    row = dict(device="pump_panel",clear=True,service="normal",pointer="auto",pointer_text="自动",
               manual_light="unknown",auto_light="unknown",lamp_labels=["主泵","电源","备用"])
    assert mode_reading(row, {"centers":["on","off","off"]}).state=="refuted"
    assert mode_reading(dict(row, manual_light="on")) is None


def test_alarm_lever_requires_same_branch_and_consistent_geometry():
    row = dict(clear=True, role="alarm", device="quarter_turn", connected=True,
               axis="horizontal", tip="down", relation="perpendicular", isolated=True)
    assert alarm_pose(row) == "closed"
    for field, value in (("tip","left"),("role","drain"),("role","main"),("device","wheel"),
                         ("isolated",False),("connected",False),("clear","true"),("axis","unknown")):
        assert alarm_pose({**row,field:value}) is None


def image(green=True):
    out = io.BytesIO()
    picture=Image.new("RGB",(480,480),"red")
    if green:
        ImageDraw.Draw(picture).pieslice([100,100,380,380],120,165,fill="green")
    picture.save(out,"PNG")
    return "data:image/png;base64,"+base64.b64encode(out.getvalue()).decode()


@pytest.mark.parametrize("second,ok",[(9,True),(6,False),(3,False),("9",False)])
def test_unresolved_pressure_requires_rotated_confirmation(second,ok):
    model=Mock()
    model.invoke.side_effect=[SimpleNamespace(content=json.dumps({"clock":clock,"zone":"red","clear":True,
        "fact":"长指针指向红色区域","identity":"extinguisher_dial"}),usage={"calls":1}) for clock in (6,second)]
    review = dict(checks=[dict(label=PRESSURE,state="uncertain",evidence_ids=[])],
                  observations=[],captureContext="unknown",conflicts=[])
    box=[.2,.2,.8,.8]
    detections={"subjectBox":[0,0,1,1],"detections":[region("灭火器/压力指示器",box)]}
    usage={}
    probe_pressure(model,image(),review,detections,usage)
    assert (review["checks"][0]["state"]=="supported")==ok
    assert bool(review["checks"][0]["evidence_ids"])==ok
    assert usage["calls"]==2


def test_dial_conflict_cannot_be_overruled_by_rotation():
    model = Mock()
    gauge = region("灭火器/压力指示器", [.2, .2, .8, .8])
    review = dict(checks=[dict(label=PRESSURE, state="uncertain")], captureContext="onsite",
                  observations=[dict(text="压力表指针指向绿色区域", kind="reading", readable=True)])
    probe_pressure(model, image(), review, {"subjectBox": [0, 0, 1, 1], "detections": [gauge]}, {})
    assert review["checks"][0]["state"] == "uncertain" and review["dialSkipped"] == "contrary_reading"
    model.invoke.assert_not_called()


def test_no_blind_promotion_on_untrusted_inputs():
    model=Mock()
    gauge=region("灭火器/压力指示器",[.2,.2,.8,.8])
    review=dict(checks=[dict(label=PRESSURE,state="uncertain")],observations=[],captureContext="unknown")
    for variants, boxes in [({"captureContext":"product"},[gauge]),({"conflicts":[PRESSURE]},[gauge]),
                            ({},[gauge,gauge]),({},[dict(gauge,confidence=.15)]),
                            ({},[dict(gauge,bboxNorm=[.4,.4,.42,.42])])]:
        probe_pressure(model,image(),{**review,**variants},{"subjectBox":[0,0,1,1],"detections":boxes},{})
    model.invoke.assert_not_called()


def response(row):
    return SimpleNamespace(content=json.dumps(row),usage={"calls":1})


@pytest.mark.parametrize("variant,ok",[
    ({},True), ({"position":"center"},False), ({"marks":["自动","停","手动"]},False),
    ({"marker":"unknown"},False), ({"clear":False},False), ({"pointer_text":"自动"},False)
])
def test_selector_needs_corresponding_mark(variant,ok):
    model=Mock()
    model.invoke.return_value=response(dict({"position":"left","marks":["手动","停","自动"],
                           "pointer_text":"手动","marker":"triangle","clear":True},**variant))
    items=[dict(id="T1",device="pump_panel",pointer="unknown",clear=False,service="normal")]
    extra=[dict(part="T1 转换开关细节",bbox=[.2,.3,.7,.9])]
    review={"captureContext":"onsite"}
    _retry_selector(model,image(),review,items,{},extra,{})
    assert review["selectorRead"]["initial"]["pointer"]=="unknown"
    assert bool(mode_reading(items[0]))==ok


@pytest.mark.parametrize("role,expected",[("alarm","supported"),("main","uncertain"),("drain","uncertain")])
def test_alarm_requires_both_views(role,expected):
    row=dict(clear=True,role="alarm",device="quarter_turn",connected=True,isolated=True,
             axis="horizontal",tip="down",relation="perpendicular")
    model=Mock()
    model.invoke.side_effect=[response(row),response(dict(row,role=role))]
    review={"captureContext":"onsite","observations":[],"checks":[{"label":ALARM,"state":"uncertain"}]}
    detections=dict(imageWidth=480,imageHeight=480,subjectBox=[0,0,1,1],
                    detections=[region(PIPE,[.15,.25,.7,.55]),region(PIPE+"控制阀",[.2,.3,.4,.5])])
    probe_alarm(model,image(),review,detections,{})
    assert review["checks"][0]["state"]==expected


def test_red_background_cannot_prove_dial():
    from backend.modules.inspection.detail_reads import band_matches
    assert not band_matches(image(False),[.2,.2,.8,.8],6,"red")
    assert not band_matches(image(True),[.2,.2,.8,.8],8,"red")
