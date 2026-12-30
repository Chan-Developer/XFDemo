"""湿式报警阀组的现场说明。局部读数和工况线索只用于解释，不改写整组判定。"""
from collections import Counter

from backend.modules.inspection.image_evidence import (
    candidate_regions, normalized_box, owns_region, review_box, same_subject, unique_owner,
)


MAIN = "进出口控制阀关闭"
BRANCH = "报警管路阀门关闭"
PREFIX = "湿式自动喷水灭火系统/湿式报警阀组/"
PARTS = ("湿式报警阀", "压力开关", "水力警铃", "延迟器", "压力表")
ROLES = ("进水口控制阀", "出水口控制阀", "报警管路控制阀")
PROMPT = (
    "回到原图，只观察当前同一阀组。在JSON另加valve_scene，逐项为[部件,所见,原图千分制框]。"
    "部件可选湿式报警阀、压力开关、水力警铃、延迟器、压力表、进水口控制阀、出水口控制阀、"
    "报警管路控制阀、管网阀。所见填可见；若压力开关旁的独立模块指示灯确实发光，填模块亮灯并框住两者；"
    "对应阀挂牌可读为常开才填常开挂牌；旁边独立给水管网阀看清手轮可填手轮。"
    "每种部件最多一行，不清楚就省略。区分手轮与长手柄，区分真实发光与红色外壳，不从灯色推断测试或火警。"
)


def capture_scene(review, data, detections):
    """原图场景读数与独立定位相互核对，不能跨相邻阀组拼出一套设备。"""
    if not isinstance(data, dict) or data.get("bbox_format") != "norm1000":
        return
    rows = data.get("valve_scene")
    anchor = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    if not anchor or not isinstance(rows, list) or len(rows) > 12 or review["captureContext"] == "product":
        return
    regions = [r for r in candidate_regions(detections, limit=64)
               if r["confidence"] >= .65 and owns_region(r["bbox"], anchor)]
    if sum(r["name"] == PREFIX + "湿式报警阀" for r in regions) > 1:
        return
    counts = Counter(r[0] for r in rows if isinstance(r, list) and r and isinstance(r[0], str))
    for row in rows:
        if not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str):
            continue
        name, cue, raw = row
        box = review_box(raw, "norm1000")
        if counts[name] != 1 or not box or not owns_region(box, anchor):
            continue
        if name in PARTS + ROLES:
            targets = [r["bbox"] for r in regions if r["name"] == PREFIX + name]
            if len(targets) != 1 or not owns_region(targets[0], box):
                continue
            if cue == "模块亮灯" and name == "压力开关":
                # 允许将模块框入同一个局部，不能引用整面墙。
                if (box[2]-box[0]) * (box[3]-box[1]) > .15:
                    continue
            elif cue != "可见" and not (name in ROLES and cue == "常开挂牌"):
                continue
            elif not same_subject(box, targets[0]):
                continue
        elif name == "管网阀" and cue in ("可见", "手轮"):
            # 设备在主阀旁边，并非主阀的一部分；不能把同一阀柄解释两次。
            if any(r["name"].removeprefix(PREFIX) in ROLES
                   and (same_subject(box, r["bbox"]) or same_subject(r["bbox"], box)) for r in regions):
                continue
            network = [r["bbox"] for r in regions if r["name"].startswith("消防供水设施/管网")]
            if network and unique_owner(box, network) is None:
                continue
            if not network:
                if cue != "手轮" or not any(r["name"].startswith(PREFIX) for r in regions):
                    continue
                name = "独立手轮"
        else:
            continue
        review.setdefault("valveScene", {})[name] = dict(cue=cue, bbox=box)


def describe_group(review):
    """返回可见事实、判断依据、单端已核实的角色，便于将补拍要求限于其余端。"""
    scene = review.get("valveScene", {})
    present = set(scene)
    ids = {o["id"] for o in review["observations"]}
    present.update(row["name"].split("/")[-1] for row in review.get("components", [])
                   if row["state"] == "intact" and row["name"].startswith(PREFIX)
                   and row.get("evidenceId") in ids)
    parts = [part for part in PARTS if part in present]
    facts, basis = [], []
    if parts:
        facts.append("图中可见" + "、".join(parts) + "。")
    audit = review.get("instrumentReview", {}).get(MAIN, {})
    groups = audit.get("groups", [])
    conflicts = review.get("conflicts", []) + review.get("followUp", {}).get("conflicts", [])
    partial = None
    if (MAIN in review["uncertain"] and MAIN not in conflicts and len(groups) == 1
            and audit.get("groupCount", 1) == 1
            and not any(o.get("claim") == MAIN for o in review.get("weakObservations", [])
                        + review.get("followUp", {}).get("observed", []))):
        group = groups[0]
        roles, reads = group.get("roles", []), group.get("reads", [])
        if len(roles) == len(reads) == len(set(roles)) and set(roles) <= {"进水口", "出水口"}:
            opened = [role for role, read in zip(roles, reads) if read.get("verifiedPose") == "open"]
            if len(opened) == 1 and not any(r.get("verifiedPose") == "closed" for r in reads):
                partial = opened[0]
                facts.append(partial + "控制阀手柄与所接管段平行。")
                basis.append(partial + "控制阀外观呈开启位置，不能据此推断另一端。")
    plates = [role for role in ROLES if scene.get(role, {}).get("cue") == "常开挂牌"]
    if plates:
        facts.append("、".join(plates) + "挂牌为“常开”。")
        if not partial and review["uncertain"]:
            basis.append("“常开”是要求保持的位置，不是当前开度读数。")
    if scene.get("压力开关", {}).get("cue") == "模块亮灯":
        facts.append("压力开关旁的模块指示灯亮。")
        basis.append("亮灯可能与现场测试有关，不能单凭灯光确定工况。")
    if scene.get("管网阀", {}).get("cue") == "手轮" or "独立手轮" in scene:
        facts.append("旁侧给水管网上另有手轮阀。" if "管网阀" in scene else "画面旁侧另见手轮，所属管路未确认。")
        basis.append("手轮朝向不能说明开度，不能套用相邻阀柄的读数。")
    if any(c.get("evidenceBasis") in ("paired_lever_trace", "paired_lever_read")
           and c["label"] == MAIN and c["state"] == "refuted" and c["evidence_ids"] for c in review["checks"]):
        if BRANCH in review["uncertain"]:
            basis.insert(0, "两端主阀的开启迹象不能代替报警支管的阀位读数。")
        elif not basis:
            basis.append("两只主阀分别对照各自所接管段，开启迹象一致。")
    if not basis and parts and MAIN in review["uncertain"] and BRANCH in review["uncertain"]:
        basis.append("主阀与报警支管阀控制不同管路，须分别核对各自的阀位。")
    return "".join(facts), "".join(basis), partial
