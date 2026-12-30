import base64
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from backend.modules.inspection.availability import ComponentUnavailable
from backend.modules.inspection.check_plan import CHECKS, PREFIXES, build_check_plan
from backend.modules.inspection.labels import BRANCH_LABELS, APPEARANCE_LABELS, INTERNAL_LABELS
from backend.modules.inspection.evidence_gate import render_evidence, review_image_evidence, validate_evidence
from backend.modules.inspection.image_evidence import image_review_content, normalized_box, conflicting_facility_evidence
from backend.modules.inspection.intent import resolve_intent, secondary_subject
from backend.modules.inspection.facility_checks import EXTENDED_TYPES, EXTENDED_LABELS, PIN, SEQUENCER, STATE_CUES, WIRING
from backend.modules.inspection.output_formatter import format_public_report


MISSING = "室内消火栓无消防水枪"
PRESSURE = "灭火器压力指示异常"
RUST = "室内消火栓箱锈蚀"
BODY, ACCESS, DAMAGE, MARK, BURIED = BRANCH_LABELS["outdoor_hydrant"]


def observation(**kwargs):
    return {"id": "e1", "text": "箱底左侧可见棕色锈斑", "bbox": [0.1, 0.2, 0.5, 0.6],
            "kind": "visual", **kwargs}


def check(label=RUST, **kwargs):
    return {"label": label, "state": "supported", "evidence_ids": ["e1"], **kwargs}


def review(obs=None, checks=None, **kwargs):
    return {"observations": [observation()] if obs is None else obs,
            "checks": [check()] if checks is None else checks, "scope_complete": True, **kwargs}


def test_outdoor_access_negation_does_not_cancel_visible_hydrant():
    box = [.363, .396, .383, .454]
    data = review([
        observation(text="室外消火栓本体位于绿化带内，红色立式栓体可见，顶部有盖，两侧有出水口。", bbox=box),
        observation(id="e2", text="栓体周围有绿色草丛，但未见明显障碍物阻挡接近路径。", bbox=[.35, .42, .395, .46]),
        observation(id="e3", text="栓体上未见明显标识牌。", bbox=box),
        observation(id="e4", text="栓体表面有斑驳痕迹，疑似锈蚀或污渍。", bbox=box),
    ], [check(BODY, state="refuted"), check(ACCESS, state="refuted", evidence_ids=["e2"])],
        capture_context="onsite")
    result = validate_evidence(data, [BODY, ACCESS, DAMAGE, MARK], {"subjectBox": box})
    assert not result["conflicts"] and not result["labels"]
    assert result["uncertain"] == [DAMAGE, MARK]
    _, report = render_evidence(result, "室外消火栓")
    assert "部分可核验" in report and "室外消火栓" in report and "出水口" in report
    assert "近拍" in report and "表面" in report and "标识" in report
    assert "全景" not in report and "未覆盖" not in report


@pytest.mark.parametrize("text", ["栓体右侧出水口可见。", "室外消火栓标志牌清晰可见。",
                                  "栓体周围未见障碍物。", "栓体不可见。"])
def test_outdoor_accessories_do_not_confirm_body(text):
    result = validate_evidence(review([observation(text=text)], [check(BODY, state="refuted")]), [BODY], {})
    assert result["uncertain"] == [BODY]
    assert "部分可核验" not in render_evidence(result, "室外消火栓")[1]


def test_outdoor_body_does_not_invent_outlets_or_dismiss_obstruction():
    body = observation(text="红色立式栓体可见，未见两侧有出水口。")
    row = check(BODY, state="refuted")
    result = validate_evidence(review([body], [row]), [BODY, MARK], {})
    report = render_evidence(result, "室外消火栓")[1]
    assert "栓体可见" in report and "出水口" not in report
    blocked = observation(id="e2", text="栓体前方停放车辆，阻挡接近路径。")
    data = review([body, blocked], [row, check(ACCESS, evidence_ids=["e2"])], capture_context="onsite")
    result = validate_evidence(data, [BODY, ACCESS], {})
    assert result["labels"] == [ACCESS]
    assert "疑似隐患" in render_evidence(result, "室外消火栓")[1]


def test_outdoor_missing_sign_is_not_a_missing_hydrant():
    fact = observation(text="未见栓体标识。", kind="absence", coverage_complete=True)
    result = validate_evidence(review([fact], [check(BODY, coverage_complete=True)]), [BODY], {})
    assert result["uncertain"] == [BODY] and not result["labels"]


