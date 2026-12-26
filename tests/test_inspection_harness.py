"""现场图回归：适用性、证据冲突及面向巡查人员的结果。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.modules.history.report_document import parse_report_document, render_report_document
from backend.modules.history.report_revision import report_revision_state
from backend.modules.inspection.evidence_gate import render_evidence, review_image_evidence, validate_evidence


BEND = "消防软管卷盘供水管道折弯严重"
DAMAGE = "灭火器瓶体明显破损或锈蚀"
GUN = "室内消火栓无消防水枪"
BOX = [0.1, 0.1, 0.9, 0.9]


def review(*rows, complete=True):
    facts, checks = [], []
    for i, (label, state, text) in enumerate(rows):
        key = f"obs{i}"
        kind = "absence" if state == "not_applicable" or (label == GUN and state == "supported") else "visual"
        facts.append(dict(id=key, text=text, bbox=BOX, kind=kind, coverage_complete=complete))
        checks.append(dict(label=label, state=state, evidence_ids=[key], coverage_complete=complete))
    return dict(observations=facts, checks=checks, capture_context="onsite", scope_complete=complete)


def run(first, second, branch="fire_extinguisher", scope="灭火器"):
    model = Mock()
    model.invoke.side_effect = [SimpleNamespace(content=json.dumps(x, ensure_ascii=False), usage={})
                                for x in (first, {"items": second})]
    return review_image_evidence(model, "image", branch, scope, "", {})


@pytest.mark.parametrize("denial", ["无明显破损", "未见明显破损", "未发现破损", "无破损"])
def test_damage_conflict_cannot_be_overwritten_by_follow_up(denial):
    first = review((DAMAGE, "uncertain", "灭火器瓶体上部有灰尘和污渍，" + denial))
    _, public, audit, _ = run(first, [dict(label=DAMAGE, state="supported", kind="visual",
                                         bbox=[100, 100, 900, 900], text="瓶体表面有明显锈迹和破损")])
    assert audit["followUp"]["conflicts"] == [DAMAGE]
    assert not audit["labels"] and "明显锈迹" not in public
    assert "无法判断" in public and "瓶体" in public and "压力表" not in public


def test_not_applicable_requires_anchored_complete_view_and_no_contradiction():
    first = review((BEND, "not_applicable", "箱内全景无遮挡，未安装软管卷盘"),
                   (GUN, "refuted", "箱内左侧可见水枪本体"))
    audit = validate_evidence(first, [BEND, GUN], {})
    assert audit["notApplicable"] == [BEND] and not audit["uncertain"]
    public = render_evidence(audit, "内部组件")[1]
    assert "未识别出消防安全隐患" in public and "合格" not in public and "弯折" not in public
    reel = {"className": "室内消火栓/消防软管卷盘", "bboxNorm": BOX, "confidence": .8}
    assert validate_evidence(first, [BEND, GUN], {"detections": [reel]})["uncertain"] == [BEND]
    first["scope_complete"] = False
    assert validate_evidence(first, [BEND, GUN], {})["uncertain"] == [BEND]


@pytest.mark.parametrize("label,text", [(GUN, "箱内全景无遮挡，未安装水枪"),
                                        (BEND, "看不清卷盘"), (BEND, "箱内未见卷盘")])
def test_cannot_waive_required_or_unseen_parts(label, text):
    result = validate_evidence(review((label, "not_applicable", text)), [label], {})
    assert result["uncertain"] == [label] and result["verdict"] == "无法判断"


def test_no_rust_conclusion_from_dust_or_advertisement():
    first = review((DAMAGE, "uncertain", "灭火器瓶体表面有灰尘和污渍"), complete=False)
    _, public, audit, _ = run(first, [])
    assert "清洁" in public and "锈蚀" not in public and not audit["labels"]
    assert "合格" not in public and "未识别出" not in public


def test_clear_and_unclear_sign_must_not_be_confused():
    label = "水泵接合器现场标志缺失"
    first = review((label, "supported", "现场可见标志牌，文字模糊不可辨"))
    result = validate_evidence(first, [label], {})
    assert result["uncertain"] == [label]
    assert "缺失" not in render_evidence(result, "水泵接合器")[1]


def test_multiple_supported_hazards_keep_separate_evidence_and_actions():
    rust = "室内消火栓箱锈蚀"
    data = review((GUN, "supported", "水枪存放区域为空"), (rust, "supported", "箱底可见棕色锈斑"))
    audit = validate_evidence(data, [GUN, rust], {})
    _, report = render_evidence(audit, "内部组件")
    assert "2 项" in report and "室内消火栓系统" in report and "图片内容" in report
    assert "补齐" in report and "水枪" in report and "锈" in report and "请处理上述" not in report
    doc = parse_report_document(report)
    assert doc["verdict"] == "suspected" and render_report_document(doc) == report
    assert "水枪存放区域为空" in report and "箱底可见棕色锈斑" in report
    record = {"modelReportDocument": doc, "trace": {"stages": [{"evidenceReview": audit}]}}
    state = report_revision_state(record, [])
    display = state["effectiveReportDocument"]["screening"]
    first, second = display["findings"]
    assert display["facility"] == "室内消火栓系统"
    assert "水枪" in first["description"] and "补齐" in first["action"]
    assert "锈" in second["detail"] and "锈" in second["action"]
    assert "evidenceIds" not in first
    assert render_report_document(state["effectiveReportDocument"]) == report

    # 改法规不会打散逐项结果，改判或改正文后不能继续展示原来的判断和建议。
    law = dict(doc, regulations="人工录入的依据")
    assert report_revision_state(record, [{"document": law}])["effectiveReportDocument"]["screening"] == display
    for change in (dict(verdict="qualified"), dict(conclusion="人工复查。"), dict(recommendations="人工建议。")):
        changed = report_revision_state(record, [{"document": {**doc, **change}}])
        assert "screening" not in changed["effectiveReportDocument"]
        assert changed["modelReportDocument"]["screening"] == display


def test_no_finding_is_not_an_automatic_all_clear():
    for state, expected in [("refuted", "screened"), ("uncertain", "unknown")]:
        audit = validate_evidence(review((GUN, state, "箱内左侧可见水枪本体")), [GUN], {})
        doc = parse_report_document(render_evidence(audit, "内部组件")[1])
        record = {"response": render_report_document(doc), "trace": {"stages": [{"evidenceReview": audit}]}}
        displayed = report_revision_state(record, [])["modelReportDocument"]
        assert displayed["verdict"] == expected
        assert displayed["screening"]["findings"] == []
        assert ("未识别出消防安全隐患" in displayed["conclusion"]) == (state == "refuted")
        assert "screening" not in report_revision_state({"modelReportDocument": doc}, [])["modelReportDocument"]


def test_unsupported_blanket_normal_and_partial_negative():
    single = validate_evidence(review((DAMAGE, "refuted", "瓶体无明显破损")), [DAMAGE], {})
    assert single["uncertain"] == [DAMAGE]  # 未说明有无锈蚀
    first = review((DAMAGE, "refuted", "瓶体无明显破损或锈蚀"))
    assert validate_evidence(first, [DAMAGE], {})["verdict"] == "合规"
    assert validate_evidence(first, [DAMAGE, GUN], {})["verdict"] == "无法判断"


def test_rejected_negative_cannot_become_an_alarm():
    for label, text in [(BEND, "卷盘供水软管无明显压扁或死折"),
                        ("室内消火栓消防接口缺失", "红色消防接口位于箱体中部偏下，端口无遮挡")]:
        assert validate_evidence(review((label, "refuted", text)), [label], {})["verdict"] == "合规"
        assert not validate_evidence(review((label, "supported", text)), [label], {})["labels"]


def test_lost_presence_reference_requires_two_independent_matching_sources():
    gun = {"className": "室内消火栓/消防水枪", "confidence": .90, "bboxNorm": [.14, .49, .2, .79]}
    data = review((GUN, "refuted", "箱内左侧壁挂有灰色消防水枪，枪体完整"))
    data["observations"][0]["bbox"] = gun["bboxNorm"]
    data["checks"][0]["evidence_ids"] = ["wrong"]
    result = validate_evidence(data, [GUN], {"detections": [gun]})
    assert result["checks"][0]["state"] == "refuted"
    assert result["checks"][0]["evidence_ids"] == ["obs0"]
    assert result["relinked"] == [GUN]
    for bad in [{**gun, "confidence": .39}, {**gun, "bboxNorm": [.6, .2, .8, .5]}]:
        assert validate_evidence(data, [GUN], {"detections": [bad]})["uncertain"] == [GUN]
    for text in ["箱内左侧水枪支架可见", "箱内左侧疑似消防水枪", "支架空置，未见消防水枪"]:
        data["observations"][0]["text"] = text
        assert validate_evidence(data, [GUN], {"detections": [gun]})["uncertain"] == [GUN]


def test_guidance_covers_all_enabled_hazards():
    from backend.modules.inspection.check_plan import CHECKS
    from backend.modules.inspection.screening import GUIDANCE
    from backend.modules.inspection.visual_claims import INSTRUCTION
    assert set(GUIDANCE) == set(CHECKS) - {INSTRUCTION}


def test_denying_clutter_does_not_contradict_presence_or_create_a_defect():
    hose = "室内消火栓无消防水带"
    data = review((GUN, "refuted", "箱体左侧壁挂有灰色消防水枪，枪体完整，带支架固定"),
                  (hose, "refuted", "箱内可见白色织物水带盘卷悬挂，覆盖大部分箱体内部空间"))
    note = dict(id="other", text="箱内未见明显杂物堆放，水带、水枪、卷盘等设备有序存放",
                bbox=BOX, kind="visual")
    data["observations"].append(note)
    result = validate_evidence(data, [GUN, hose], {})
    assert not result["conflicts"] and result["verdict"] == "合规"
    assert not validate_evidence(review((GUN, "supported", note["text"])), [GUN], {})["labels"]


@pytest.mark.parametrize("label,text,expected", [
    (GUN, "左侧有灰色消防水枪，带喷嘴和支架", True),
    ("室内消火栓无消防水带", "箱内有折叠盘卷的浅色织物消防水带，覆盖栓体后方区域", True),
    (GUN, "左侧有灰色消防水枪支架", False),
    (GUN, "左侧有消防水枪，实际是图案", False),
    ("室内消火栓无消防水带", "箱内有织物消防水带接头", False),
])
def test_presence_with_preceding_attribute(label, text, expected):
    result = validate_evidence(review((label, "refuted", text)), [label], {})
    assert (result["verdict"] == "合规") == expected


def test_not_missing_is_not_missing_evidence():
    label = "室内消火栓消防接口缺失"
    data = review((label, "refuted", "栓体前端消防接口未缺失"))
    assert validate_evidence(data, [label], {})["verdict"] == "合规"


@pytest.mark.parametrize("first_damage,second_damage,expected", [
    (None, "瓶体上部有明显锈迹和凹陷，涂层剥落", False),
    ("瓶体顶部有锈斑", None, False),
    ("瓶体顶部有锈斑", "瓶体表面存在破洞", False),
    ("瓶体顶部有锈斑", "瓶体顶部有明显锈迹", True),
])
def test_dust_needs_consistent_same_defect(first_damage, second_damage, expected):
    first = review((DAMAGE, "supported" if first_damage else "uncertain",
                    first_damage or "瓶体表面可见明显积尘和污渍"))
    second = [] if not second_damage else [
        dict(label=DAMAGE, state="supported", text=second_damage, bbox=[100, 200, 870, 800], kind="visual")]
    _, public, result, _ = run(first, second)
    assert (DAMAGE in result["labels"]) is expected
    assert ("疑似隐患" in public) is expected
    if not expected:
        assert "凹陷" not in public and "明显锈迹" not in public


def test_partial_reports_show_only_checked_parts_and_never_overall_pass():
    body = review((GUN, "refuted", "箱体左侧消防水枪完整可见"), complete=False)
    audit = validate_evidence(body, [GUN, "室内消火栓栓口方向错误"], {})
    _, public = render_evidence(audit, "内部组件")
    assert "水枪在位" in public and "栓口" in public and "合格" not in public
    assert parse_report_document(public)["verdict"] == "partial"
    assert audit["verdict"] == "无法判断"
