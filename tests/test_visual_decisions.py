"""按真实复核措辞回归，不能用放宽规则掩盖缺失、否定句或读数不清。"""
import pytest

from backend.modules.inspection.evidence_gate import validate_evidence, render_evidence
from scripts.yolo_infer import fuse_views

ACCESS = "水泵接合器操作区域被遮挡"
PASSAGE = "疏散通道被占用堵塞"
PANEL = "报警设备面板明确显示停用"
DOOR = "防火门门扇或门框可见破损"
PRESSURE = "灭火器压力指示异常"
MANUAL = "室内消火栓箱操作说明缺失或不清晰"
SIGN = "室内消火栓箱门标识模糊"
COVER = "点型探测器防尘罩未摘除"
MOUNT = "吸顶型探测器脱离安装面"
SPRAY = "洒水喷头被涂覆或包裹"


def assess(rows, *, complete=True, context="onsite", box=None, **extra):
    obs, checks, labels = [], [], []
    for i, (label, state, text, kind) in enumerate(rows):
        key = str(i)
        labels.append(label)
        obs.append(dict(id=key, kind=kind, text=text, bbox=box or [.1, .1, .9, .9],
                        readable=kind == "reading", coverage_complete=kind == "absence"))
        checks.append(dict(label=label, state=state, evidence_ids=[key],
                           readable=kind == "reading", coverage_complete=kind == "absence"))
    return validate_evidence(dict(checks=checks, observations=obs, scope_complete=complete,
                                  capture_context=context, **extra), labels,
                             {"imageWidth": 800, "imageHeight": 600})