def test_outdoor_real_absence_and_same_location_conflict():
    missing = observation(kind="absence", coverage_complete=True, text="原安装位置完整可见，室外消火栓栓体缺失。")
    present = observation(id="e2", text="红色立式栓体可见。")
    row = check(BODY, coverage_complete=True)
    assert validate_evidence(review([missing], [row]), [BODY], {})["labels"] == [BODY]
    for claim in (row, check(BODY, state="refuted", evidence_ids=["e2"])):
        result = validate_evidence(review([missing, present], [claim]), [BODY], {})
        assert result["conflicts"] == [BODY] and not result["labels"]
    data = review([present], [check(BODY, state="refuted", evidence_ids=["e2"])])
    assert validate_evidence(data, [BODY], {"subjectBox": [.7, .7, .9, .9]})["uncertain"] == [BODY]


@pytest.mark.parametrize("box", [[0, 0, 2, 1], [0.5, 0, 0.1, 1], [0, 0, float("nan"), 1],
                                [0, 0, True, 1], [0, 1], "0,0,1,1"])
def test_invalid_regions_cannot_anchor_claims(box):
    assert normalized_box(box) is None
    result = validate_evidence(review(obs=[observation(bbox=box)]), [RUST], {})
    assert result["verdict"] == "无法判断"
    assert not result["labels"]


def test_supported_anomaly_survives_another_uncertain_item():
    result = validate_evidence(review(), [RUST, MISSING], {})
    assert result["labels"] == [RUST]
    assert result["uncertain"] == [MISSING]
    structured, public = render_evidence(result, "内部组件")
    assert "结论：不合规" in structured
    assert "棕色锈斑" in public
    assert "待核验" not in public and MISSING not in public
    assert "未验证设备运行功能" not in public


@pytest.mark.parametrize("coverage", [False, "true", None])
def test_incomplete_or_coerced_coverage_cannot_prove_absence(coverage):
    data = review(obs=[observation(kind="absence", text="水枪存放区域为空", coverage_complete=coverage)],
                  checks=[check(MISSING, coverage_complete=coverage)])
    assert validate_evidence(data, [MISSING], {})["labels"] == []


def test_complete_empty_region_can_support_absence():
    data = review(obs=[observation(kind="absence", text="完整水枪存放区域为空", coverage_complete=True)],
                  checks=[check(MISSING, coverage_complete=True)])
    assert validate_evidence(data, [MISSING], {})["labels"] == [MISSING]


def test_pressure_requires_readable_original_pixels_even_for_normal_verdict():
    data = review(obs=[observation(kind="reading", text="表盘指针位于绿色区域", readable=True,
                                  bbox=[0.1, 0.1, 0.12, 0.12])],
                  checks=[check(PRESSURE, state="refuted", readable=True)])
    rejected = validate_evidence(data, [PRESSURE], {"imageWidth": 1000, "imageHeight": 1000})
    assert rejected["verdict"] == "无法判断"
    assert "指针位于绿色" not in render_evidence(rejected, "灭火器")[1]
    data["observations"][0]["bbox"] = [0.1, 0.1, 0.5, 0.5]
    assert validate_evidence(data, [PRESSURE], {"imageWidth": 1000, "imageHeight": 1000})["verdict"] == "合规"


def test_pressure_cannot_bypass_readability_using_visual_kind():
    data = review(obs=[observation(text="指针位于绿色区")], checks=[check(PRESSURE, state="refuted")])
    result = validate_evidence(data, [PRESSURE], {})
    assert not result["observations"]
    assert result["verdict"] == "无法判断"


@pytest.mark.parametrize("data", [None, [], {}, {"observations": "bad", "checks": "bad"},
                                  review(checks=[check(evidence_ids=["missing"])]),
                                  review(checks=[check(state=[])]),
                                  review(obs=[observation(kind=[])]),
                                  review(checks=[check(), check(state="refuted")])])
def test_incomplete_or_malformed_review_never_means_pass(data):
    assert validate_evidence(data, [RUST], {})["verdict"] == "无法判断"


def test_observation_ids_cannot_be_reused_to_change_the_evidence():
    data = review(obs=[observation(), observation(text="表面无锈蚀")])
    assert validate_evidence(data, [RUST], {})["labels"] == []


@pytest.mark.parametrize("text", ["阀门已经锈死", "设备功能正常", "植物距离接口不足20cm"])
def test_nonvisual_claims_do_not_reach_public_report(text):
    result = validate_evidence(review(obs=[observation(text=text)]), [RUST], {})
    assert text not in render_evidence(result, "内部组件")[1]


def test_review_failure_does_not_restore_draft_labels():
    model = Mock()
    model.invoke.side_effect = RuntimeError("not for user output")
    with pytest.raises(ComponentUnavailable) as failure:
        review_image_evidence(model, "image", "indoor_hydrant", "内部组件", f"隐患标签：{MISSING}", {})
    assert str(failure.value) == "后台组件「模型 3」未启动"


