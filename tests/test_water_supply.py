"""消防供水现场：按可见部位选项，不用常开牌、缺框或未读出的数值作证。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.modules.inspection.check_plan import build_check_plan
from backend.modules.inspection.evidence_gate import review_image_evidence, validate_evidence
from backend.modules.inspection.water_supply import (
    DAMAGE, MODE, VALVE, SEAL, DIAL, MISSING_GAUGE, LEAK, RUST, FLANGE, SUPPORT, FLOOD, BLOCKED,
    FLOW, MARK, FAULT, RULES, supply_regions,
)

BOX = [.2, .2, .5, .5]


def area(part, coords=BOX):
    return {"part": part, "bbox": coords}


def evidence(label, text, state, kind="visual", complete=False, part=None, box=BOX, context="onsite"):
    row = dict(id="a", text=text, bbox=box, kind=kind, readable=True, coverage_complete=complete)
    check = dict(label=label, evidence_ids=["a"], state=state, readable=True, coverage_complete=complete)
    data = dict(capture_context=context, scope_complete=True, observations=[row], checks=[check])
    return validate_evidence(data, [label], {"imageWidth": 2400, "imageHeight": 1800,
        "supplyRegions": [area(part)] if part else []})["checks"][0]["state"]


def plan(*parts):
    return {i["label"] for i in build_check_plan("water_supply", "消防供水设施",
                                                 {"supplyRegions": [area(p) for p in parts]})}


def test_pump_room_and_cabinet_have_different_checks():
    room = plan("水泵", "管道", "控制阀", "压力表", "法兰", "支吊架")
    assert {DAMAGE, VALVE, SEAL, DIAL, LEAK, RUST, FLANGE, SUPPORT, FLOW, MARK} <= room
    assert not room.intersection({MODE, FAULT, FLOOD, BLOCKED, MISSING_GAUGE})
    assert {MODE, FAULT} <= plan("控制柜")
    assert not plan("控制柜").intersection({VALVE, SEAL, DIAL, FLOOD})
    assert {FLOOD, BLOCKED} <= plan("地面通道")
    assert MISSING_GAUGE in plan("取压口")
    assert MODE not in plan()


def test_invalid_inventory_never_schedules_a_panel():
    assert supply_regions({"parts": [None, area("控制柜", [1, 2, 3, 4]), area("其它")]}) == []
    assert not supply_regions(None)
    assert len(supply_regions({"parts": [area("控制阀"), area("控制阀")]})) == 1


@pytest.mark.parametrize("text", ["右侧控制阀挂有常开牌", "控制阀常开，手柄横向",
                                    "阀门常开牌，阀位指示无法确认", "控制阀常开牌，未见阀位指示为关闭",
                                    "控制阀常开牌，阀位指示为全开或关闭", "控制阀常开牌，阀位指示为全开",
                                    "控制阀常开牌，手轮水平，阀位指示器为全开"])
def test_sign_is_not_position(text):
    for state in ("supported", "refuted"):
        assert evidence(VALVE, text, state, "reading", part="控制阀") == "uncertain"


@pytest.mark.parametrize(("label", "part", "text", "kind"), [
    (VALVE, "控制阀", "左侧控制阀常开牌，阀位指示器为全闭", "reading"),
    (SEAL, "控制阀", "左侧控制阀铅封断裂", "visual"),
    (DIAL, "压力表", "压力表表盘玻璃破裂", "visual"),
    (FLANGE, "法兰", "法兰右上侧螺栓断裂", "visual"),
    (LEAK, "管道", "管道接头有连续滴水", "visual"),
    (RUST, "水泵", "右侧泵体有明显锈斑", "visual"),
    (SUPPORT, "支吊架", "管道支吊架脱落", "visual"),
    (MARK, "控制阀", "阀门标牌破损", "visual"),
    (FLOW, "管道", "管道流向箭头破损", "visual"),
    (FLOOD, "地面通道", "泵房地面有明显积水", "visual"),
    (BLOCKED, "地面通道", "纸箱堵塞泵房通道", "visual"),
    (FAULT, "控制柜", "控制柜屏幕显示电源故障", "reading"),
    (MODE, "控制柜", "在用控制柜选择开关指向手动档", "reading"),
])
def test_grounded_supply_defects(label, part, text, kind):
    assert evidence(label, text, "supported", kind, part=part) == "supported"
    assert evidence(label, text, "supported", kind, part=part, box=[.75, .7, .9, .9]) == "uncertain"


@pytest.mark.parametrize(("label", "text"), [
    (DIAL, "压力表反光读数不清"), (DIAL, "压力表读数为0.2MPa，压力过低"),
    (LEAK, "水泵管道接头有旧水迹"), (RUST, "水泵有红漆脱落"),
    (SEAL, "控制阀局部未见铅封"), (FAULT, "控制柜有故障按钮"),
    (MODE, "控制柜有手动档和自动档文字"), (FLOOD, "地面反光"),
    (BLOCKED, "泵房通道无杂物堵塞"), (SUPPORT, "支架未见断裂或变形"),
    (LEAK, "管道无法看出渗漏"), (RUST, "水泵不确定是否有锈斑"),
    (FAULT, "控制柜显示无故障"), (SEAL, "控制阀无铅封断裂情况"),
])
def test_no_guesses_from_ambiguous_images(label, text):
    assert evidence(label, text, "supported", "reading", part=RULES[label].parts[0]) == "uncertain"


def test_no_localized_part_does_not_trigger_unrelated_checks():
    model = Mock()
    model.invoke.return_value = SimpleNamespace(content="{}", usage={})
    _, public, audit, _ = review_image_evidence(model, "image", "water_supply", "消防供水设施", "", {})
    assert "无法判断" in public and "控制柜" not in public
    assert audit["checkPlan"]["items"] == [] and not audit["labels"]
    assert model.invoke.call_count == 1


def test_coverage_and_position_are_required():
    assert evidence(MISSING_GAUGE, "泵出水取压口为空", "supported", "absence", True, "取压口") == "supported"
    assert evidence(MISSING_GAUGE, "泵出水取压口未安装压力表", "supported", "absence", True, "取压口") == "supported"
    assert evidence(MISSING_GAUGE, "泵出水备用取压口为空", "supported", "absence", True, "取压口") == "uncertain"
    assert evidence(MISSING_GAUGE, "泵出水取压口为空", "supported", "absence", False, "取压口") == "uncertain"
    assert evidence(VALVE, "控制阀常开牌，阀位指示器为全开", "refuted", "reading", part="控制阀") == "refuted"
    assert evidence(DAMAGE, "管道无明显裂纹或断裂", "refuted", part="管道") == "refuted"


def test_pipeline_uses_visible_parts_and_suppresses_irrelevant_capture_advice():
    model = Mock()
    inventory = {"parts": [area("水泵"), area("控制阀"), area("压力表")]}
    inspection = {"observations": [dict(id="o", bbox=BOX, text="水泵无明显裂纹或断裂", kind="visual")],
                  "checks": [dict(label=DAMAGE, state="refuted", evidence_ids=["o"])],
                  "capture_context": "onsite", "scope_complete": False}
    model.invoke.side_effect = [SimpleNamespace(content=json.dumps(d), usage={"total_tokens": 10})
                                for d in (inventory, inspection, {"items": []}, {"items": []})]
    _, public, audit, usage = review_image_evidence(model, "image", "water_supply", "消防供水设施", "", {})
    assert "部分可核验" in public and "水泵" in public and "阀" in public
    assert all(s not in public for s in ("控制柜", "显示屏", "模式开关", "符合", "合格"))
    assert MODE not in audit["followUp"]["requested"]
    assert usage["total_tokens"] == 40