@pytest.mark.parametrize("label,state,text,kind,expected", [
    ("室内消火栓箱门缺失", "refuted", "箱门开启", "visual", "合规"),
    ("室内消火栓箱门缺失", "refuted", "箱体右侧门板部分开启", "visual", "合规"),
    ("室内消火栓箱门缺失", "refuted", "箱体可见但箱门未安装", "visual", "无法判断"),
    ("室内消火栓箱锈蚀", "refuted", "箱体未见明显锈蚀", "visual", "合规"),
    ("室内消火栓箱锈蚀", "refuted", "箱体未见明显锈蚀，门框有锈迹", "visual", "无法判断"),
    ("室内消火栓无消防水枪", "refuted", "消防水枪为灰色，固定于箱体左侧壁", "visual", "合规"),
    ("室内消火栓无消防水带", "refuted", "消防水带为米白色，折叠悬挂于箱内", "visual", "合规"),
    ("室内消火栓无消防水带", "refuted", "箱内可见水带支架", "visual", "无法判断"),
    ("室内消火栓无消防水枪", "refuted", "水枪挂架固定在左侧壁", "visual", "无法判断"),
    ("室内消火栓无消防水枪", "refuted", "消防水枪位于箱体左侧，固定于支架", "visual", "合规"),
    ("室内消火栓无消防水枪", "refuted", "水枪固定架位于箱内，支架完整", "visual", "无法判断"),
    ("灭火器被遮挡或取用受限", "refuted", "灭火器未被遮挡，可正常取用", "visual", "无法判断"),
    ("灭火器瓶体明显破损或锈蚀", "refuted", "瓶体表面有灰尘，未见明显破损或锈蚀", "visual", "合规"),
    ("报警管路阀门关闭", "supported", "报警管路手轮垂直，处于关闭状态", "visual", "无法判断"),
    ("进出口控制阀关闭", "refuted", "进口阀阀位指示为全开", "reading", "合规"),
    (ACCESS, "refuted", "底部周围为铺砖地面，无车辆、箱柜或固定障碍物遮挡操作区域", "visual", "合规"),
    (PASSAGE, "supported", "走廊地面纸箱占据通行空间", "visual", "不合规"),
    (PASSAGE, "refuted", "通道内无可见障碍物或堆放物", "visual", "合规"),
    (PASSAGE, "supported", "通道内无可见障碍物或堆放物", "visual", "无法判断"),
    (PASSAGE, "refuted", "通道前段畅通，但后面纸箱堵塞通道", "visual", "无法判断"),
    (PASSAGE, "refuted", "通道尽头门体关闭，门前后无物品阻挡", "visual", "无法判断"),
    (PASSAGE, "refuted", "通道尽头局部无遮挡", "visual", "无法判断"),
    (PANEL, "refuted", "控制器显示屏显示‘系统正常’", "reading", "合规"),
    (PANEL, "refuted", "控制器显示屏亮起", "reading", "无法判断"),
    (PANEL, "supported", "显示屏右侧有‘停用’按钮", "reading", "无法判断"),
    (COVER, "refuted", "探测器表面无明显覆盖物或防尘罩，格栅结构完整暴露", "visual", "合规"),
    (MOUNT, "refuted", "探测器底座侧边与顶面贴合，无明显松动或脱离迹象", "visual", "合规"),
    (MOUNT, "refuted", "探测器在顶面，正面看去像是紧贴天花板", "visual", "无法判断"),
    (COVER, "refuted", "探测器外壳格栅覆盖进烟孔，未见防尘罩被摘除", "visual", "无法判断"),
    (SPRAY, "refuted", "喷头的部分支架裸露，无明显涂覆或包裹", "visual", "无法判断"),
    (PRESSURE, "refuted", "表盘指针位于绿色区与黄色区交界", "reading", "无法判断"),
    (PRESSURE, "refuted", "表盘指针尖端在约11点钟方向，指向绿色区域", "reading", "合规"),
    (SPRAY, "refuted", "喷头感温元件清晰可见，无涂覆或包裹", "visual", "合规"),
    (SPRAY, "supported", "喷头感温元件清晰可见，无涂覆或包裹", "visual", "无法判断"),
    (DOOR, "supported", "左侧门扇表面贴有白色纸张，纸张边缘有破损", "visual", "无法判断"),
    (DOOR, "supported", "门框上方墙体有破损，露出内部结构", "visual", "无法判断"),
    (DOOR, "supported", "防火门门扇下沿有明显破洞", "visual", "不合规"),
    (PRESSURE, "supported", "压力表盘显示红黄绿色区域，指针位置不清楚", "reading", "无法判断"),
    (PRESSURE, "supported", "压力表指针位于绿色区域", "reading", "无法判断"),
    (PRESSURE, "supported", "压力表指针指向红色区域", "reading", "不合规"),
    ("消防软管卷盘供水管道折弯严重", "supported", "供水软管自然弯曲，未见压扁或折痕", "visual", "无法判断"),
    ("室内消火栓箱体或箱门被物品遮挡", "supported", "箱门贴有胶带，部分遮挡箱门表面", "visual", "无法判断"),
    ("室内消火栓无消防水带", "supported", "水带完整可见", "absence", "无法判断"),
])
def test_claim_polarity(label, state, text, kind, expected):
    assert assess([(label, state, text, kind)])["verdict"] == expected


def test_optional_manual_alone_neither_passes_nor_fails():
    row = (MANUAL, "supported", "完整箱门未见操作说明", "absence")
    assert assess([row])["verdict"] == "无法判断"
    result = assess([(SIGN, "refuted", "箱门中文标识清晰可辨", "reading"), row])
    assert result["verdict"] == "合规" and not result["labels"]
    assert "操作说明" in render_evidence(result, "箱体外观")[1].split("三、整改建议")[1]


def test_partial_view_not_a_blanket_pass():
    assert assess([(PASSAGE, "refuted", "通道畅通", "visual")], complete=False)["verdict"] == "无法判断"
    assert assess([(PANEL, "refuted", "面板显示系统正常", "reading")], complete=False)["verdict"] == "合规"
    assert assess([(PANEL, "refuted", "面板显示系统正常", "reading")], context="product")["verdict"] == "无法判断"


def test_supported_units_and_mixed_coordinates():
    rows = [(PASSAGE, "supported", "走廊被木箱堵塞", "visual")]
    assert assess(rows, box=[300, 200, 600, 800], bbox_format="norm1000")["verdict"] == "不合规"
    assert assess(rows, box=[.3, 200, 600, 800], bbox_format="norm1000")["verdict"] == "无法判断"