def test_formatter_never_invents_visibility_from_yolo_or_empty_evidence():
    source = "检查范围：内部组件\n结论：合规\n可见依据：\n隐患标签：无"
    report = format_public_report(source, {"detections": [{"label": "水枪", "confidence": 0.99}]})
    assert "检测结论：无法判断" in report
    assert "配置齐全" not in report and "消防水枪" not in report


def test_image_crops_keep_original_and_do_not_enlarge_tiny_details():
    buffer = io.BytesIO()
    Image.new("RGB", (200, 100)).save(buffer, format="PNG")
    image = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    result = {"detections": [{"className": "灭火器/压力指示器", "confidence": 0.9,
                              "bboxNorm": [0.1, 0.1, 0.2, 0.3]}]}
    content = image_review_content(image, "核验", result)
    assert content[0]["image_url"]["url"] == image
    crop = Image.open(io.BytesIO(base64.b64decode(content[-1]["image_url"]["url"].partition(",")[2])))
    assert crop.width < 50 and crop.height < 50


def test_sprinkler_crop_survives_crowded_scene_without_extra_images():
    buffer = io.BytesIO()
    Image.new("RGB", (300, 200)).save(buffer, format="PNG")
    image = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    def region(name, score):
        return {"className": name, "confidence": score, "bboxNorm": [0.2, 0.3, 0.24, 0.35]}
    result = {"detections": [region(f"管道部件{i}", 0.9) for i in range(8)]
              + [region("湿式自动喷水灭火系统/洒水喷头/下垂型喷头", 0.65)]}
    parts = image_review_content(image, "", result)
    crop_labels = [p["text"] for p in parts if p.get("text", "").startswith("局部候选")]
    assert len(crop_labels) == 6
    assert "洒水喷头/" in crop_labels[0]


@pytest.mark.parametrize("branch", ["water_pump_connector", "water_supply"])
def test_grounded_route_accepts_specific_equipment_and_preserves_anchor(monkeypatch, branch):
    monkeypatch.setenv("YOLO_MODE", "unified")
    payload = {"inspection_type": branch, "confidence": 0.95, "scope_hint": "detection_only",
               "evidence": "设备可见结构", "identity_status": "confirmed",
               "evidence_bbox": [0.1, 0.1, 0.9, 0.9], "distinguishing_evidence": "已核对区别于相似设备的结构"}
    model = Mock()
    model.invoke.return_value = SimpleNamespace(content=json.dumps(payload), usage={})
    intent, meta = resolve_intent(model, "固定任务不能改变分流", "image", detections={})
    assert intent.inspection_type == branch
    assert meta["grounding"]["bbox"] == payload["evidence_bbox"]
    assert "固定任务不能改变分流" not in str(model.invoke.call_args)
    payload.pop("evidence_bbox")
    model.invoke.return_value.content = json.dumps(payload)
    assert resolve_intent(model, "", "image", detections={})[0].inspection_type == "unknown"


@pytest.mark.parametrize("first_available, local_review", [(True, False), (False, False), (True, True)])
def test_pipeline_applies_evidence_gate_after_legacy_report_rules(monkeypatch, first_available, local_review):
    from backend.modules.inspection import pipeline
    from backend.modules.inspection.intent import IntentResult
    monkeypatch.setenv("YOLO_MODE", "unified")
    raw = {"enabled": True, "detections": [], "imageWidth": 1000, "imageHeight": 1000}
    monkeypatch.setattr(pipeline, "resolve_yolo_route", lambda *a, **k: (
        IntentResult("unknown", 0, "unknown", "", "unified_yolo"), raw,
        {"unifiedResult": raw, "probes": []}))
    monkeypatch.setattr(pipeline, "resolve_intent", lambda *a, **k: (
        IntentResult("fire_extinguisher", 0.9, "extinguisher", "瓶体可见", "qwen_vl"), {"usage": {}}))
    draft = "检查范围：灭火器\n结论：合规\n可见依据：指针清晰位于绿色区域\n隐患标签：无"
    agent = object.__new__(pipeline.InspectionAgent)
    agent.settings = SimpleNamespace(max_output_chars=2000)
    agent.local_review = local_review
    agent.model = Mock(invoke=Mock(return_value=SimpleNamespace(content=draft, usage={})))
    if not first_available:
        agent.model.invoke.side_effect = ConnectionError("local model offline")
    agent.judge_model = Mock(invoke=Mock(return_value=SimpleNamespace(content=draft, usage={})))
    agent.evidence_model = Mock(invoke=Mock(return_value=SimpleNamespace(content="not json", usage={})))
    if not first_available:
        with pytest.raises(ComponentUnavailable, match="后台组件「模型 2」未启动"):
            agent.invoke({"image": "data:image/jpeg;base64,test"})
        agent.evidence_model.invoke.assert_not_called()
        return
    state = agent.invoke({"image": "data:image/jpeg;base64,test"})
    assert "结论：无法判断" in state["report"]
    assert "指针清晰位于绿色区域" not in state["report"]
    assert state["trace"]["stages"][-1]["name"] == "image_evidence_gate"
    agent.judge_model.invoke.assert_not_called()
    if local_review:
        agent.model.invoke.assert_not_called()
        assert state["raw_report"] == ""
        summary = state["trace"]["summary"]
        assert summary["first"]["skipped"] is True
        assert not any(issue["type"] == "qwen_corrected" for issue in summary["issues"])
        assert not any(s["name"] == "qwen_first" for s in state["trace"]["stages"])
        assert state["yolo"] == raw
    else:
        agent.model.invoke.assert_called_once()
        assert any(issue["type"] == "qwen_corrected" for issue in state["trace"]["summary"]["issues"])


