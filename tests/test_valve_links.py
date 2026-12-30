"""V15.6 关联读数：同图的部位、方向和告警不能互相借用。"""
import base64
import hashlib
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from backend.modules.history.report_revision import report_revision_state
from backend.modules.inspection import field_route as route
from backend.modules.inspection.evidence_gate import _conclude
from backend.modules.inspection.evidence_summary import render_evidence


PLAN = [{"label": route.MAIN}, {"label": route.BRANCH}]


@pytest.fixture(autouse=True)
def links(monkeypatch):
    monkeypatch.setenv("XF_V156_VALVE_EVIDENCE", "1")
    monkeypatch.delenv("XF_V156_MODEL_REPORT", raising=False)


def target(ref, name, box):
    return dict(id=ref, name=name, bbox=box)


def report(targets, readings):
    result = route.observations(targets, readings, PLAN)
    result["checkPlan"] = dict(branch=route.KEY, items=PLAN)
    _conclude(result, result["scopeComplete"])
    _, text = render_evidence(result, "湿式报警阀组")
    return result, text


def photo():
    buf = BytesIO()
    Image.new("RGB", (500, 500)).save(buf, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def reader(*replies):
    return SimpleNamespace(invoke=Mock(side_effect=[
        SimpleNamespace(content=json.dumps(row), usage={"total_tokens": 3}) for row in replies]))


def local_read(part, first, second):
    model = reader(dict(T1=first, T1_plate="不清"), second)
    targets = [target("T1", part, [.4, .4, .6, .6])]
    data, audit = route.read(model, photo(), targets, PLAN)
    assert audit["usage"]["total_tokens"] == 6
    return report(targets, data)


def test_single_open_keeps_evidence_without_clearing_other_valves():
    targets = [target("a", route.ROLES[1], [.5, .1, .7, .4])]
    review, text = report(targets, {"a": "管竖柄竖", "a_plate": "常开"})
    main, pipe = review["checks"]
    assert main["positionIds"] == ["a"] and not pipe["positionIds"]
    assert not review["labels"] and not review["scopeComplete"]
    assert "开启迹象" in text and "尚未全部核实" not in text
    scene, advice = text.split("三、整改建议")
    assert "未能定位进水口控制阀、报警管路控制阀" in advice
    assert "阀位未看清" not in scene and "出水口控制阀" not in advice


def test_unlocated_and_unread_are_not_the_same_check():
    targets = [target("a", route.ROLES[0], [.3, .4, .4, .6]),
               target("b", route.ROLES[1], [.2, .3, .5, .4]),
               target("c", "报警管路", [.6, .2, .8, .3])]
    review, text = report(targets, {"a": "非目标", "b": "可见", "c": "可见"})
    body, advice = text.split("三、整改建议")
    assert "报警管路" in body and "报警管路控制阀" not in body
    assert "出水口控制阀的阀位未看清" in body
    assert "进水口控制阀有候选位置，但未能确认对应的阀体" in body
    assert "未能定位报警管路控制阀" in advice and "未能定位进水口" not in text
    assert "请补拍出水口控制阀的阀柄" in advice
    assert not review["labels"] and not review["scopeComplete"]


def test_rejected_targets_leave_a_meaningful_body_not_a_missing_device():
    review, text = report([target("a", route.ROLES[2], [.3, .3, .4, .4])], {"a": "非目标"})
    body, advice = text.split("三、整改建议")
    assert "报警管路控制阀有候选位置" in body
    assert "未能定位进水口控制阀、出水口控制阀，" in advice
    assert "缺失" not in text and "阀位未看清" not in text
    assert "连接部位" in advice and not review["labels"]


def test_rejected_main_valves_keep_independent_branch_reading():
    targets = [target(str(i), role, [.2, .1+i*.2, .4, .2+i*.2]) for i, role in enumerate(route.ROLES)]
    review, text = report(targets, {"0": "非目标", "1": "非目标", "2": "管柄同向"})
    assert "进水口控制阀、出水口控制阀有候选位置" in text
    assert "未能定位" not in text and "报警管路控制阀的手柄" in text
    assert text.count("请补拍阀门与阀组的连接部位") == 1
    assert set(review["valvePositions"]) == {"2"} and not review["labels"]


@pytest.mark.parametrize("device", ["手轮", "齿轮箱"])
def test_unread_actuator_keeps_its_own_followup_once(device):
    targets = [dict(target(f"v{i}", route.ROLES[0], [x, .4, x+.1, .6]), group=i)
               for i, x in enumerate([.1, .45, .8], 1)]
    review, text = report(targets, {"v1": device, "v1_plate": "常开", "v2": "不清", "v3": "管柄同向"})
    scene, advice = text.split("三、整改建议")
    assert scene.count("第1组进水口控制阀") == 1 and f"可见{device}，未读到开度" in scene
    assert "第2组进水口控制阀" in scene and "第3组进水口控制阀" in scene
    assert "请现场核对第1组进水口控制阀的开度指示。" in advice
    assert "第2组进水口控制阀" in advice and "第3组进水口控制阀" not in advice
    assert set(review["valvePositions"]) == {"v3"} and not review["scopeComplete"]
    assert not review["labels"] and not review["spatialRisks"]


def test_only_unread_actuators_do_not_generate_a_second_missing_list():
    targets = [target(str(i), name, [.2, .1+i*.2, .4, .2+i*.2]) for i, name in enumerate(route.ROLES)]
    review, text = report(targets, {"0": "齿轮箱", "1": "手轮", "2": "手轮"})
    scene, advice = text.split("三、整改建议")
    assert all(scene.count(name) == 1 and name in advice for name in route.ROLES)
    assert "阀柄" not in advice and "开度指示" in advice
    assert "部分可核验" in scene and not review["valvePositions"]


def test_standard_report_uses_v155_screening_contract(monkeypatch):
    from backend.modules.inspection import evidence_summary

    original = evidence_summary.screening_result

    def legacy(review, scope, facts):
        return original(review, scope, facts)

    monkeypatch.setattr(evidence_summary, "screening_result", legacy)
    review, text = report([target("a", route.ROLES[2], [.1, .3, .4, .5])], {"a": "管柄横跨"})
    assert review["screening"]["suspectedLabels"] == [route.BRANCH]
    assert "疑似关闭" in text


def test_one_closed_has_its_own_reference():
    targets = [target("a", route.ROLES[0], [.4, .7, .6, .9]),
               target("b", route.ROLES[1], [.4, .1, .6, .3])]
    review, text = report(targets, {"a": "管竖柄竖", "b": "关位指示"})
    assert review["checks"][0]["evidence_ids"] == ["b"]
    assert review["checks"][0]["positionIds"] == ["a", "b"]
    assert review["labels"] == [route.MAIN]
    assert "开启迹象" in text and "关位指示" in text


@pytest.mark.parametrize("first,second,confirmed,suspect", [
    ("关位指示", dict(source="开度窗", position="关位指示"), True, None),
    ("关位指示", dict(source="不清", position="不清"), False, route.MAIN),
    ("关位指示", dict(source="刻度指针", position="开位指示"), False, "阀位读数冲突"),
    ("开位指示", dict(source="不清", position="开位指示"), False, None),
])
def test_indicator_is_not_a_handle(first, second, confirmed, suspect):
    review, _ = local_read(route.ROLES[0], first, second)
    assert bool(review["labels"]) == confirmed
    assert [c["label"] for c in review["spatialRisks"]] == ([suspect] if suspect else [])
    findings = review["screening"]["findings"]
    assert [i["level"] for i in findings] == (
        ["confirmed"] if confirmed else ["suspected"] if suspect else [])
    if not confirmed:
        assert review["valvePositions"].get("T1", {}).get("source") not in ("lever", "indicator")


def test_multiple_indicators_do_not_merge_or_borrow_other_groups():
    targets = [dict(target(f"V{i}", route.ROLES[2], [i*.2, .4, i*.2+.1, .6]), group=i)
               for i in range(1, 5)]
    review, text = report(targets, dict(V1="关位指示", V2="开位指示", V3="关位指示", V4="关位指示"))
    findings = review["screening"]["findings"]
    assert [i["evidenceIds"] for i in findings] == [["V1"], ["V3"], ["V4"]]
    assert all(i["level"] == "confirmed" for i in findings)
    assert text.count("可读到关位指示") == 3 and "疑似关闭" not in text
    assert "第2组报警管路控制阀可读到开位指示" in review["screening"]["scene"]
    for i, finding in zip((1, 3, 4), findings):
        assert f"第{i}组" in finding["description"] and f"第{i}组" in finding["action"]


def test_mixed_levels_survive_history_but_not_manual_rejudgement(tmp_path, monkeypatch):
    from backend.modules.history import inspection_history as history, report_revision
    monkeypatch.setattr(history, "INSPECTION_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(history, "INSPECTION_HISTORY_FILE", tmp_path / "history.jsonl")
    monkeypatch.setattr(report_revision, "read_report_revisions", lambda _: [])
    targets = [dict(target(f"V{i}", route.ROLES[2], [i*.2, .4, i*.2+.1, .6]), group=i)
               for i in range(1, 4)]
    review, text = report(targets, dict(V1="关位指示", V2="管柄横跨", V3="手轮"))
    trace = dict(stages=[dict(evidenceReview=review)])
    record = history.append_history({}, text, trace=trace)
    assert record["labels"] == record["suspectedLabels"] == [route.BRANCH]
    row, = history.read_history_records()
    doc = report_revision_state(row, [])["effectiveReportDocument"]
    assert doc == record["effectiveReportDocument"]
    items = doc["screening"]["findings"]
    assert [i["level"] for i in items] == ["confirmed", "suspected"]
    assert "第1组" in items[0]["description"] and "第2组" in items[1]["description"]
    assert "第3组报警管路控制阀可见手轮" in doc["screening"]["scene"]
    edited = dict(doc, verdict="qualified", conclusion="现场已复核。")
    state = report_revision_state(row, [dict(document=edited, action="correct")])
    assert "screening" not in state["effectiveReportDocument"]
    assert not state["labels"] and not state["suspectedLabels"]
    restored = report_revision_state(row, [dict(document=doc, action="restore")])
    assert restored["effectiveReportDocument"] == doc


@pytest.mark.parametrize("pose", ["管横柄竖", "管横柄横", "关位指示", "手轮", "不清"])
def test_pipe_does_not_spawn_or_clear_a_valve(pose):
    targets = [target("T1", "报警管路", [.4, .4, .6, .6])]
    review, text = report(targets, dict(T1=pose, T1_plate="常开"))
    assert not review["labels"] and not review["spatialRisks"]
    assert not review["checks"][1]["positionIds"]
    assert "开启迹象" not in text and "常开" not in text
    if pose in route.AXES:
        assert "管段" in text and "构件" in text


def test_pipe_is_not_asked_for_a_valve_position():
    targets = [target("T1", "报警管路", [.4, .4, .6, .6])]
    data, _ = route.read(reader(dict(T1="可见")), photo(), targets, PLAN)
    assert data == {"T1": "可见"}
    with pytest.raises(route.InvalidResponse):
        route.read(reader(dict(T1="管柄同向")), photo(), targets, PLAN)


@pytest.mark.parametrize("pose,expected", [("管横柄横", "阀位与挂牌不一致"),
                                          ("管横柄竖", route.BRANCH), ("手轮", None)])
def test_plate_cannot_reverse_or_create_a_position(pose, expected):
    review, _ = report([target("a", route.ROLES[2], [.4, .4, .5, .5])],
                       {"a": pose, "a_plate": "常闭"})
    assert [r["label"] for r in review["spatialRisks"]] == ([expected] if expected else [])
    assert not review["labels"]


def test_multigroup_and_disputed_roles():
    def row(name, box):
        return dict(className=(route.PREFIX + name).rstrip("/"), confidence=.91, bboxNorm=box)
    rows = [row("", [0, 0, .5, 1]), row("", [.55, 0, 1, 1]),
            row(route.CORE, [.18, .4, .4, .55]), row("压力开关", [.65, .2, .75, .33]),
            row(route.ROLES[0], [.2, .6, .4, .85]), row(route.ROLES[1], [.2, .6, .4, .85]),
            row(route.ROLES[2], [.05, .4, .15, .45])]
    selected = route.single_group(dict(detections=rows))
    assert [p["name"] for p in selected] == [route.CORE, route.ROLES[2]]
    assert all(p["partialGroup"] for p in selected)
    rows.append(row(route.CORE, [.65, .4, .75, .55]))
    grouped = route.single_group(dict(detections=rows))
    assert [p["group"] for p in grouped if p["name"] == route.ROLES[2]] == [1]
    assert len([p for p in grouped if p["name"] == route.CORE]) == 2
    assert not any(p["name"] in route.ROLES[:2] for p in grouped)
    rows.append(row("", [.09, .1, .99, .8]))
    assert not route.single_group(dict(detections=rows))


def test_window_changes_only_when_another_valve_enters():
    valves = [target("a", route.ROLES[0], [.1, .16, .3, .45]),
              target("b", route.ROLES[1], [.32, .35, .4, .55]),
              target("c", route.ROLES[2], [.8, .8, .9, .85])]
    views = route._position_views(valves)
    route._limit_neighbours(views, valves, (500, 500))
    x, y, r, b = views["a"]["window"]
    assert x <= 50 and y <= 80 and 150 <= r <= 180 and b >= 225
    assert "window" not in views["c"]


def test_partial_group_still_separates_small_neighbour_without_cutting_target():
    inlet = dict(target("a", route.ROLES[0], [.35, .36, .58, .64]), partialGroup=True)
    branch = dict(target("b", route.ROLES[2], [.30, .25, .39, .29]), partialGroup=True)
    size = (200, 200)
    views = route._position_views([inlet, branch], size)
    left, top, right, bottom = views["a"]["window"]
    assert left <= 69 < right and top <= 54 < bottom
    route._limit_neighbours(views, [inlet, branch], size)
    x, y, r, b = views["a"]["window"]
    assert not (x <= 69 < r and y <= 54 < b)
    assert left <= x <= 70 and top <= y <= 72 and 116 <= r <= right and 128 <= b <= bottom
    alone = route._position_views([inlet], size)
    route._limit_neighbours(alone, [inlet], size)
    assert alone == route._position_views([inlet], size)


def test_neighbour_check_uses_sent_window_and_keeps_overlapping_actuator():
    branch = target("a", route.ROLES[2], [.4, .4, .6, .6])
    neighbour = target("b", route.ROLES[0], [.07, .07, .13, .13])
    overlap = target("c", route.ROLES[1], [.45, .45, .55, .55])
    views = {"a": dict(branch, window=[10, 10, 145, 145])}
    route._limit_neighbours(views, [branch, neighbour, overlap], (200, 200))
    x, y, r, b = views["a"]["window"]
    assert x > 20 or y > 20
    assert x <= 80 and y <= 80 and r == b == 145


def test_unobstructed_riser_keeps_original_context():
    targets = [target("inlet", route.ROLES[0], [.45, .65, .55, .85]),
               target("outlet", route.ROLES[1], [.45, .15, .55, .35])]
    views = route._position_views(targets, (500, 500))
    route._limit_neighbours(views, targets, (500, 500))
    assert views == route._position_views(targets)
    # 仅当通用扩边把另一只阀的中心纳入时才恢复分隔后的局部窗。
    targets.append(target("other", route.ROLES[2], [.61, .7, .65, .8]))
    views = route._position_views(targets, (500, 500))
    route._limit_neighbours(views, targets, (500, 500))
    assert "window" not in views["outlet"]
    assert 275 <= views["inlet"]["window"][2] < 315


def test_offset_wheel_stays_with_its_riser_not_neighbour():
    def row(name, box):
        return dict(className=(route.PREFIX + name).rstrip("/"), confidence=.91, bboxNorm=box)
    rows = [row("", [0, .2, .45, .6]), row("", [.55, .2, 1, .6]),
            row(route.CORE, [.2, .4, .3, .5]), row(route.CORE, [.7, .4, .8, .5]),
            row(route.ROLES[0], [.2, .55, .48, .72]), row(route.ROLES[0], [.6, .55, .8, .72]),
            row(route.ROLES[1], [.2, .1, .8, .35])]
    selected = route.single_group(dict(detections=rows))
    assert [p["group"] for p in selected if p["name"] == route.ROLES[0]] == [1, 2]
    assert not any(p["name"] == route.ROLES[1] for p in selected)


@pytest.mark.parametrize("pose,direction", [
    ("管柄同向", "open"), ("管柄横跨", "closed"), ("柄端朝镜头疑闭", "closed"),
    ("非目标", None), ("齿轮箱", None), ("手轮", None),
])
def test_nearby_valves_share_context_not_observations(pose, direction):
    targets = [target("a", route.ROLES[2], [.1, .16, .3, .45]),
               target("b", route.ROLES[1], [.34, .40, .38, .50]),
               target("bell", "水力警铃", [.7, .1, .85, .3])]
    row = dict(a=pose, a_plate="不清", b="可见", b_plate="不清", bell="可见")
    model = reader(row)
    data, audit = route.read(model, photo(), targets, PLAN)
    assert data == row and model.invoke.call_count == 1
    assert [c["id"] for c in audit["crops"]] == ["a", "b", "bell"]
    x, y, r, b = audit["crops"][0]["window"]
    assert x <= 50 and y <= 80 and 150 <= r <= 180 and b >= 225
    review, text = report(targets, data)
    assert not review["labels"] and "水力警铃" in text and "判断依据：" not in text
    assert review["checks"][1]["positionIds"] == (["a"] if direction else [])
    assert review["valvePositions"].get("a", {}).get("direction") == direction
    assert ("开启迹象" in text) == (direction == "open")
    assert [r["label"] for r in review["spatialRisks"]] == ([route.BRANCH] if direction == "closed" else [])


def test_crop_limit_preserves_every_instance_once():
    targets = [target(f"T{i}", route.ROLES[0], [i/10, .2, i/10+.05, .35]) for i in range(7)]
    targets.append(target("bell", "水力警铃", [.7, .1, .85, .3]))
    records = [{f"T{i}": "手轮", f"T{i}_plate": "不清"} for i in range(7)]
    first = {k: v for record in records[:6] for k, v in record.items()}
    model = reader(dict(first, bell="可见"), records[6])
    data, audit = route.read(model, photo(), targets, PLAN)
    assert model.invoke.call_count == 2 and audit["usage"]["total_tokens"] == 6
    assert data == dict(first, bell="可见", **records[6])
    assert [c["id"] for c in audit["crops"]] == [f"T{i}" for i in range(7)]


def test_scene_combines_matching_poses_but_keeps_each_reference():
    targets = [target(str(i), name, [.2, .1+i*.2, .4, .2+i*.2]) for i, name in enumerate(route.ROLES)]
    review, text = report(targets, {"0": "管柄同向", "1": "管柄同向", "2": "管柄同向", "2_plate": "常开"})
    assert "进水口控制阀、出水口控制阀的手柄" in text
    assert "报警管路控制阀的手柄" in text and review["fieldScene"].count("开启迹象") == 2
    assert set(review["valvePositions"]) == {"0", "1", "2"}
    assert "判断依据" not in text and review["screening"]["basis"]


def test_matching_directions_do_not_invent_length_or_reorder_evidence():
    names = [route.PIPES[0], route.ROLES[1], route.ROLES[0], route.ROLES[2]]
    targets = [target(str(i), name, [.2, .1+i*.2, .4, .2+i*.2]) for i, name in enumerate(names)]
    review, text = report(targets, {p["id"]: "管柄同向" for p in targets})
    assert "进水口控制阀、出水口控制阀、报警管路控制阀、管网蝶阀的手柄" in text
    assert "长柄" not in text + review["fieldBasis"]
    assert [p["id"] for p in review["observations"]] == ["0", "1", "2", "3"]
    assert review["checks"][0]["positionIds"] == ["1", "2"]
    assert review["checks"][1]["positionIds"] == ["3"]


@pytest.mark.parametrize("second, verdict", [("不清", "uncertain"), ("关位指示", "supported"),
                                            ("开位指示", "refuted")])
def test_independent_valves_with_the_same_name(second, verdict):
    targets = [dict(target(f"G{i}T1", route.ROLES[2], [x, .4, x+.1, .6]), group=i)
               for i, x in enumerate([.1, .7], 1)]
    review, text = report(targets, {"G1T1": "开位指示", "G2T1": second})
    assert review["checks"][1]["state"] == verdict
    if verdict == "supported":
        assert review["checks"][1]["evidence_ids"] == ["G2T1"]
    if verdict == "uncertain":
        advice = text.split("三、整改建议")[-1]
        assert "第2组报警管路控制阀" in advice and "第1组报警管路控制阀" not in advice


def test_groups_are_read_separately_and_all_calls_accounted_for(monkeypatch):
    def group(model, image, targets, plan):
        p, = targets
        return {p["id"]: "手轮"}, dict(crops=[{"id": p["id"]}], seconds=1, usage={"total_tokens": 8})
    monkeypatch.setattr(route, "_read_group", group)
    data, audit = route.read(None, None, [{"id": "G1T1", "group": 1}, {"id": "G2T1", "group": 2}], PLAN)
    assert data == {"G1T1": "手轮", "G2T1": "手轮"}
    assert audit["seconds"] == 2 and audit["usage"]["total_tokens"] == 16
    assert [c["id"] for c in audit["crops"]] == ["G1T1", "G2T1"]


def test_alarm_scene_keeps_the_risk_once_in_public_and_history():
    targets = [dict(target(f"G{i}T1", route.ROLES[2], [x, .4, x+.1, .6]), group=i)
               for i, x in enumerate([.1, .4, .7], 1)]
    review, text = report(targets, {"G1T1": "管柄横跨", "G2T1": "柄端朝镜头疑闭", "G3T1": "管柄同向"})
    findings = review["screening"]["findings"]
    assert len(findings) == 2 and review["screening"]["suspectedLabels"] == [route.BRANCH]
    assert not review["labels"] and text.count("的实际开度") == 2
    for i, item in enumerate(findings, 1):
        assert f"第{i}组报警管路控制阀" in item["action"]
    assert "长柄" not in text and "核实该处" not in text
    assert "朝向镜头" in text and "疑似关闭" in text and "开启迹象" in text
    assert all(not f["detail"] for f in findings)
    cards = review["screening"]["scene"] + "".join(f["description"] for f in findings)
    for i in range(1, 4):
        role = f"第{i}组报警管路控制阀"
        assert text.split("三、整改建议")[0].count(role) == cards.count(role) == 1
    assert [r["evidenceIds"] for r in findings] == [["G1T1"], ["G2T1"]]


def test_component_ownership_survives_public_report_and_history():
    targets = []
    readings = {}
    for i in range(1, 4):
        for name, value in [(route.CORE, "可见"), ("压力开关", "可见" if i > 1 else "不清"),
                            ("延迟器", "可见" if i == 3 else "非目标"),
                            (route.ROLES[2], "管柄横跨" if i == 1 else "手轮")]:
            key = f"G{i}T{len(targets)}"
            targets.append(dict(target(key, name, [.2*i, .3, .2*i+.1, .6]), group=i))
            readings[key] = value
    review, text = report(targets, readings)
    scene = review["screening"]["scene"]
    assert "各组均可见湿式报警阀；第2、3组可见压力开关；第3组可见延迟器" in scene
    assert text.count(scene) == 1 and "第1组报警管路控制阀" not in scene
    assert "压力开关" not in review["screening"]["findings"][0]["detail"]
    record = dict(response=text, trace=dict(stages=[dict(evidenceReview=review)]))
    doc = report_revision_state(record, [])["effectiveReportDocument"]
    assert doc["screening"]["scene"] == scene
    assert doc["screening"]["findings"][0]["description"].startswith("第1组报警管路控制阀")
    assert "第2组报警管路控制阀可见手轮" in scene and not review["labels"]
    edited = dict(doc, conclusion="现场情况已复核。")
    state = report_revision_state(record, [dict(document=edited, action="correct")])
    assert "screening" not in state["effectiveReportDocument"]
    assert state["modelReportDocument"]["screening"]["scene"] == scene


def test_open_plate_conflict_keeps_the_observation():
    targets = [target("T1", route.ROLES[0], [.1, .1, .4, .4])]
    review, text = report(targets, {"T1": "管柄同向", "T1_plate": "常闭"})
    assert text.count("常闭") == 1 and "手柄与接管" in text and "挂牌不一致" in text
    assert not review["labels"] and review["screening"]["suspectedLabels"] == ["阀位与挂牌不一致"]


@pytest.mark.parametrize("first, second, expected", [
    ("常开", "", "不清"), ("常开", "阀体铭牌", "不清"), ("常开", " 常开 ", "常开"),
    ("常开", "常闭", "挂牌读数冲突"), ("常闭", "常开", "挂牌读数冲突"),
    ("常闭", "常闭", "常闭"),
])
def test_plate_review_cannot_change_direction(first, second, expected):
    targets = [target("T1", route.ROLES[1], [.1, .1, .4, .4])]
    model = reader(dict(T1="管柄同向", T1_plate=first), dict(T1=second))
    data, audit = route.read(model, photo(), targets, PLAN)
    assert data == dict(T1="管柄同向", T1_plate=expected)
    assert audit["batches"][0]["firstRead"] == dict(T1="管柄同向", T1_plate=first)
    check, = audit["plateReviews"]
    assert check["first"] == {"T1": first} and check["raw"] == {"T1": second}
    assert audit["usage"]["total_tokens"] == 6
    review, text = report(targets, data)
    assert review["valvePositions"]["T1"]["direction"] == "open" and "开启迹象" in text
    assert ("挂牌文字两次读数不一致" in text) == (expected == "挂牌读数冲突")
    assert ("阀位与挂牌不一致" in text) == (expected == "常闭")
    assert bool(review["spatialRisks"]) == (expected == "常闭")


def test_first_read_keeps_group_and_branch_ids_before_review():
    parts = [dict(target("G1T1", route.CORE, [.2, .4, .4, .6]), group=1),
             dict(target("G1T2", route.ROLES[2], [.4, .45, .48, .5]), group=1),
             dict(target("G2T1", route.ROLES[0], [.7, .65, .9, .85]), group=2)]
    model = reader(dict(G1T1="可见"), dict(G1T2="管柄横跨", G1T2_plate="不清"),
                   dict(G2T1="手轮", G2T1_plate="常开"), dict(G2T1=""))
    data, audit = route._read_primary(model, photo(), parts, PLAN)
    batches = [batch for group in audit["groups"] for batch in group["batches"]]
    assert [b["ids"] for b in batches] == [["G1T1"], ["G1T2"], ["G2T1"]]
    assert [b["firstRead"] for b in batches] == [
        {"G1T1": "可见"}, {"G1T2": "管柄横跨", "G1T2_plate": "不清"},
        {"G2T1": "手轮", "G2T1_plate": "常开"}]
    assert data["G2T1_plate"] == "不清" and data["G1T2"] == "管柄横跨"
    assert model.invoke.call_count == 4 and "base64" not in json.dumps(audit)


def test_plate_conflict_neither_hides_branch_alarm_nor_borrows_another_plate():
    targets = [target("B", route.ROLES[2], [.1, .1, .4, .4]),
               target("A", route.ROLES[0], [.6, .1, .8, .3])]
    model = reader(dict(B="管柄横跨", B_plate="常开", A="手轮", A_plate="常开"),
                   dict(A="常开", B="常闭"))
    data, audit = route.read(model, photo(), targets, PLAN)
    prompt = model.invoke.call_args.args[0][0]["content"]
    assert [p.get("text", p["type"]) for p in prompt[:-1]] == ["B", "image_url", "A", "image_url"]
    assert audit["plateReviews"][0]["ids"] == ["B", "A"]
    review, text = report(targets, data)
    assert "报警管路控制阀挂牌文字两次读数不一致" in text and "疑似关闭" in text
    assert "手轮" in text and text.count("常开") == 1 and "常闭" not in text
    assert review["screening"]["suspectedLabels"] == [route.BRANCH]
    assert review["spatialRisks"][0]["evidenceIds"] == ["B"]


def test_unlocated_valve_does_not_request_a_plate_or_assign_it():
    model = reader(dict(V="非目标", V_plate="常开"))
    targets = [target("V", route.ROLES[0], [.1, .1, .4, .4])]
    data, audit = route.read(model, photo(), targets, PLAN)
    assert model.invoke.call_count == 1 and "plateReviews" not in audit
    assert "常开" not in report(targets, data)[1]


def test_plate_reply_for_unknown_instance_is_not_used():
    model = reader(dict(V="管柄同向", V_plate="常开"), dict(other="常开"))
    with pytest.raises(route.InvalidResponse):
        route.read(model, photo(), [target("V", route.ROLES[0], [.1, .1, .4, .4])], PLAN)


def part_hints(box, name="压力表", groups=((.1, .1, .9, .9),)):
    return dict(detections=[dict(className=route.PREFIX[:-1], bboxNorm=b, confidence=.91)
                            for b in groups],
                reviewCandidates=[dict(className=route.PREFIX+name, bboxNorm=box,
                                       confidence=.19, reviewOnly=True)])


@pytest.mark.parametrize("answer", ["压力表", "延迟器", "其他", "不清"])
def test_only_confirmed_attachment_is_visible_without_changing_valve(answer):
    targets = [target("B", route.CORE, [.45, .4, .55, .6]),
               target("V", route.ROLES[2], [.2, .44, .28, .5])]
    facts = {"B": "可见", "V": "管柄横跨"}
    original, _ = report(targets, facts)
    model = reader({"BP1": answer})
    call = dict(seconds=0., usage={})
    route.review_parts(model, photo(), part_hints([.72, .47, .79, .54]), targets, facts, call)
    assert call["partReviews"][0]["raw"] == {"BP1": answer}
    assert call["usage"]["total_tokens"] == 3
    identity, crop, _ = model.invoke.call_args.args[0][0]["content"]
    assert identity["text"] == "BP1" and crop["type"] == "image_url"
    review, text = report(targets, facts)
    assert ("压力表" in text) == (answer == "压力表")
    assert "完整齐全" not in text and "压力正常" not in text
    assert review["valvePositions"] == original["valvePositions"]
    assert review["spatialRisks"] == original["spatialRisks"]
    assert review["checks"] == original["checks"]


def test_second_group_has_its_own_accessory():
    parts = [dict(target("G1T1", route.CORE, [.2, .3, .35, .45]), group=1),
             dict(target("G2T1", route.CORE, [.7, .3, .85, .45]), group=2),
             dict(target("G1T2", "压力表", [.25, .6, .35, .7]), group=1)]
    boxes = [[.1, .1, .6, .8], [.4, .1, .9, .8]]
    def check(box, name="压力表"):
        return route._missing_part_views(part_hints(box, name, boxes), parts, {p["id"]: "可见" for p in parts})
    assert not check([.46, .4, .54, .5])
    assert not check([.25, .54, .35, .61])
    assert not check(parts[1]["bbox"])
    assert not check([.65, .54, .75, .61], route.ROLES[2])
    p, = check([.65, .54, .75, .61])
    assert p["group"] == 2 and p["reviewOnly"] and p["name"] == "压力表"


@pytest.mark.parametrize("initial", ["不清", "非目标"])
@pytest.mark.parametrize("answer", ["压力开关", "压力表", "不清", "其他"])
def test_unresolved_accessory_reuses_original_instance(initial, answer):
    targets = [target("B", route.CORE, [.42, .35, .6, .55]),
               target("V", route.ROLES[2], [.51, .58, .56, .62]),
               target("S", "压力开关", [.23, .23, .32, .33])]
    facts = {"B": "可见", "V": "管柄横跨", "S": initial}
    before, _ = report(targets, facts.copy())
    call = dict(seconds=0., usage={})
    model = reader({"S": answer})
    route.review_parts(model, photo(), part_hints([.2, .21, .34, .32], "压力开关"), targets, facts, call)
    assert [p["id"] for p in targets] == ["B", "V", "S"]
    audit, = call["partReviews"]
    assert audit["first"] == {"S": initial} and audit["raw"] == {"S": answer}
    identity, crop, prompt = model.invoke.call_args.args[0][0]["content"]
    assert identity["text"] == "S" and crop["type"] == "image_url"
    assert "非目标" not in prompt["text"] and "bbox" not in prompt["text"]
    assert facts["S"] == ("可见" if answer == "压力开关" else initial)
    after, text = report(targets, facts)
    assert ("压力开关" in text) == (answer == "压力开关")
    assert "模块" not in text and "压力表" not in text
    for key in ("checks", "valvePositions", "spatialRisks"):
        assert before[key] == after[key]


def test_unresolved_parts_are_not_borrowed_across_groups():
    boxes = [[.1, .1, .6, .8], [.4, .1, .9, .8]]
    parts = [dict(target("B1", route.CORE, [.2, .3, .35, .45]), group=1),
             dict(target("B2", route.CORE, [.7, .3, .85, .45]), group=2),
             dict(target("A", "压力开关", [.2, .2, .3, .27]), group=1),
             dict(target("C", "压力开关", [.72, .2, .83, .27]), group=2),
             dict(target("D", "延迟器", [.43, .38, .54, .52]), group=1),
             dict(target("F", "压力表", [.68, .54, .73, .61]), group=1)]
    facts = dict(B1="可见", B2="可见", A="模块亮灯", C="非目标", D="不清", F="不清")
    det = part_hints([.25, .5, .28, .53], "压力开关", boxes)
    assert route._missing_part_views(det, parts, facts) == [parts[3]]
    facts["C"] = "可见"
    model = reader()
    route.review_parts(model, photo(), det, parts, facts, {})
    model.invoke.assert_not_called()


def test_review_cannot_override_valve_or_primary_without_matching_id():
    parts = [target("B", route.CORE, [.45, .4, .55, .6]),
             target("V", route.ROLES[2], [.3, .5, .4, .6]),
             target("S", "压力开关", [.25, .2, .31, .27])]
    facts = dict(B="可见", V="不清", S="非目标")
    det = part_hints([.19, .42, .22, .47], route.ROLES[1])
    with pytest.raises(route.InvalidResponse):
        route.review_parts(reader({"V": "压力开关"}), photo(), det, parts, facts, dict(seconds=0., usage={}))
    assert facts == dict(B="可见", V="不清", S="非目标") and len(parts) == 3


@pytest.fixture
def references(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "ARTIFACT_ROOT", tmp_path)
    monkeypatch.setenv("XF_V15_FIELD_ROUTE", "1")
    root = tmp_path / "valve_parts"
    root.mkdir()
    manifest = {}
    for n, name in enumerate(route.PARTS[1:]):
        buf = BytesIO()
        Image.new("RGB", (30, 20), (40*n, 0, 0)).save(buf, format="JPEG")
        data = buf.getvalue()
        manifest[name] = hashlib.sha256(data).hexdigest()
        (root / (name + ".jpg")).write_bytes(data)
    (root / "index.json").write_text(json.dumps(manifest))
    return root, manifest


def part_model(*replies):
    model = reader(*replies)
    model.settings = SimpleNamespace(local_review=True)
    model.model = "Qwen4-35B-A3B"
    model.base_url = "http://127.0.0.1:19300/v1"
    return model


def test_references_are_separate_from_observed_evidence(references):
    _, manifest = references
    parts = [target("B", route.CORE, [.35, .34, .52, .55]),
             target("P", "压力开关", [.16, .22, .2, .31]),
             target("G", "压力表", [.35, .16, .41, .27]),
             target("D", "延迟器", [.7, .21, .78, .56])]
    facts = dict(B="可见", P="非目标", G="不清", D="不清")
    det = part_hints([.16, .22, .2, .31], "压力开关")
    model = part_model(dict(P="压力开关", G="其他"), dict(D="不清"))
    trace = dict(seconds=0., usage={})
    route.review_parts(model, photo(), det, parts, facts, trace)
    for call, ids in zip(model.invoke.call_args_list, [["P", "G"], ["D"]], strict=True):
        content = call.args[0][0]["content"]
        assert sum(c["type"] == "image_url" for c in content) == 4 + len(ids)
        assert [c["text"] for c in content[9:-1:2]] == ids
        assert list(call.kwargs["response_format"]["json_schema"]["schema"]["properties"]) == ids
    assert trace["partReferences"] == manifest
    assert "base64" not in json.dumps(trace) and trace["usage"]["total_tokens"] == 6
    assert facts == dict(B="可见", P="可见", G="不清", D="不清")
    _, text = report(parts, facts)
    assert "压力开关" in text
    assert all(s not in text for s in ("参照", "延迟器", "压力表", "水力警铃"))


def test_reference_material_stays_local_and_verified(references, monkeypatch):
    root, _ = references
    model = part_model()
    (root / "压力开关.jpg").write_bytes((root / "水力警铃.jpg").read_bytes())
    with pytest.raises(route.ComponentError, match="校验失败"):
        route._part_references(model)
    model.base_url = "https://localhost.example.org/v1"
    assert route._part_references(model) == ([], {})
    model.base_url = "http://localhost:19300/v1"
    monkeypatch.setenv("XF_V156_VALVE_EVIDENCE", "0")
    assert route._part_references(model) == ([], {})
    monkeypatch.setenv("XF_V156_VALVE_EVIDENCE", "1")
    model.settings.local_review = False
    assert route._part_references(model) == ([], {})


def test_visual_report_names_kinds_once_without_removing_evidence():
    parts = [target("A", "压力表", [.1, .3, .22, .4]), target("B", "压力表", [.7, .3, .8, .4]),
             target("C", route.CORE, [.4, .3, .5, .5])]
    review, text = report(parts, dict(A="可见", B="可见", C="可见"))
    assert "图中可见湿式报警阀、压力表。" in text
    assert [o["id"] for o in review["observations"]] == ["A", "B", "C"]


def local_object(bbox):
    return dict(boxes=[bbox])


def test_close_up_recovers_same_valve_without_copying_adjacent_or_plate():
    a = target("A", "管网蝶阀", [.50, .25, .78, .66])
    b = target("B", route.ROLES[0], [.12, .22, .45, .79])
    facts = {"A": "可见", "A_plate": "挂牌读数冲突", "B": "手轮"}
    trace = dict(seconds=0., usage={}, crops=[dict(id="A", window=[100, 50, 500, 450]),
                                             dict(id="B", window=[0, 0, 350, 500])])
    trace["batches"] = [dict(ids=["A", "B"])]
    model = reader(dict(A="管柄横跨", A_plate="常开"))
    route.review_neighbours(model, photo(), {}, [a, b], facts, trace)
    assert facts == {"A": "管柄横跨", "A_plate": "挂牌读数冲突", "B": "手轮"}
    audit, = trace["actuatorReviews"]
    assert audit["accepted"] == "管柄横跨" and audit["first"] == "可见"
    assert audit["crops"] == [trace["crops"][0]]
    assert list(audit["raw"]) == ["A", "A_plate"]
    assert "base64" not in json.dumps(trace)
    review, body = report([a, b], facts)
    assert review["valvePositions"] == {"A": dict(role="管网蝶阀", source="lever", direction="closed")}
    assert "疑似" in body and "挂牌文字" in body
    assert "开位指示" not in body
    assert model.invoke.call_count == 1


@pytest.mark.parametrize("box", [[], None, [-1, 0, 100, 200], [500, 500, 400, 600],
                                  [500, 100, 1001, 300], [0, False, 600, 500]])
def test_local_read_requires_one_owner_and_valid_coordinates(box):
    assert route.valve_localization.original_box(box, [0, 0, 300, 400], (500, 500)) is None


def test_shared_actuator_or_single_read_is_not_retried():
    a = target("A", route.ROLES[2], [.50, .2, .56, .66])
    b = target("B", route.ROLES[0], [.10, .2, .6, .79])
    facts = {"A": "可见", "B": "管柄同向"}
    trace = dict(seconds=0., usage={}, crops=[dict(id="A", window=[0, 0, 500, 500])])
    trace["batches"] = [dict(ids=["A", "B"])]
    model = reader()
    route.review_neighbours(model, photo(), {}, [a, b], facts, trace)
    assert facts == {"A": "可见", "B": "管柄同向"}
    trace["batches"] = [dict(ids=["A"])]
    route.review_neighbours(model, photo(), {}, [a], facts, trace)
    model.invoke.assert_not_called()


def test_local_accessory_uses_new_instance_and_never_guesses_valve_position():
    parts = [target("B", route.CORE, [.18, .36, .32, .65]),
             target("V", route.ROLES[1], [.12, .13, .35, .25])]
    facts = dict(B="可见", V="手轮")
    det = part_hints([.60, .3, .7, .4])
    before, _ = report(parts, facts.copy())
    model = reader({"BP1": "其他"}, local_object([400, 720, 600, 920]), dict(BP1N1="压力表"))
    trace = dict(seconds=0., usage={})
    route.review_parts(model, photo(), det, parts, facts, trace)
    route.review_neighbours(model, photo(), det, parts, facts, trace)
    new = parts[-1]
    assert new["id"] == "BP1N1" and new["source"] == "local_object" and "confidence" not in new
    assert new["bbox"] == pytest.approx([.60, .46, .70, .56])
    assert "BP1" not in facts and facts["BP1N1"] == "可见"
    assert trace["usage"]["total_tokens"] == 9
    assert "720" not in model.invoke.call_args.args[0][0]["content"][-1]["text"]
    assert trace["identifiedParts"][0]["raw"] == {"BP1N1": "压力表"}
    review, text = report(parts, facts)
    assert "压力表" in text and "压力正常" not in text
    assert review["observations"][-1]["bbox"] == new["bbox"]
    assert before["valvePositions"] == review["valvePositions"]
    assert before["checks"] == review["checks"]
    historical = report_revision_state(dict(response=text, trace=dict(stages=[dict(evidenceReview=review)])), [])
    assert "压力表" in historical["effectiveReportDocument"]["conclusion"]


@pytest.mark.parametrize("box", [[400, 400, 600, 600], [780, 400, 960, 600], [850, 400, 1000, 600]])
def test_other_group_and_disputed_accessory_do_not_fill_gap(box):
    parts = [dict(target("B", route.CORE, [.10, .3, .22, .7]), group=1),
             dict(target("D", route.CORE, [.75, .4, .9, .8]), group=2)]
    facts = dict(B="可见", D="可见")
    det = part_hints([.35, .3, .45, .4], groups=[[.05, .1, .56, .95], [.51, .1, .99, .95]])
    model = reader({"BP1": "其他"}, local_object(box))
    trace = dict(seconds=0., usage={})
    route.review_parts(model, photo(), det, parts, facts, trace)
    route.review_neighbours(model, photo(), det, parts, facts, trace)
    assert len(parts) == 2 and not trace["locationReviews"][0]["proposals"]


def test_confirmed_parts_and_valves_are_not_reasked():
    parts = [target("B", route.CORE, [.18, .36, .32, .65]),
             target("V", route.ROLES[1], [.12, .13, .35, .25])]
    facts = dict(B="可见", V="管柄同向")
    det = part_hints([.60, .3, .7, .4])
    trace = dict(seconds=0., usage={}, crops=[dict(id="V", window=[0, 0, 500, 500])])
    model = reader({"BP1": "压力表"})
    route.review_parts(model, photo(), det, parts, facts, trace)
    route.review_neighbours(model, photo(), det, parts, facts, trace)
    assert model.invoke.call_count == 1 and "locationReviews" not in trace


@pytest.mark.parametrize("value", ["手轮", "齿轮箱", "非目标", "不清", "关位指示"])
def test_isolated_read_cannot_bypass_indicator_or_assign_a_neighbour(value):
    parts = [target("V", route.ROLES[2], [.6, .3, .7, .5])]
    facts = dict(V="可见", V_plate="不清")
    trace = dict(seconds=0., usage={}, crops=[dict(id="V", window=[250, 50, 445, 330])],
                 groups=[dict(batches=[dict(ids=["V", "A"])])])
    model = reader(dict(V=value, V_plate="不清"), dict(source="不清", position="不清"))
    route.review_neighbours(model, photo(), {}, parts, facts, trace)
    assert facts["V"] == {"非目标": "可见", "不清": "可见", "关位指示": "疑似关闭"}.get(value, value)
    assert model.invoke.call_count == (2 if value == "关位指示" else 1)
    assert not report(parts, facts)[0]["labels"]


@pytest.mark.parametrize("reading", ["其他", "不清", "延迟器"])
def test_new_object_has_independent_identity(reading):
    parts = [target("B", route.CORE, [.18, .36, .32, .65])]
    facts = dict(B="可见")
    det = part_hints([.60, .3, .7, .4])
    trace = dict(seconds=0., usage={})
    model = reader({"BP1": "其他"}, local_object([400, 720, 600, 920]), {"BP1N1": reading})
    route.review_parts(model, photo(), det, parts, facts, trace)
    route.review_neighbours(model, photo(), det, parts, facts, trace)
    assert all(p["name"] != "压力表" for p in parts)
    assert ("BP1N1" in facts) == (reading == "延迟器")


def test_neighbourhood_can_return_distinct_instances_and_repeated_boxes():
    parts = [target("B", route.CORE, [.18, .36, .32, .65])]
    facts = dict(B="可见")
    det = part_hints([.60, .3, .7, .4])
    trace = dict(seconds=0., usage={})
    boxes = [[400, 400, 600, 600], [400, 720, 600, 920], [401, 722, 602, 919],
             [400, 100, 600, 300], [], [50, 0, 1200, 500]]
    model = reader({"BP1": "其他"}, dict(boxes=boxes), {"BP1N1": "压力表", "BP1N2": "压力表"})
    route.review_parts(model, photo(), det, parts, facts, trace)
    route.review_neighbours(model, photo(), det, parts, facts, trace)
    assert [p["id"] for p in parts] == ["B", "BP1N1", "BP1N2"]
    assert parts[1]["bbox"] != parts[2]["bbox"]
    assert trace["locationReviews"][0]["raw"]["boxes"] == boxes
    assert len(trace["locationReviews"][0]["proposals"]) == 2
    result, text = report(parts, facts)
    assert len(result["observations"]) == 3 and text.count("压力表") == 1


def test_no_box_means_no_new_object_not_a_negative_verdict():
    parts = [target("B", route.CORE, [.18, .36, .32, .65])]
    facts = dict(B="可见")
    det = part_hints([.60, .3, .7, .4])
    trace = dict(seconds=0., usage={})
    model = reader({"BP1": "其他"}, dict(boxes=[]))
    route.review_parts(model, photo(), det, parts, facts, trace)
    route.review_neighbours(model, photo(), det, parts, facts, trace)
    assert facts == {"B": "可见"} and model.invoke.call_count == 2
    assert not report(parts, facts)[0]["scopeComplete"]


def test_neighbour_pairs_keep_reference_budget_and_instance_ids(monkeypatch):
    parts = [target("B", route.CORE, [.18, .36, .32, .65])]
    facts = dict(B="可见")
    det = part_hints([.60, .3, .7, .4])
    trace = dict(seconds=0., usage={})
    refs = [dict(type="image_url", image_url=dict(url=photo())) for _ in range(4)]
    monkeypatch.setattr(route, "_part_references", lambda _: (refs, dict.fromkeys("abcd")))
    model = reader({"BP1": "其他"}, dict(boxes=[[400, 720, 600, 920], [400, 100, 600, 300]]),
                   {"BP1N1": "压力表"}, {"BP1N2": "延迟器"})
    route.review_parts(model, photo(), det, parts, facts, trace)
    route.review_neighbours(model, photo(), det, parts, facts, trace)
    assert [p["name"] for p in parts[1:]] == ["压力表", "延迟器"]
    for call, log, part in zip(model.invoke.call_args_list[2:], trace["identifiedParts"], parts[1:], strict=True):
        content = call.args[0][0]["content"]
        assert sum(i["type"] == "image_url" for i in content) == 6
        assert [i["text"].split()[0] for i in content if i["type"] == "text"][:2] == [part["id"]] * 2
        crop, = log["crops"]
        assert crop["id"] == part["id"] and crop["detail"] != crop["window"]
        assert set(log["raw"]) == {part["id"]}