def test_mirror_consensus_no_duplicate_votes_or_other_class_suppression():
    names = {9: "室内消火栓/消防水带", 10: "室内消火栓/消防水枪", 45: "灭火器/瓶体"}
    box = [10, 20, 80, 60]
    a = [(9, .89, box), (9, .77, box), (10, .19, box), (45, .35, box)]
    b = [(9, .9, box), (10, .18, box)]
    assert [(c, v) for c, _, _, v, _ in fuse_views(a, b, names, .2)] == [(9, 2), (10, 2)]
    assert len(fuse_views(a, [(45, .95, box)], names, .2)) == 2


def test_one_rescan_candidate_per_missing_class_and_no_weak_cross_branch():
    names = {9: "室内消火栓/消防水带", 10: "室内消火栓/消防水枪", 59: "灭火器/瓶体"}
    box = [10, 20, 80, 60]
    weak = [(10, .15, box), (10, .14, box), (59, .16, box)]
    assert not fuse_views(weak, [], names, .2)
    rows = fuse_views([(9, .81, box)] + weak, [(9, .9, box)], names, .2)
    assert [(r[0], r[-1]) for r in rows] == [(9, False), (10, True)]
    assert not fuse_views(weak, weak[:1], names, .2)


def test_weak_supplement_only_reaches_evidence_review():
    from backend.modules.inspection.image_evidence import candidate_regions
    data = {"reviewCandidates": [{"className": "室内消火栓/消防水枪", "confidence": .15,
                                   "reviewOnly": True, "bboxNorm": [.1, .2, .4, .5]}]}
    assert not candidate_regions(data)
    assert candidate_regions(data, include_review=True)[0]["reviewOnly"]


def test_same_position_detector_sprinkler_conflict_requires_review():
    from backend.modules.inspection.image_evidence import conflicting_facility_evidence
    box = [.1, .2, .25, .4]
    data = {"detections": [{"className": "火灾自动报警系统/点型火灾探测器", "confidence": .83, "bboxNorm": box}]}
    assert conflicting_facility_evidence("sprinkler", box, data) == "fire_detector"
    assert not conflicting_facility_evidence("sprinkler", [.6, .7, .8, .9], data)
    data["detections"][0]["className"] = "湿式自动喷水灭火系统/洒水喷头/直立型喷头"
    assert conflicting_facility_evidence("fire_detector", box, data) == "sprinkler"


def test_pressure_reading_is_per_dial_and_must_not_leak_when_ambiguous():
    boxes = [[.1, .1, .3, .3], [.6, .1, .8, .3]]
    readings = [{"id": str(i), "kind": "reading", "bbox": box, "readable": True,
                 "text": "表盘指针尖端在11点钟方向，指向绿色区域"} for i, box in enumerate(boxes)]
    check = {"label": PRESSURE, "state": "refuted", "readable": True, "evidence_ids": ["0"]}
    data = {"checks": [check], "observations": readings, "scope_complete": True}
    raw = {"imageWidth": 800, "imageHeight": 600, "detections": [
        {"className": "灭火器/压力指示器", "bboxNorm": box, "confidence": .93} for box in boxes]}
    result = validate_evidence(data, [PRESSURE], raw)
    assert result["uncertain"] == [PRESSURE]
    assert "指向绿色区域" not in render_evidence(result, "灭火器")[1]
    check["evidence_ids"] = ["0", "0"]
    assert validate_evidence(data, [PRESSURE], raw)["uncertain"] == [PRESSURE]
    check["evidence_ids"] = ["0", "1"]
    assert validate_evidence(data, [PRESSURE], raw)["verdict"] == "合规"
    readings[1]["text"] = "表盘指针指向绿色区域"
    assert validate_evidence(data, [PRESSURE], raw)["verdict"] == "无法判断"