@pytest.mark.parametrize("text,complete,width,expected", [
    ("压把保险销孔为空，未插销", True, 1000, True),
    ("压把保险销孔为空", False, 1000, False),
    ("压把保险销孔为空", True, 60, False),
    ("压把处未见保险销", True, 1000, False),
    ("压把保险销孔并非为空", True, 1000, False),
])
def test_missing_pin_needs_a_clear_empty_slot(text, complete, width, expected):
    obs = observation(text=text, kind="absence", coverage_complete=complete)
    data = review(obs=[obs], checks=[check(PIN, coverage_complete=complete)], capture_context="onsite")
    raw = {"subjectBox": [0, 0, .6, 1], "imageWidth": width, "imageHeight": 1000}
    assert bool(validate_evidence(data, [PIN], raw)["labels"]) == expected
    raw["detections"] = [dict(className="灭火器/保险装置", bboxNorm=obs["bbox"], confidence=.92)]
    assert not validate_evidence(data, [PIN], raw)["labels"]


@pytest.mark.parametrize("text,expected", [
    ("安全出口标志灯进线口导线未穿管，导线裸露", True),
    ("应急灯进线口旁边电线未穿管且外露", False),
    ("应急灯进线口导线未穿管但未见裸露", False),
    ("应急灯进线口导线未穿管", False),
    ("应急灯进线口保护管连续，无导线外露", False),
])
def test_wiring_requires_exposed_wiring_at_same_lamp(text, expected):
    data = review(obs=[observation(text=text)], checks=[check(WIRING)], capture_context="onsite")
    assert bool(validate_evidence(data, [WIRING], {"subjectBox": [0, 0, .6, 1]})["labels"]) == expected
    data["capture_context"] = "product"
    assert not validate_evidence(data, [WIRING], {"subjectBox": [0, 0, .6, 1]})["labels"]


def test_second_subject_requires_a_separate_and_specific_identity():
    primary = {"bbox_format": "norm1000", "evidence_bbox": [0, 0, .5, .6]}
    lamp = dict(inspection_type="emergency_lighting", identity_status="confirmed", confidence=.94,
                evidence_bbox=[600, 20, 980, 500], distinguishing_evidence="安全出口标志灯")
    assert secondary_subject("fire_detector", {**primary, "secondary": lamp}, {})["bbox"][0] == .6
    conflict = dict(className="火灾自动报警系统/点型火灾探测器", confidence=.9, bboxNorm=[.7, .1, .8, .2])
    assert not secondary_subject("fire_detector", {**primary, "secondary": lamp}, {"detections": [conflict]})
    for invalid in (dict(confidence=.3), dict(confidence=True), dict(identity_status="uncertain"),
                    dict(evidence_bbox=[100, 100, 300, 300]), dict(distinguishing_evidence="普通吸顶灯"),
                    dict(distinguishing_evidence="未见安全出口标志"), dict(inspection_type=["sprinkler"])):
        assert not secondary_subject("fire_detector", {**primary, "secondary": {**lamp, **invalid}}, {})


