"""只在已有检查计划内补读未决项，保留原读数和失败原因用于审计。"""

import re

from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.detail_reads import (
    ALARM,
    alarm_target,
    pressure_target,
    probe_pressure,
    record,
    unresolved,
)
from backend.modules.inspection.dial_profile import inspect_tip
from backend.modules.inspection.image_evidence import (
    _open_image,
    candidate_regions,
    contains_detail,
    normalized_box,
    same_subject,
    unique_owner,
)
from backend.modules.inspection.instrument_reads import (
    acquire,
    aggregate_valves,
    lever_pair,
    point,
)
from backend.modules.inspection.lever_trace import trace_lever
from backend.modules.inspection.observed_risks import observed_hint
from backend.modules.inspection.panel_lights import panel
from backend.modules.inspection.paired_pointer import inspect_pair
from backend.modules.inspection.riser_bank import inspect_bank, retain_crossbar
from backend.modules.inspection.visual_claims import PRESSURE, matches_claim
from backend.modules.inspection.water_supply import MODE

MAIN = "进出口控制阀关闭"


def _read_tip(model, image, review, box, usage, check):
    detail = inspect_tip(model, image.crop([round(s * v) for s, v in zip(image.size * 2, box)]), usage)
    review.setdefault("instrumentReview", {})[PRESSURE] = {
        "method": "needle_profile", "bbox": box, "detail": detail,
    }
    if not detail or not detail["confirmed"]:
        return
    red = detail["zone"] == "red"
    fact = "灭火器压力表指针指向红色区域。" if red else "灭火器压力表指针指向绿色区域。"
    record(review, check, box, fact, "supported" if red else "refuted")


def try_profile_first(model, source, review, detections, usage):
    """只在单表且无在先读数时前置原有双尺度寻针、正反两视角复核。"""
    target = pressure_target(detections, require_size=True)
    check = unresolved(review, PRESSURE)
    if not target or not check or any(
        o.get("kind") == "reading" and o.get("claim", PRESSURE) == PRESSURE
        for o in review["observations"]
    ):
        return
    image = _open_image(source)
    if not image or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    _read_tip(model, image, review, target["bbox"], usage, check)
    review["instrumentReview"][PRESSURE]["first"] = True


def read_dial_group(model, source, review, detections, usage):
    """两表分别用原图定位、读针、核色。任一确认异常可报，两具均有归属和读数才可排除。"""
    check = unresolved(review, PRESSURE)
    anchor = normalized_box(detections.get("subjectBox"))
    if not check or not anchor or review.get("captureContext") != "onsite":
        return
    regions = candidate_regions(detections, limit=None)
    targets = sorted(r["bbox"] for r in regions if r["name"] == "灭火器/压力指示器"
                     and contains_detail(r["bbox"], anchor))
    if len(targets) != 2:
        return
    group = review["dialGroup"] = {"reads": []}
    handles = [r["bbox"] for r in regions if r["name"] == "灭火器/提压把"
               and r["confidence"] >= .65 and contains_detail(r["bbox"], anchor)]
    bodies = [r for r in regions if r["name"] == "灭火器/瓶体"
              and r["confidence"] >= .65 and contains_detail(r["bbox"], anchor)]
    # 留出 dial_crops 的 15% 边缘，旋转后不能把另一只表的色带带入。
    a, b = targets
    w, h = detections.get("imageWidth", 0), detections.get("imageHeight", 0)
    margin = .15 * max(max((r-x)*w, (bottom-y)*h) for x, y, r, bottom in targets)
    if max((b[0]-a[2])*w, (b[1]-a[3])*h, (a[1]-b[3])*h) <= margin:
        group["reason"] = "overlapping_dials"
        return
    # 表盘通常在压把下方。只向下延长一只表的高度，不扩展左右边界。
    owners = [unique_owner(box, [[x, y, r, min(1., bottom+box[3]-box[1])] for x, y, r, bottom in handles])
              for box in targets]
    paired = len(handles) == 2 and set(owners) == {0, 1} and len(bodies) <= 2
    refs = {"supported": [], "refuted": []}
    priors = [o for o in review["observations"] if o.get("claim", PRESSURE) == PRESSURE
              and o.get("kind") == "reading"]
    for index, box in enumerate(targets, 1):
        row = {"bbox": box, "state": "uncertain", "handleIndex": owners[index-1]}
        group["reads"].append(row)
        # 只隔离候选框，不改变原图或压缩后再裁切；每只表有独立的读数与冲突记录。
        scoped = {**detections, "subjectBox": box}
        target = pressure_target(scoped, require_size=True)
        if not target or target["bbox"] != box:
            row["reason"] = "insufficient_dial_detail"
            continue
        local = dict(label=PRESSURE, state="uncertain", evidence_ids=[])
        prior = [o for o in priors if same_subject(o["bbox"], box) or same_subject(box, o["bbox"])]
        # 旧读数只作冲突检查，不能代替当前表的复读，也不能把已有读数带给模型。
        part = dict(captureContext="onsite", checks=[local], observations=[], instanceReview=True)
        try_profile_first(model, source, part, scoped, usage)
        probe_pressure(model, source, part, scoped, usage)
        row.update(profile=part.get("instrumentReview", {}).get(PRESSURE), calibration=part.get("dialCalibration"),
                   angles=part.get("dialReadings", []), state=local["state"])
        if local["state"] == "uncertain":
            row["reason"] = part.get("dialSkipped", "unreadable_dial")
            continue
        opposite = "refuted" if local["state"] == "supported" else "supported"
        conflict = [o["id"] for o in prior if o.get("readable") and matches_claim(PRESSURE, opposite, o)]
        if conflict:
            row.update(state="uncertain", reason="contrary_reading", disputed=conflict)
            continue
        fact = part["observations"][-1]
        ref = f"dial_group_{index}"
        while any(o["id"] == ref for o in review["observations"]):
            ref += "_"
        review["observations"].append(dict(fact, id=ref, claim=PRESSURE))
        refs[local["state"]].append(ref)
        row["evidenceId"] = ref
    if refs["supported"]:
        check.update(state="supported", evidence_ids=refs["supported"])
    elif paired and len(refs["refuted"]) == len(targets):
        check.update(state="refuted", evidence_ids=refs["refuted"])
    else:
        group["reason"] = "unverified_dial" if paired else "ambiguous_owner"