def test_presence_conflict_is_not_a_missing_or_normal_verdict():
    label = "室内消火栓无消防水枪"
    data = {"observations": [{"id": "x", "text": "水枪存放区域为空", "bbox": [.1, .1, .8, .8],
                               "coverage_complete": True, "kind": "absence"}],
            "checks": [{"label": label, "state": "supported", "coverage_complete": True, "evidence_ids": ["x"]}]}
    found = {"className": "室内消火栓/消防水枪", "bboxNorm": [.2, .2, .4, .5], "confidence": .89}
    result = validate_evidence(data, [label], {"detections": [found]})
    assert result["verdict"] == "无法判断"
    assert "存放区域为空" not in render_evidence(result, "内部组件")[1]
    found["bboxNorm"] = [.85, .3, .9, .5]
    assert validate_evidence(data, [label], {"detections": [found]})["labels"] == [label]


def test_panel_text_must_belong_to_the_readable_display():
    label = PANEL
    data = {"observations": [{"id": "x", "text": "报警面板显示系统正常", "bbox": [.1, .1, .3, .3],
                               "kind": "reading", "readable": True}],
            "checks": [{"label": label, "state": "refuted", "evidence_ids": ["x"]}], "scope_complete": True}
    display = {"className": "火灾自动报警系统/火灾报警控制器/报警控制器显示器",
               "bboxNorm": [.1, .1, .3, .3], "confidence": .9}
    raw = {"detections": [display], "imageWidth": 900, "imageHeight": 600}
    assert validate_evidence(data, [label], raw)["verdict"] == "合规"
    raw["imageWidth"] = 350
    assert validate_evidence(data, [label], raw)["verdict"] == "无法判断"
    raw["imageWidth"] = 900
    display["bboxNorm"] = [.6, .6, .9, .9]
    assert validate_evidence(data, [label], raw)["verdict"] == "无法判断"


@pytest.mark.parametrize("zone,fact,expected", [
    ("green", "表盘指针尖端位于绿色区域", "合规"),
    ("green", "指针位于绿色与黄色交界处", "无法判断"),
    ("red", "指针尖端位于红色区域", "无法判断"),
    ("unknown", "指针反光", "无法判断"),
])
def test_local_crop_can_only_verify_not_reverse_a_dial_claim(zone, fact, expected):
    import json
    from types import SimpleNamespace
    from unittest.mock import patch
    from backend.modules.inspection.evidence_gate import _verify_dials

    class Local:
        def invoke(self, messages):
            assert "上次读数" not in str(messages)
            return SimpleNamespace(content=json.dumps({"zone": zone, "fact": fact}), usage={"total_tokens": 7})

    result = assess([(PRESSURE, "refuted", "指针尖端位于绿色区域", "reading")])
    usage = {}
    with patch("backend.modules.inspection.evidence_gate.dial_crops", return_value=[([0, 0, 1, 1], "crop")]):
        _verify_dials(Local(), "", result, {}, usage)
    assert usage == {"total_tokens": 7}
    assert result["verdict"] == expected
    assert result["labels"] == []
    if expected == "无法判断":
        assert "指针尖端位于绿色区域" not in render_evidence(result, "灭火器")[1]


def test_unverified_dial_does_not_erase_another_hazard():
    from backend.modules.inspection.evidence_gate import _verify_dials
    result = assess([(PRESSURE, "supported", "压力表指针指向红色区域", "reading"),
                     ("灭火器瓶体明显破损或锈蚀", "supported", "灭火器瓶体存在明显锈斑", "visual")])
    _verify_dials(None, "", result, {}, {})
    assert result["verdict"] == "不合规"
    assert result["uncertain"] == [PRESSURE]
    assert result["labels"] == ["灭火器瓶体明显破损或锈蚀"]


@pytest.mark.parametrize("evidence,expected", [
    ("餐厅用餐区，桌椅间留有通道，通往室外玻璃门", False),
    ("办公室的桌椅之间有空地，未见安全出口标志", False),
    ("餐厅里桌椅堆在门洞下，门上方标有安全出口", True),
    ("仰拍吊顶和通风口，背后是走廊", False),
    ("走廊两侧堆放纸箱，尽头可见楼梯", True),
])
def test_room_is_not_itself_an_escape_route(evidence, expected):
    from backend.modules.inspection.intent import _passage_is_visible
    assert _passage_is_visible(evidence) is expected