def test_two_subjects_share_inference_but_not_evidence():
    spray, = EXTENDED_LABELS["sprinkler"]
    lamp = dict(branch="emergency_lighting", bbox=[.6, .1, 1, .7])
    raw = {"subjectBox": [0, 0, .5, .6], "imageWidth": 800, "imageHeight": 800}
    a = observation(text="喷头感温元件裸露，无包裹")
    b = observation(id="lamp", text="应急灯进线口导线未穿管，导线外露", bbox=[.7, .2, .9, .4])
    data = review([a, b], [check(spray, state="refuted"), check(WIRING, evidence_ids=["lamp"])],
                  capture_context="onsite")
    model = Mock()
    model.invoke.return_value = SimpleNamespace(content=json.dumps(data), usage={"total_tokens": 100})
    _, public, audit, usage = review_image_evidence(
        model, "image", "sprinkler", "洒水喷头", "", raw, secondary=lamp)
    assert audit["labels"] == [WIRING] and audit["verdict"] == "不合规"
    assert "应急照明" in public and audit["checkPlan"]["secondary"] == lamp
    model.invoke.assert_called_once()
    assert usage == {"total_tokens": 100} and "checkAnchors" not in raw
    b["bbox"] = a["bbox"]
    result = validate_evidence(data, [spray, WIRING], {**raw, "checkAnchors": {WIRING: lamp["bbox"]}})
    assert result["uncertain"] == [WIRING] and not result["labels"]


def test_unrelated_empty_area_cannot_prove_missing_water_gun():
    data = review(obs=[observation(text="水枪支架位于箱内"),
                       observation(id="e2", text="箱底储物格为空", kind="absence", coverage_complete=True)],
                  checks=[check(MISSING, evidence_ids=["e1", "e2"], coverage_complete=True)])
    assert validate_evidence(data, [MISSING], {})["verdict"] == "无法判断"


def test_readable_nameplate_cannot_verify_pressure():
    data = review(obs=[observation(text="压力表外圈可见"),
                       observation(id="e2", text="铭牌标示型号", kind="reading", readable=True)],
                  checks=[check(PRESSURE, state="refuted", evidence_ids=["e1", "e2"], readable=True)])
    assert validate_evidence(data, [PRESSURE], {"imageWidth":1000,"imageHeight":1000})["verdict"] == "无法判断"


def test_conflict_checks_only_the_selected_subject_region():
    raw = {"detections": [{"className": name, "bboxNorm": [0.1, 0.1, 0.4, 0.4], "confidence": 0.9}
                          for name in ("消防水泵接合器/本体", "消防水泵接合器/消防接口")]}
    assert conflicting_facility_evidence("outdoor_hydrant", [0, 0, 0.5, 0.5], raw) == "water_pump_connector"
    assert conflicting_facility_evidence("outdoor_hydrant", [0.6, 0.6, 1, 1], raw) is None
    raw["detections"].pop()
    assert conflicting_facility_evidence("outdoor_hydrant", [0, 0, 0.5, 0.5], raw) is None


@pytest.mark.parametrize("second_type,expected", [("outdoor_hydrant", "unknown"),
                                                 ("water_pump_connector", "water_pump_connector")])
def test_coherent_conflicting_components_require_new_image_review(monkeypatch, second_type, expected):
    monkeypatch.setenv("YOLO_MODE", "unified")
    def answer(branch):
        return SimpleNamespace(content=json.dumps({
            "inspection_type": branch, "confidence": 0.9, "evidence": "主体的可见结构",
            "identity_status": "confirmed", "evidence_bbox": [0.1, 0.1, 0.9, 0.9],
            "distinguishing_evidence": "从原图核对的区分特征", "scope_hint": "outdoor",
        }), usage={"total_tokens": 10})
    model = Mock()
    model.invoke.side_effect = [answer("outdoor_hydrant"), answer(second_type)]
    raw = {"detections": [{"className": name, "bboxNorm": [0.1, 0.1, 0.9, 0.9], "confidence": 0.9}
                          for name in ("消防水泵接合器/本体", "消防水泵接合器/消防接口")]}
    intent, meta = resolve_intent(model, "", "image", detections=raw)
    assert intent.inspection_type == expected
    assert meta["usage"]["total_tokens"] == 20
    assert model.invoke.call_count == 2


def test_detector_identity_must_refer_to_the_small_detector_not_another_lamp():
    raw = {"detections": [{"className": "火灾自动报警系统/点型火灾探测器",
                           "bboxNorm": [0.56, 0.47, 0.61, 0.52], "confidence": 0.9}]}
    assert conflicting_facility_evidence("fire_detector", [0.49, 0.57, 0.56, 0.67], raw) == "fire_detector"
    assert conflicting_facility_evidence("fire_detector", [0.55, 0.46, 0.62, 0.53], raw) is None