def dial(model, image, review, detections, usage, check):
    if review.get("instrumentReview", {}).get(PRESSURE, {}).get("first"):
        return
    target = pressure_target(detections, require_size=True)
    if not target or review.get("dialSkipped") != "color_band_mismatch":
        return
    box = target["bbox"]
    if not all(
        r.get("identity") == "extinguisher_dial" and r.get("bbox") == box
        for r in review.get("dialReadings", [])
    ) or not review.get("dialReadings"):
        return
    _read_tip(model, image, review, box, usage, check)


def center(box):
    x, y, r, b = box
    return (x + r) / 2, (y + b) / 2


def within(p, box):
    return box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]


def aligned(valve, core, size, inlet):
    """干管按阀体与控制阀的相对位置定位，仅处理同一立管，拒绝邻管及斜视。"""
    w, h = size
    x, y, r, b = valve
    cx, cy = center(core)
    vx, vy = center(valve)
    gap = (vy - cy) * h * (1 if inlet else -1)
    return (
        x < cx < r
        and min((r - x) * w, (b - y) * h) >= 46
        and y > 0
        and b < 1
        and x > 0
        and r < 1
        and (core[3] <= y + 0.02 if inlet else core[1] >= b - 0.02)
        and 1.85 * abs(vx - cx) * w < gap < 2.6 * max((r - x) * w, (b - y) * h)
    )


def verify_pose(image, box, axis, data):
    data["pipeAxis"] = axis
    # 将两个视野都还原到同一检测框，防止转向后读到另一只阀门。
    left, top, right, bottom = data["window"]
    pose = lever_pair(data["first"], data.get("rotated", {}), axis)
    if pose:
        for k, row in enumerate((data["first"], data["rotated"])):
            x, y = row["hub"]
            if k:
                x, y = y, 1000 - x
            p = (
                (left + x * (right - left) / 1000) / image.width,
                (top + y * (bottom - top) / 1000) / image.height,
            )
            if not within(p, box):
                pose = None
    data["verifiedPose"] = pose
    return pose


def segment_vote(image, box, axis, close):
    """只验证同一根杆的轴向，不修改原始端点。两端均在框内且反投影重合才接受端点互换。"""
    a, b = close["first"], close.get("rotated", {})
    if not all(point(row.get(k)) for row in (a, b) for k in ("hub", "tip")):
        return
    left, top, right, bottom = close["window"]
    for part, other in (("hub", "tip"), ("tip", "hub")):
        x, y = a[part]
        u, v = b[other]
        if (x - v) ** 2 + (y + u - 1000) ** 2 > 40**2:
            return
        for cx, cy in ((x, y), (v, 1000 - u)):
            if not within(
                (
                    (left + cx * (right - left) / 1000) / image.width,
                    (top + cy * (bottom - top) / 1000) / image.height,
                ),
                box,
            ):
                return
    return lever_pair(a, {**b, "hub": b["tip"], "tip": b["hub"]}, axis)


