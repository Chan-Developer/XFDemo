"""同一张图中的可疑空间关系，只作提示，不能替代专项检查的读数。"""
from backend.modules.inspection.image_evidence import (
    candidate_regions, normalized_box, owns_region, review_box, same_subject,
)

# 操作区域需要实际阻挡，只有顶棚设备允许“邻近”作为复核线索。
AREAS = {
    "indoor_hydrant": "消火栓箱开门区域",
    "outdoor_hydrant": "室外消火栓接口前方",
    "water_pump_connector": "接合器接口前方",
    "water_supply": "供水设备操作面",
    "wet_alarm_valve": "报警阀组操作面",
    "fire_extinguisher": "灭火器取用路径",
    "fire_door": "防火门启闭区域",
    "fire_alarm_controller": "报警控制器面板",
    "emergency_lighting": "应急灯具或标志正面",
    "evacuation_passage": "通道通行区域",
    "alarm_auxiliary": "报警附件正面",
    "sprinkler_pipe": "配水管道检修区域",
    "fire_detector": "探测器",
    "sprinkler": "喷头",
}
OBJECTS = ("堆物", "家具", "车辆", "绿植", "隔板", "悬挂物", "装饰物", "布帘", "管道", "箱柜")
CEILING = {"fire_detector", "sprinkler"}


def instance_groups(plan, detections):
    """只锁定同一检查项下重复出现的同类实体；多表、多阀不能共用一个读数。"""
    groups = {}
    for region in candidate_regions(detections, limit=None):
        if region["confidence"] >= .65:
            groups.setdefault(region["name"], []).append(region["bbox"])
    return {item["label"]: [groups[name] for name in item["components"] if len(groups.get(name, [])) > 1]
            for item in plan}


def crosses_instances(box, groups):
    for group in groups:
        hits = [b for b in group if same_subject(b, box) or owns_region(box, b)]
        if any(not same_subject(a, b) and not same_subject(b, a)
               for i, a in enumerate(hits) for b in hits[:i]):
            return True
    return False


def subjects(branch, detections):
    second = detections.get("secondary") or {}
    pairs = [(branch, detections.get("subjectBox")), (second.get("branch"), second.get("bbox"))]
    return {i: (name, normalized_box(box)) for i, (name, box) in enumerate(pairs, 1)
            if name in AREAS and normalized_box(box)}


def relation_prompt(owners):
    if not owners:
        return ""
    targets = "；".join(f"{i}号{AREAS[name]}所在框{[round(v*1000) for v in box]}"
                       for i, (name, box) in owners.items())
    ceiling = any(name in CEILING for name, _ in owners.values())
    return (
        f"\n同时在全景看周边：{targets}。仅在实际看到另一物体挡住上述区域时，"
        '在同一JSON增加relations数组，元素为{"target":主体编号,"object":"物体名",'
        '"relation":"挡住","bbox":[物体在原图的千分制框]}。'
        "物体名限" + "、".join(OBJECTS) + "。"
        + ("喷头或探测器与悬挂物、装饰物、隔板、管道，或探测器与风口在画面上紧邻时，"
           '也记录，relation填“邻近”，只框相邻物体。风口的object填“风口”。' if ceiling else "")
        + "不写主体自身、不跨设备，不从透视估算距离，普通并排不算阻挡。无则省略，不替代checks。"
    )


def _relation(row, owners):
    if not isinstance(row, dict) or type(row.get("target")) is not int or row["target"] not in owners:
        return None
    branch, anchor = owners[row["target"]]
    obj, relation = row.get("object"), row.get("relation")
    box = review_box(row.get("bbox"), "norm1000")
    if not box or not (obj in OBJECTS or (branch == "fire_detector" and obj == "风口")):
        return None
    # 不接收把主体框重抄成障碍物、或把另一台已确认设备当障碍物的回答。
    for _, other in owners.values():
        if same_subject(other, box) and same_subject(box, other):
            return None
    x, y, r, b = box
    l, t, u, v = anchor
    if (r-x)*(b-y) > .4:
        return None
    area = AREAS[branch]
    if relation == "邻近" and branch in CEILING and obj in ("悬挂物", "装饰物", "隔板", "管道", "风口"):
        # 图像距离只排除明显不相关的远处对象，不是现场合规间距。
        gap = max(0, l-r, x-u, t-b, y-v)
        if gap > min(.12, 5*max(u-l, v-t)):
            return None
        action = ("请核实风口类型和水平间距。" if obj == "风口" else
                  "请从侧面核实是否影响洒水。" if branch == "sprinkler" else "请核实是否遮挡进烟孔。")
        detail = f"{obj}在画面中紧邻{area}，实际间隔待核实。"
    elif relation == "挡住" and obj != "风口" and (owns_region(box, anchor) or same_subject(anchor, box)):
        action = f"请核实{area}是否受阻。"
        detail = f"{obj}疑似遮挡{area}。"
    else:
        return None
    label = f"{area}邻近{obj}" if relation == "邻近" else f"{area}疑被{obj}遮挡"
    return dict(label=label, description=detail, action=action,
                category="周边环境", detail="", source="spatial", level="suspected",
                bbox=box, subjectBox=anchor, facility=branch, target=row["target"])


def attach_relations(review, data, owners):
    if (not owners or not isinstance(data, dict) or data.get("capture_context") != "onsite"
            or data.get("bbox_format") != "norm1000" or not isinstance(data.get("relations"), list)):
        return
    for row in data["relations"][:8]:
        finding = _relation(row, owners)
        if not finding:
            continue
        saved = review.setdefault("spatialRisks", [])
        if any(f["label"] == finding["label"] and f["subjectBox"] == finding["subjectBox"] for f in saved):
            continue
        finding["evidenceIds"] = [f"relation_{len(saved)+1}"]
        saved.append(finding)
        if len(saved) >= 4:
            break