def test_json_retry_requires_a_fresh_valid_image_review():
    model = Mock()
    model.invoke.side_effect = [SimpleNamespace(content="invalid", usage={"total_tokens": 2}),
                               SimpleNamespace(content=json.dumps(review()), usage={"total_tokens": 3}),
                               SimpleNamespace(content='{"items":[]}', usage={"total_tokens": 4})]
    _, _, result, usage = review_image_evidence(model, "image", "indoor_hydrant", "内部组件", "", {})
    assert result["formatRetries"] == 1 and not result["error"]
    assert result["labels"] == [RUST]
    assert usage["total_tokens"] == 9 and model.invoke.call_count == 3


def test_soft_hose_is_not_evidence_that_fire_hose_is_present():
    label = "室内消火栓无消防水带"
    data = review(obs=[observation(text="软管盘绕于卷盘上")], checks=[check(label, state="refuted")])
    result = validate_evidence(data, [label], {})
    assert result["verdict"] == "无法判断" and result["uncertain"] == [label]


def test_unrelated_observation_cannot_support_an_anomaly():
    data = review(obs=[observation(text="墙上贴有操作说明")])
    assert validate_evidence(data, [RUST], {})["labels"] == []


@pytest.mark.parametrize("branch", EXTENDED_TYPES)
def test_extended_facility_enters_assessment_not_description(branch, monkeypatch):
    from backend.modules.inspection import pipeline
    from backend.modules.inspection.intent import IntentResult
    raw = {"enabled": True, "detections": []}
    monkeypatch.setattr(pipeline, "resolve_yolo_route", lambda *a, **kw: (
        IntentResult("unknown", 0, "unknown", "", "unified_yolo"), raw,
        {"unifiedResult": raw, "probes": []}))
    monkeypatch.setattr(pipeline, "resolve_intent", lambda *a, **kw: (
        IntentResult(branch, 0.95, "facility_checks", "已确认主体", "qwen_vl"), {"usage": {}}))
    agent = object.__new__(pipeline.InspectionAgent)
    agent.evidence_model = Mock()
    # 供水专项只有在定位到所有检查部位时才会生成完整的检查表。
    response = {}
    if branch == "water_supply":
        from backend.modules.inspection.water_supply import PARTS, RULES
        response["parts"] = [{"part": part, "bbox": [.1, .2, .4, .6]} for part in PARTS]
    agent.evidence_model.invoke.return_value = SimpleNamespace(content=json.dumps(response), usage={})
    state = agent.invoke({"image": "data:image/jpeg;base64,test"})
    assert state["task"] == "facility_checks"
    assert state["report"].startswith("一、检测结论：无法判断")
    assert "未开展合规判定" not in state["report"]
    evidence = state["trace"]["stages"][-1]["evidenceReview"]
    # 无检测框时，不对未知扇数的门发起双扇顺序器检查。
    assert set(evidence["uncertain"]) == set(EXTENDED_LABELS[branch]) - {SEQUENCER}
    # 供水采用带部位、读数和定位约束的专项判据，不套通用正反关键词。
    validators = RULES if branch == "water_supply" else STATE_CUES
    assert set(EXTENDED_LABELS[branch]) <= validators.keys() | {SEQUENCER}


@pytest.mark.parametrize("text,state,verdict", [
    ("喷头感温元件被塑料膜包裹", "supported", "不合规"),
    ("喷头感温元件裸露，无包裹", "refuted", "合规"),
    ("喷头感温元件裸露，无包裹", "supported", "无法判断"),
    ("喷头被塑料膜包裹", "refuted", "无法判断"),
])
def test_sprinkler_checks_observation_polarity(text, state, verdict):
    label, = EXTENDED_LABELS["sprinkler"]
    data = review(obs=[observation(text=text)], checks=[check(label,state=state)])
    assert validate_evidence(data, [label], {})["verdict"] == verdict


def test_foliage_at_base_does_not_prove_obstructed_operation():
    label = "水泵接合器操作区域被遮挡"
    data = review(obs=[observation(text="接合器底部与侧面被绿叶部分遮挡")],
                  checks=[check(label)], capture_context="onsite")
    assert validate_evidence(data, [label], {})["verdict"] == "无法判断"


@pytest.mark.parametrize("text,state", [
    ("通道远端无法确认是否畅通", "refuted"),
    ("通道不畅通", "refuted"),
    ("通道可能被杂物占用", "supported"),
])
def test_uncertain_or_negated_cue_does_not_establish_passage_verdict(text, state):
    label = "疏散通道被占用堵塞"
    data = review(obs=[observation(text=text)], checks=[check(label, state=state)], capture_context="onsite")
    assert validate_evidence(data, [label], {})["verdict"] == "无法判断"