def read_lever(model, image, box, axis, usage):
    data = acquire(model, image, box, "lever", usage)
    if verify_pose(image, box, axis, data):
        return data
    # 遮掉邻阀干扰复读一次。若原图与紧图的手柄轴不一致，不能用第三票推翻。
    first, turn = data["first"], data.get("rotated", {})

    def direction(row):
        if (
            row.get("kind") != "lever"
            or row.get("clear") is not True
            or not all(point(row.get(p)) for p in ("hub", "tip"))
        ):
            return None
        dx, dy = [abs(x - y) for x, y in zip(row["hub"], row["tip"])]
        if max(dx, dy) >= max(130, 1.7 * min(dx, dy)):
            return "horizontal" if dx > dy else "vertical"

    start, rotated = direction(first), direction(turn)
    if start and rotated and start != rotated and axis == "vertical":
        close = acquire(model, image, box, "lever", usage, lever_span=0.78)
        data["tight"] = close
        pose = verify_pose(image, box, axis, close)
        if not pose and first.get("axis") == axis and turn.get("axis") == "horizontal":
            pose = segment_vote(image, box, axis, close)
            close["segmentVote"] = pose
        if pose and direction(close["first"]) == start and pose == ("open" if start == axis else "closed"):
            data["verifiedPose"] = pose
    return data


def mains(model, image, review, detections, usage, check):
    focus = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    regions = [r for r in candidate_regions(detections, limit=64) if r["confidence"] >= 0.7]
    cores = [r["bbox"] for r in regions if r["name"].endswith("/湿式报警阀")]
    owners = [b for b in cores if focus and within(center(b), focus)]
    if not cores and focus and review.get("valveScene") and review.get("captureContext") != "product":
        # 局部照片可能只拍到一端。必须有同端实物和场景复认，不能假设管道一定竖直。
        named = [(role, r["bbox"]) for role in ("进水口", "出水口") for r in regions
                 if r["name"].endswith("/" + role + "控制阀") and within(center(r["bbox"]), focus)]
        if len(named) == 1 and named[0][0] + "控制阀" in review["valveScene"]:
            role, box = named[0]
            read = acquire(model, image, box, "lever", usage)
            pose = verify_pose(image, box, None, read)
            review.setdefault("instrumentReview", {})[MAIN] = {
                "method": "single_lever", "groups": [{"roles": [role], "reads": [read]}],
            }
            if pose == "closed" and not any(matches_claim(MAIN, "refuted", o) for o in review["observations"]):
                review.setdefault("weakObservations", []).append(dict(
                    id="single_lever", claim=MAIN, bbox=box, reason="isolated_main",
                    text=role + "控制阀手柄与所接管段垂直，疑似关闭。"))
        return
    if not 1 <= len(owners) <= 3:
        return
    # 并排阀组各自配对。某一组确有关闭可报告；跨组的两只开阀不能拼成正常组。
    for owner in owners:
        if read_group(model, image, review, usage, check, focus, regions, cores, owner, len(owners)):
            return
    if is_local_q4(model) and check["state"] == "uncertain":
        confirm_main_trace(image, review, detections, check)


def confirm_main_trace(image, review, detections, check):
    """只补同组两个主阀中轴心沿柄漂移的一只；支路阀、手轮及并排阀组不参与。"""
    follow = review.get("followUp") or {}
    if (review.get("captureContext") != "onsite" or review.get("error") or follow.get("error")
            or check["label"] != MAIN or check["state"] != "uncertain"
            or MAIN in review.get("conflicts", []) or MAIN in follow.get("conflicts", [])):
        return
    groups = review.get("instrumentReview", {}).get(MAIN, {}).get("groups", [])
    if len(groups) != 1 or groups[0]["roles"] != ["进水口", "出水口"]:
        return
    group = groups[0]
    reads = group["reads"]
    poses = [t["verifiedPose"] for t in reads]
    if len(reads) != 2 or poses.count("open") != 1 or poses.count(None) != 1:
        return
    # 对整图重新计数，避免聚焦框外或低置信度的其他阀组被当作不存在。
    regions = candidate_regions(detections, limit=120)
    for name, expected in zip(("湿式报警阀", "进水口控制阀", "出水口控制阀"),
                              (group["core"], reads[0]["bbox"], reads[1]["bbox"])):
        if [r["bbox"] for r in regions if r["name"].endswith("/" + name)] != [expected]:
            return
    if any(o.get("claim") == MAIN for o in review.get("weakObservations", []) + follow.get("observed", [])):
        return
    index = poses.index(None)
    trace = trace_lever(image, reads[index])
    if not trace:
        return
    poses[index] = trace["pose"]
    state = aggregate_valves(poses, group["roles"])
    opposite = "supported" if state == "refuted" else "refuted"
    if not state or any(matches_claim(MAIN, opposite, o) for o in review["observations"]):
        return
    if state == "refuted" and any(
        o.get("claim") == MAIN
        and (observed_hint(o["text"]) or re.search(r"垂直|横置|关位|处于关闭|指向关|已关|关闭状态|呈关闭", o["text"]))
        for o in review["observations"]
    ):
        return
    reads[index]["handleTrace"] = trace
    check["evidenceBasis"] = "paired_lever_trace"
    if state == "supported":
        text = group["roles"][index] + "控制阀手柄与立管垂直，外观指示关闭。"
        record(review, check, reads[index]["bbox"], text, state)
    else:
        boxes = [r["bbox"] for r in reads]
        extent = [min(b[0] for b in boxes), boxes[1][1], max(b[2] for b in boxes), boxes[0][3]]
        record(review, check, extent, "进、出口控制阀手柄均与立管平行，外观指示开启。", state)


