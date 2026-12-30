import base64
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from backend.modules.history.report_revision import report_revision_state
from backend.modules.inspection import field_route as route, pin_review, router
from backend.modules.inspection.check_plan import build_check_plan
from backend.modules.inspection.compact_review import parse_appearance
from backend.modules.inspection.evidence_gate import validate_evidence
from backend.modules.inspection.evidence_summary import render_evidence
from backend.modules.inspection.labels import ALLOWED_LABELS, CABINET_LABELS
from backend.modules.inspection.visual_claims import ACCESS, SIGN, BLUR
from backend.modules.inspection.availability import ComponentError
from backend.modules.inspection.intent import resolve_intent
from backend.modules.inspection.pipeline import InspectionAgent
from backend.modules.inspection.supply_states import state_proposals
from backend.modules.inspection.valve_context import PREFIX


def sample():
    boxes = [("湿式报警阀", [.4,.4,.6,.7], .95), ("压力表", [.63,.15,.72,.25], .93),
             ("压力表", [.63,.4,.70,.49], .91), ("压力开关", [.2,.4,.3,.5], .86),
             ("延迟器", [.1,.1,.2,.28], .83), ("出水口控制阀", [.4,.1,.6,.3], .44)]
    return {"detections": [dict(className=PREFIX + name, bboxNorm=b, confidence=s) for name,b,s in boxes]}


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setenv("YOLO_MODE", "unified")
    monkeypatch.setenv("XF_V15_FIELD_ROUTE", "1")
    return SimpleNamespace(model="Qwen4-35B-A3B", settings=SimpleNamespace(local_review=True), invoke=Mock())


def reply(content):
    return SimpleNamespace(content=content, usage={"total_tokens": 9})


def uid(key):
    return next(ref for ref, value in route.TASKS.items() if value == key)


def test_uuid_selection_and_guard(model, monkeypatch):
    for task, branch in (("fire_extinguisher", "fire_extinguisher"), ("water_supply", "water_supply"),
                         ("hydrant_case", "indoor_hydrant"), ("unknown", "unknown")):
        model.invoke.return_value = reply(json.dumps({"task_id": uid(task)}))
        intent, meta = resolve_intent(model, "不使用固定的消火栓提示", "original", detections=sample())
        assert intent.inspection_type == branch and meta["taskId"] == uid(task)
        messages = model.invoke.call_args.args[0][0]["content"]
        assert messages[0]["image_url"]["url"] == "original" and "出水口控制阀" in messages[1]["text"]
        fmt = model.invoke.call_args.kwargs["response_format"]["json_schema"]["schema"]
        assert fmt["additionalProperties"] is False and fmt["required"] == ["task_id"]
        assert set(fmt["properties"]["task_id"]["enum"]) == set(route.TASKS)
    for bad in ("不符", '{"task_id":"invented"}', '{"task_id":"x","verdict":"合格"}'):
        model.invoke.return_value = reply(bad)
        with pytest.raises(ComponentError):
            resolve_intent(model, "", "original", detections=sample())
    monkeypatch.delenv("XF_V15_FIELD_ROUTE")
    assert not route.enabled(model)


CASE_BOX = [.6695, .1096, .8085, .4077]
SIGN_BOX = [751, 166, 796, 221]


def cabinet():
    return dict(enabled=True, imageWidth=4096, imageHeight=3072, detections=[
        dict(className="消防供水设施/管网蝶阀", bboxNorm=[.78, .03, .83, .12], confidence=.904),
        dict(className="室内消火栓/消火栓箱体", bboxNorm=CASE_BOX, confidence=.885),
        dict(className="室内消火栓/消火栓箱门", bboxNorm=[.725, .118, .806, .401], confidence=.607),
    ], reviewCandidates=[dict(className="室内消火栓/消火栓文字标志", confidence=.19, reviewOnly=True,
                              bboxNorm=[v/1000 for v in SIGN_BOX])])