@pytest.mark.parametrize("context", ["product", "unknown", None])
def test_product_or_partial_photos_cannot_prove_clear_access(context):
    text = "灭火器置于推车架上，取用路径无障碍"
    data = review(obs=[observation(text=text)], checks=[], capture_context=context)
    result = validate_evidence(data, ["灭火器被遮挡或取用受限"], {})
    assert text not in render_evidence(result, "灭火器")[1]
    assert result["verdict"] == "无法判断"


def test_self_contradictory_appearance_is_not_rendered():
    data = review(obs=[observation(text="红色手轮位于阀体顶部，完整可见，呈黑色圆形结构")])
    result = validate_evidence(data, [RUST], {})
    assert not result["observations"]


def test_coordinates_are_kept_in_trace_not_product_prose():
    result = validate_evidence(review(obs=[observation(text="主体区域[0.1,0.2,0.5,0.6]内箱底可见锈斑")]), [RUST], {})
    assert result["observations"][0]["bbox"] == [0.1, 0.2, 0.5, 0.6]
    assert "[0.1" not in render_evidence(result, "内部组件")[1]


def _reply(data):
    return SimpleNamespace(content=json.dumps(data, ensure_ascii=False), usage={"total_tokens": 3})


def _focus_row(label, text, state="refuted", **kwargs):
    return {"label": label, "state": state, "text": text, "kind": "visual",
            "bbox": [110, 210, 490, 590], **kwargs}


@pytest.mark.parametrize("wrapped", [False, True])
def test_review_only_rechecks_the_gap_and_preserves_first_pass(wrapped):
    access, sign = EXTENDED_LABELS["water_pump_connector"]
    first = review([observation(id="focus_0", text="操作区域无遮挡")],
                   [check(access, state="refuted", evidence_ids=["focus_0"])], capture_context="onsite")
    rows = [_focus_row(sign, "标志牌写有喷淋供水系统", kind="reading", readable=True),
            _focus_row(access, "操作区域被阻挡", state="supported")]
    model = Mock()
    model.invoke.side_effect = [_reply(first), _reply({"items": rows} if wrapped else rows)]
    _, report, result, usage = review_image_evidence(model, "original", "water_pump_connector", "水泵接合器", "", {})
    assert model.invoke.call_count == 2 and usage["total_tokens"] == 6
    content = model.invoke.call_args.args[0][0]["content"]
    assert content[0]["image_url"]["url"] == "original"
    assert sign in content[1]["text"] and access not in content[1]["text"]
    assert result["followUp"]["resolved"] == [sign]
    assert result["verdict"] == "合规" and not result["uncertain"]
    assert len({o["id"] for o in result["observations"]}) == 2
    assert "待核" not in report and "补拍" not in report


@pytest.mark.parametrize("fragment", [
    {"items": [_focus_row(MISSING, "水枪存放区域为空", "supported", kind="absence", coverage_complete=False)]},
    {"items": [_focus_row(MISSING, "软管清晰可见")]},
    {"items": [_focus_row(MISSING, "水枪在位")] * 2},
    {"items": [_focus_row(MISSING, "水枪在位", bbox=[10, 10, 12, 1010])]},
    {"unexpected": True},
])
def test_recheck_never_relaxes_evidence_requirements(fragment):
    model = Mock()
    model.invoke.side_effect = [_reply(review()), _reply(fragment)]
    _, report, result, _ = review_image_evidence(model, "original", "indoor_hydrant", "内部组件", "", {})
    assert result["labels"] == [RUST] and MISSING in result["uncertain"]
    assert not result["followUp"]["resolved"]
    assert "棕色锈斑" in report and MISSING not in report and "待核" not in report


def test_same_place_conflict_and_incomplete_view_cannot_be_overruled():
    first = review([observation(text="箱体表面无锈迹")], [], scope_complete=False)
    model = Mock()
    model.invoke.side_effect = [_reply(first), _reply([_focus_row(RUST, "箱体有锈迹", "supported")])]
    _, report, result, _ = review_image_evidence(model, "image", "indoor_hydrant", "内部组件", "", {})
    assert result["followUp"]["conflicts"] == [RUST] and not result["labels"]
    assert "无法判断" in report and "待核" not in report and "箱体" in report and "栓口" not in report
    assert all(label not in report for label in result["uncertain"])
    assert len(report.split("\n\n")[0]) < 52


def test_rechecked_partial_cannot_pass_even_when_all_items_resolved():
    label = "疏散通道被占用堵塞"
    model = Mock()
    model.invoke.side_effect = [_reply(review([], [], scope_complete=False, capture_context="onsite")),
                                _reply([_focus_row(label, "走廊通道畅通")])]
    _, report, result, _ = review_image_evidence(model, "image", "evacuation_passage", "疏散通道", "", {})
    assert not result["uncertain"] and "无法判断" in report