def read_group(model, image, review, usage, check, focus, regions, cores, owner, total):
    reads, roles = [], []
    for role in ("进水口", "出水口"):
        pairs = []
        for item in regions:
            if item["name"].endswith("/" + role + "控制阀"):
                box = item["bbox"]
                linked = [c for c in cores if aligned(box, c, image.size, role == "进水口")]
                if linked == [owner]:
                    pairs.append(box)
        if len(pairs) == 1:
            reads.append(read_lever(model, image, pairs[0], "vertical", usage))
            roles.append(role)
    if not reads:
        return
    audit = review.setdefault("instrumentReview", {}).setdefault(MAIN, {"method": "valve_pair", "groups": []})
    if total > 1:
        audit["groupCount"] = total
    audit["groups"].append({"core": owner, "roles": roles, "reads": reads})
    poses = [r["verifiedPose"] for r in reads]
    decision = aggregate_valves(poses, roles)
    if decision == "supported":
        at = poses.index("closed")
        record(review, check, reads[at]["bbox"], roles[at] + "控制阀手柄与立管垂直，指示关闭。")
        return True
    elif decision == "refuted" and total == 1:
        record(review, check, focus, "进、出水口控制阀手柄均与各自立管平行，指示开启。", decision)
        check["evidenceBasis"] = "paired_lever_read"


def alarm(model, image, review, detections, usage, check):
    target = alarm_target(detections)
    if not target or target["confidence"] < 0.55 or target.get("reviewOnly"):
        return
    box = target["bbox"]
    links = [
        r
        for r in review.get("alarmReadings", [])
        if r.get("box") == box and all(r.get(k) is True for k in ("clear", "connected", "isolated"))
    ]
    x, y, r, b = target["pipe"]
    w, h = (r - x) * image.width, (b - y) * image.height
    if not links or max(w, h) < 2.5 * min(w, h):
        return
    axis = "horizontal" if w > h else "vertical"
    if any(row.get("axis") != axis for row in links):
        return
    data = read_lever(model, image, box, axis, usage)
    review.setdefault("instrumentReview", {})[ALARM] = {"method": "branch_pair", "read": data}
    pose = data["verifiedPose"]
    if pose == "closed":
        record(review, check, box, "报警管路控制阀手柄与支管垂直，指示关闭。")
    elif pose == "open" and not target["otherPipes"]:
        record(review, check, box, "报警管路控制阀手柄与支管平行，指示开启。", "refuted")


READERS = {
    "water_supply": [(MODE, panel)],
    "fire_extinguisher": [(PRESSURE, dial)],
    "wet_alarm_valve": [(MAIN, mains), (ALARM, alarm)],
}


def review_instruments(model, source, branch, review, detections, usage):
    image = None
    for label, handler in READERS.get(branch, []):
        check = unresolved(review, label)
        if not check:
            continue
        image = image or _open_image(source)
        if not image or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
            return
        handler(model, image, review, detections, usage, check)
        if (label == MAIN and check["state"] == "uncertain"
                and review.get("instrumentReview", {}).get(MAIN, {}).get("method") != "single_lever"):
            inspect_bank(model, image, review, detections, usage, check)
            if is_local_q4(model):
                retain_crossbar(image, review, check)
    if branch == "water_supply":
        inspect_pair(model, source, review, detections, usage)