def sign_rows():
    # 原始三个观察的语义与位置；额外检查项在下面单独构造，不冒充实测。
    return [["C1", "refuted", "reading", SIGN_BOX, "箱门贴有消火栓字样", True, False],
            ["C2", "refuted", "visual", SIGN_BOX, "标识清晰无模糊", True, False],
            ["C3", "refuted", "visual", [669, 110, 809, 408], "无物品遮挡箱体", True, False]]


def appearance(rows):
    return json.dumps(dict(bbox_format="norm1000", capture_context="onsite", scope_complete=True, items=rows))


def test_case_route_and_history(model, monkeypatch):
    monkeypatch.setenv("XF_Q4_COMPACT_REVIEW", "1")
    monkeypatch.setenv("XF_REVIEW_LANES", "2")
    data = cabinet()
    monkeypatch.setattr(router, "detect_required", Mock(return_value=data))
    plan = build_check_plan("indoor_hydrant", "箱体外观", data)
    assert [i["label"] for i in plan[:3]] == [SIGN, BLUR, ACCESS]
    assert [i["label"] for i in plan[3:6]] == CABINET_LABELS
    assert len(ALLOWED_LABELS) == len(set(ALLOWED_LABELS))
    rows = sign_rows() + [
        ["C4", "refuted", "visual", [670,110,808,408], "箱体侧壁可见", True, True],
        ["C5", "refuted", "visual", [670,110,808,408], "箱体未见锈迹", True, True],
        ["C6", "refuted", "visual", [725,118,806,401], "箱门在位", True, True],
        ["C7", "uncertain"]]
    def respond(messages, **options):
        prompt = next(p["text"] for p in messages[0]["content"] if p["type"] == "text")
        if "任务表" in prompt:
            return reply(json.dumps({"task_id": uid("hydrant_case")}))
        if "本次主体为箱体外观" in prompt:
            return reply(appearance(rows))
        if "pedestrian_door" in prompt:
            return reply('{"pedestrian_door":false}')
        assert "R2 室内消火栓/消火栓箱体" in prompt and "R3 室内消火栓/消火栓箱门" in prompt
        return reply('R2=[true,true,"intact",[670,110,808,408],"箱壁无破裂"]\n'
                     'R3=[true,true,"unknown",[725,118,806,401],"箱门左缘翘起，疑似闭合不严"]')

    model.invoke.side_effect = respond
    agent = InspectionAgent.__new__(InspectionAgent)
    agent.evidence_model = agent.model = model
    agent.local_review = True
    buf = BytesIO()
    Image.new("RGB", (1024, 768)).save(buf, "JPEG")
    result = agent.invoke({"image": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()})
    trace = result["trace"]
    assert trace["stages"][0]["grounding"]["bbox"] == CASE_BOX
    review = trace["stages"][-1]["evidenceReview"]
    assert not review["uncertain"] and not review["labels"]
    assert review["components"][1]["state"] == "intact"
    assert review["components"][2]["reason"] == "unverified_closure"
    assert review["components"][3]["reason"] == "context_only"
    assert model.invoke.call_count == 4 and "followUp" not in review
    assert "仅供回看" in model.invoke.call_args_list[0].args[0][0]["content"][1]["text"]
    doc = report_revision_state(dict(response=result["report"], trace=trace), [])["effectiveReportDocument"]
    assert trace["summary"]["final"]["verdict"] == review["screening"]["result"] == "疑似隐患"
    assert doc["verdict"] == "suspected"
    assert trace["summary"]["final"]["evidenceVerdict"] != "不合规"
    finding, = doc["screening"]["findings"]
    assert finding["level"] == "suspected"
    assert "疑似闭合不严" in finding["description"] and "铰链" in finding["action"]
    assert "无物品遮挡箱体" in finding["detail"] and "消火栓字样" in doc["screening"]["basis"]
    assert "已排除" not in result["report"]


def test_route_keeps_ambiguous_cabinets_separate(model):
    data = cabinet()
    data["detections"].append(dict(data["detections"][1], bboxNorm=[.1,.1,.3,.4], confidence=.51))
    model.invoke.return_value = reply(json.dumps({"task_id": uid("hydrant_case")}))
    _, meta = resolve_intent(model, "", "original", detections=data)
    assert not meta["grounding"]