def test_fully_verified_and_observation_only_do_not_recheck():
    label = "疏散通道被占用堵塞"
    model = Mock()
    model.invoke.return_value = _reply(review([observation(text="通道畅通")],
                                              [check(label, state="refuted")], capture_context="onsite"))
    for only in (True, False):
        _, report, result, _ = review_image_evidence(model, "image", "evacuation_passage", "疏散通道", "", {}, only)
        assert "followUp" not in result and "待核" not in report
        assert ("未开展合规判定" if only else "检测结论：未发现明显隐患") in report
    assert model.invoke.call_count == 2


def test_follow_up_service_failure_is_not_reported_as_an_image_problem():
    model = Mock()
    model.invoke.side_effect = [_reply(review()), TimeoutError()]
    with pytest.raises(ComponentUnavailable):
        review_image_evidence(model, "image", "indoor_hydrant", "内部组件", "", {})


def test_plans_cover_every_scope_without_treating_missing_boxes_as_missing_parts():
    assert set(PREFIXES) == set(BRANCH_LABELS)
    assert set(CHECKS) == {k for labels in BRANCH_LABELS.values() for k in labels} - {"灭火器压力指示器不可辨"}
    for scope, expected in (("箱体外观", APPEARANCE_LABELS), ("内部组件", INTERNAL_LABELS)):
        plan = build_check_plan("indoor_hydrant", scope, {})
        assert [row["label"] for row in plan] == expected
        assert all(row["question"] and not row["components"] for row in plan)
    assert build_check_plan("unknown", "", {}) == []


def test_checks_do_not_borrow_same_named_outdoor_hydrant_part():
    names = ["室外消火栓/消防接口", "室内消火栓/消防接口"]
    plan = build_check_plan("indoor_hydrant", "内部组件", {"detections": [
        {"className": name, "confidence": .8, "bboxNorm": [.1, .1, .9, .9]} for name in names]})
    assert plan[0]["components"] == [names[1]]
    assert all(names[0] not in row["components"] for row in plan)


@pytest.mark.parametrize("width,expected", [(600, "无法判断"), (1800, "合规")])
def test_original_sprinkler_pixels_and_scoped_follow_up(width, expected):
    label, = EXTENDED_LABELS["sprinkler"]
    name = "湿式自动喷水灭火系统/洒水喷头/下垂型喷头"
    anchor = [.262, .475, .302, .529]
    detections = {"imageWidth": width, "imageHeight": width * .75, "subjectBox": anchor,
                  "detections": [{"className": name, "confidence": .59, "bboxNorm": anchor},
                                 {"className": name, "confidence": .91, "bboxNorm": [.6, .1, .85, .3]},
                                 {"className": "火灾自动报警系统/点型火灾探测器",
                                  "confidence": .85, "bboxNorm": [.7, .2, .8, .3]}]}
    model = Mock()
    model.invoke.side_effect = [_reply(review([], [], capture_context="onsite")),
                                _reply([_focus_row(label, "喷头感温元件裸露，无包裹", bbox=[252, 465, 312, 539])])]
    _, report, result, _ = review_image_evidence(model, "image", "sprinkler", "洒水喷头", "", detections)
    assert model.invoke.call_count == (1 if width == 600 else 2)
    for call in model.invoke.call_args_list:
        prompt = call.args[0][0]["content"][1]["text"]
        assert label in prompt and "溅水盘" in prompt and name in prompt
        assert "点型火灾探测器" not in prompt and "0.91" not in prompt
    assert result["verdict"] == expected and not result["labels"]
    assert "待核" not in report and "未验证设备运行功能" not in report and label not in report
    if width == 600:
        assert result["detailLimit"]["width"] == 24 and result["followUp"]["remaining"] == [label]
        assert result["followUp"]["requested"] == []
        assert result["followUp"]["skipped"] == {label: "insufficient_original_detail_pixels"}
        assert "感温元件细节不清" in report
    else:
        assert result["followUp"]["resolved"] == [label] and "请近拍" not in report


def test_product_photo_does_not_recheck_installation_or_pass():
    model = Mock()
    model.invoke.return_value = _reply(review([], [], capture_context="product"))
    _, _, result, _ = review_image_evidence(model, "image", "water_pump_connector", "水泵接合器", "", {})
    assert set(result["followUp"]["skipped"]) == set(EXTENDED_LABELS["water_pump_connector"])
    assert result["verdict"] == "无法判断" and not result["labels"]
    model.invoke.assert_called_once()