def test_bottle_box_does_not_crop_out_fittings(model):
    data = {"detections": [
        dict(className="灭火器/瓶体", confidence=.9, bboxNorm=[.3, .3, .7, .9]),
        dict(className="灭火器/压力指示器", confidence=.7, bboxNorm=[.4, .2, .5, .3])]}
    model.invoke.return_value = reply(json.dumps({"task_id": uid("fire_extinguisher")}))
    _, meta = resolve_intent(model, "", "original", detections=data)
    assert not meta["grounding"]


@pytest.mark.parametrize("words", ["箱门贴有消火栓字样", "门板上写着“消火栓”", "消火栓", "箱门消火栓字样清晰无模糊"])
def test_only_rust_unresolved_keeps_visible_details(words):
    rows = sign_rows()
    rows[0][4] = words
    review = validate_evidence(parse_appearance(appearance(rows)), [SIGN, BLUR, ACCESS, "室内消火栓箱锈蚀"],
                               dict(cabinet(), subjectBox=CASE_BOX))
    assert review["uncertain"] == ["室内消火栓箱锈蚀"]
    review.update(compactReview=True, checkPlan=dict(branch="indoor_hydrant"))
    _, public = render_evidence(review, "箱体外观")
    assert all(text in public for text in (words, "标识清晰", "无物品遮挡箱体", "锈蚀", "部分可核验"))
    assert all(text not in public for text in ("箱门及箱体状况", "拍全箱体", "已排除", "未发现明显隐患"))


@pytest.mark.parametrize("index,value", [(4, "箱门未贴消火栓字样"), (4, "箱门贴有消防字样"),
                                          (5, False), (3, [10, 20, 120, 90])])
def test_wrong_or_unreadable_text_is_not_verified(index, value):
    rows = sign_rows()
    rows[0][index] = value
    review = validate_evidence(parse_appearance(appearance(rows)), [SIGN, BLUR, ACCESS],
                               dict(cabinet(), subjectBox=CASE_BOX))
    assert review["uncertain"] == [SIGN, BLUR]
    _, public = render_evidence(review, "箱体外观")
    assert "无物品遮挡箱体" in public and "标识清晰" not in public and "中文标识" in public


def test_short_reading_does_not_clear_another_sign():
    rows = sign_rows()
    rows[1][3] = [742, 331, 776, 370]
    rows[2][4] = "箱门前通道畅通"
    review = validate_evidence(parse_appearance(appearance(rows)), [SIGN, BLUR, ACCESS],
                               dict(cabinet(), subjectBox=CASE_BOX))
    assert review["uncertain"] == [BLUR]
    _, public = render_evidence(review, "箱体外观")
    assert "箱门前通道畅通" in public and "标识清晰" not in public


def test_multigroup_not_merged():
    data = sample()
    data["detections"].append(dict(className=PREFIX+"湿式报警阀", confidence=.9, bboxNorm=[.8,.1,.9,.2]))
    assert not route.single_group(data)


@pytest.mark.parametrize("outlet,expected,confirmed", [
    ("可见", "部分可核验", False), ("管竖柄横", "疑似隐患", False), ("关位指示", "疑似隐患", True),
])
def test_pipeline_bound_outlet(model, monkeypatch, outlet, expected, confirmed):
    data = sample()
    targets = route.single_group(data)
    readings = {p["id"]: {"出水口控制阀": outlet, "压力开关": "模块亮灯"}.get(p["name"], "可见")
                for p in targets}
    ref = next(p["id"] for p in targets if p["name"] == "出水口控制阀")
    readings[ref+"_plate"] = "常开"
    model.invoke.side_effect = [reply(json.dumps({"task_id": uid(route.KEY)})), reply(json.dumps(readings))]
    detect = Mock(return_value=data)
    monkeypatch.setattr(router, "detect_required", detect)
    agent = InspectionAgent.__new__(InspectionAgent)
    agent.evidence_model = model
    agent.local_review = True
    buf = BytesIO()
    Image.new("RGB", (720, 480)).save(buf, "JPEG")
    image = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    result = agent.invoke({"image": image})
    assert detect.call_count == 1 and model.invoke.call_count == 2
    stages = result["trace"]["stages"]
    assert stages[0]["taskId"] == uid(route.KEY)
    review = stages[-1]["evidenceReview"]
    assert review["fieldCalls"][0]["crops"]
    assert bool(review["labels"]) == confirmed
    assert result["usage"]["total_tokens"] == 18
    assert "进水口控制阀可读到" not in result["report"] and "未发现明显隐患" not in result["report"]
    doc = report_revision_state(dict(response=result["report"], trace=result["trace"]), [])
    screen = doc["effectiveReportDocument"]["screening"]
    assert "亮灯" in screen["basis"] and "挂牌" in screen["basis"]
    assert review["screening"]["result"] == expected
    assert bool(screen["findings"]) == (expected == "疑似隐患")


def test_pipe_does_not_prove_handle_direction():
    target = dict(id="T1", name="报警管路", bbox=[.1,.4,.5,.5])
    data = {"T1": "管横柄竖", "T1_plate": "不清"}
    plan = [dict(label=route.BRANCH)]
    pipe = route.observations([target], data, plan)
    assert not pipe["spatialRisks"] and "关闭" not in pipe["fieldScene"]
    assert "竖向构件" in pipe["fieldScene"] and "阀轴" in pipe["fieldBasis"]
    valve = route.observations([dict(target, name="报警管路控制阀")], data, plan)
    assert valve["spatialRisks"][0]["label"] == route.BRANCH
    assert valve["checks"][0]["state"] == "uncertain"


def test_field_valve_proposals_without_a_subject_box():
    rows = [dict(className="消防供水设施/管网蝶阀", confidence=.9, bboxNorm=[x,.45,x+.3,.7])
            for x in (.02, .65)]
    rows.append(dict(className="消防供水设施/消防给水管道", confidence=.9, bboxNorm=[.73,.64,.85,.99]))
    raw = dict(fieldTask="water_supply", detections=rows)
    assert [r["bbox"] for r in state_proposals(raw)] == [r["bboxNorm"] for r in rows[:2]]
    assert not state_proposals(dict(raw, fieldTask=None))
    assert not state_proposals(dict(raw, secondary=True))
    assert not state_proposals(dict(raw, detections=rows+sample()["detections"]))


@pytest.mark.parametrize("form,expected", [("array", True), ("object", True), ("duplicate", False),
                                            ("truncated", False), ("outside", False)])
def test_single_pin_needs_an_assigned_hole(model, form, expected):
    rows = [dict(className=pin_review.HANDLE, confidence=.94, bboxNorm=[.2,.2,.8,.5]),
            dict(className="灭火器/瓶体", confidence=.91, bboxNorm=[.2,.5,.8,1])]
    check = dict(label=pin_review.PIN, state="refuted", evidence_ids=["original"])
    review = dict(checks=[check], captureContext="unknown", observations=[
        dict(id="original", claim=pin_review.PIN, bbox=rows[0]["bboxNorm"], text="压把销孔处有保险销穿入")])
    hole = dict(id=1, clear=True, round_rim=True, hole="empty", bbox=[320,400,390,540])
    if form == "outside":
        hole["bbox"] = [0,0,10,10]
    raw = json.dumps(dict(items=[hole]) if form == "object" else [hole] * (2 if form == "duplicate" else 1))
    model.invoke.return_value = reply(raw[:-1] if form == "truncated" else raw)
    buf = BytesIO()
    Image.new("RGB", (1000, 1000)).save(buf, "JPEG")
    image = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    pin_review.verify_pins(model, image, review, dict(detections=rows, imageWidth=1000, imageHeight=1000),
                           {}, field=True)
    assert check["state"] == "uncertain" and not review["observations"]
    assert bool(review.get("weakObservations")) == expected
