"""栓口和接合器的上下文补核。几何位置只校验已有观察，不独立产生隐患。"""
import re

from backend.modules.inspection.bound_details import DIRECTION, outlet_shape
from backend.modules.inspection.image_evidence import (
    _open_image, candidate_regions, contains_detail, normalized_box, owns_region, unique_owner,
)
from backend.modules.inspection.visual_claims import SITE_SIGN, missing_sign_fields, readable_supply_plate


def _parts(detections, name, threshold=.75):
    owner = normalized_box(detections.get("subjectBox"))
    return [r["bbox"] for r in candidate_regions(detections, limit=64)
            if owner and r["name"] == name and r["confidence"] >= threshold and owns_region(r["bbox"], owner)]


def _joint(detections):
    bodies = _parts(detections, "室内消火栓/室内消火栓")
    rings = _parts(detections, "室内消火栓/消防接口")
    if len(bodies) == len(rings) == 1 and contains_detail(rings[0], bodies[0]):
        return bodies[0], rings[0]


def surroundings(label, detections):
    if label == DIRECTION:
        joint = _joint(detections)
        if joint:
            yield "栓体、出水接口与背板", joint[0]
    if label == SITE_SIGN:
        boxes = sorted(_parts(detections, "消防水泵接合器/本体", .65))
        if len(boxes) > 1:
            # 整排重复缩成一张小图反而丢细节。按设备间隔分两组，不从中间切开接合器。
            split = max(range(1, len(boxes)), key=lambda i: boxes[i][0] - boxes[i-1][2])
            for group in (boxes[:split], boxes[split:]):
                left, top = min(b[0] for b in group), min(b[1] for b in group)
                right, bottom = max(b[2] for b in group), max(b[3] for b in group)
                yield "接合器与周围标志区域", [left, max(0, top - (bottom-top)*.3), right, bottom]


_SIDE = re.compile(r"(?:消火栓|栓体)?(?:栓口|出水口|接口)的?轴线(?:朝向?|向)(?:箱体)?([左右])侧?"
                   r"[，,](?:非|不|并非)垂直(?:于(?:箱体)?背板)?向外[。.]?")


def _outlet(image, review, detections, check):
    joint = _joint(detections)
    if not joint:
        return
    body, ring = joint
    if review["initialStates"].get(DIRECTION) == "refuted":
        return _broad_outlet_conflict(image, review, detections, check, body, ring)
    if review["initialStates"].get(DIRECTION) != "uncertain":
        return
    facts = [o for o in review["observations"] if o.get("claim") == DIRECTION
             and o["kind"] == "visual" and o.get("readable") and o.get("coverage_complete")
             and _SIDE.fullmatch(o["text"]) and owns_region(o["bbox"], ring) and owns_region(ring, o["bbox"])]
    if len(facts) != 1:
        return
    cabinets = _parts(detections, "室内消火栓/消火栓箱体", .65)
    wheels = [w for w in _parts(detections, "室内消火栓/消火栓手轮", .65) if owns_region(w, body)]
    if len(cabinets) != 1 or not contains_detail(body, cabinets[0]) or len(wheels) != 1:
        return
    wheel = wheels[0]
    shift = ((ring[0]+ring[2]) - (wheel[0]+wheel[2])) / 2
    if abs(shift) < .25 * (body[2]-body[0]) or wheel[3] > ring[1]:
        return
    source = _open_image(image) if image else None
    if not source or source.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    side = outlet_shape(source, body, ring, follow_edge=True)
    if not side or side != ("right" if shift > 0 else "left"):
        return
    # 斜拍可能造成投影偏移。保留原始读数和分歧，不把侧向线索改写成确定的左右方向。
    prior = check.copy()
    if prior["state"] == "refuted":
        check.update(state="uncertain", evidence_ids=[])
    review["outletContext"] = dict(body=body, ring=ring, wheel=wheel, imageSide=side,
                                   reference=facts[0]["id"], previous=prior)
    return facts[0], "栓口金属环偏离手轮中心，端面较窄，疑似侧向出水。"


def _broad_outlet_conflict(image, review, detections, check, body, ring):
    """整段栓体上的方向推断与局部金属环相悖时只提示疑点，不覆盖已核实的接口特写。"""
    if check["state"] != "refuted":
        return
    facts = [o for o in review["observations"] if o.get("claim") == DIRECTION]
    if len(facts) != 1 or check.get("evidence_ids") != [facts[0]["id"]]:
        return
    fact = facts[0]
    if (fact["kind"] != "visual" or fact.get("coverage_complete") is not False
            or not re.fullmatch(r"(?:消火栓)?(?:栓口|出水口|接口)轴线垂直向外[。.]?", fact["text"])
            or not owns_region(body, fact["bbox"]) or not owns_region(ring, fact["bbox"])
            or owns_region(fact["bbox"], ring)):
        return
    cabinets = _parts(detections, "室内消火栓/消火栓箱体", .4)
    if len(cabinets) != 1 or not contains_detail(body, cabinets[0]):
        return
    source = _open_image(image)
    if not source or source.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    side = outlet_shape(source, body, ring)
    if not side or side != outlet_shape(source, body, ring, follow_edge=True):
        return
    review["outletContext"] = dict(body=body, ring=ring, imageSide=side, reference=fact["id"],
                                   previous=check.copy(), reason="wide_claim_narrow_ring")
    check.update(state="uncertain", evidence_ids=[])
    return dict(fact, bbox=ring), "出水接口位于栓体一侧，金属环端面较窄，疑似侧向出水。"


def retain_sign_fields(review, detections):
    """仅保留能定位到同一现场标志的内容缺项，不把文字缺项报告成整块牌子缺失。"""
    follow = review.get("followUp", {})
    if (review["captureContext"] != "onsite" or review.get("error") or follow.get("error")
            or SITE_SIGN in review["conflicts"] or SITE_SIGN in follow.get("conflicts", [])):
        return
    check = next((c for c in review["checks"] if c["label"] == SITE_SIGN), None)
    if not check or check["state"] != "uncertain":
        return
    plates = _parts(detections, "消防水泵接合器/铭牌", .65)
    observations = [o for o in review["observations"] if o.get("claim") == SITE_SIGN]
    observations.extend(follow.get("signReadings", []))
    for fact in observations:
        fields = missing_sign_fields(fact)
        if not fields or unique_owner(fact["bbox"], plates) is None:
            continue
        if any(other is not fact and other["kind"] == "reading" and owns_region(other["bbox"], fact["bbox"])
               and missing_sign_fields(other) != fields for other in observations):
            continue
        review["signDetail"] = dict(fields=list(fields), bbox=fact["bbox"], reference=fact["id"])
        return


_NO_TAG = re.compile(r"(?:[一二三四五六七八九十\d]+台)?(?:消防)?水泵接合器(?:周围|周边|附近|四周)"
                     r"(?:安装|设置)区域(?:完整|全部)可见[，,]?(?:且)?(?:无|未见|没有)挂牌[。.]?")


def _sign(review, detections):
    boxes = _parts(detections, "消防水泵接合器/本体", .65)
    if not boxes or not review["scopeComplete"]:
        return
    facts = [o for o in review["observations"] if o.get("claim") == SITE_SIGN
             and o["kind"] == "absence" and o.get("coverage_complete") and _NO_TAG.fullmatch(o["text"])
             and all(contains_detail(b, o["bbox"]) for b in boxes)]
    if len(facts) != 1:
        return
    fact = facts[0]
    # 没有悬挂式牌子，不代表没有固定式标志。出现其他标牌时不能据此推断缺失。
    if any(o is not fact and (readable_supply_plate(o) or re.search("标志|标牌|标识|立牌|挂牌|铭牌", o["text"]))
           for o in review["observations"]) or review.get("followUp", {}).get("signSeen"):
        return
    return fact, "接合器周围未见挂牌，疑似缺少现场标志，需核对固定式标志。"


def retain_fixture_clue(image, branch, review, detections):
    label = {"indoor_hydrant": DIRECTION, "water_pump_connector": SITE_SIGN}.get(branch)
    follow = review.get("followUp", {})
    if (not label or review["captureContext"] != "onsite" or review.get("error") or follow.get("error")
            or label in review["conflicts"] or label in follow.get("conflicts", [])
            or detections.get("secondary")):
        return
    check = next((c for c in review["checks"] if c["label"] == label), None)
    if not check or not (check["state"] == "uncertain" or label == DIRECTION and check["state"] == "refuted"):
        return
    if any(o.get("claim") == label for o in review.get("weakObservations", [])):
        return
    clue = _outlet(image, review, detections, check) if label == DIRECTION else _sign(review, detections)
    if clue:
        fact, text = clue
        review.setdefault("weakObservations", []).append(dict(
            id="fixture_" + fact["id"], reference=fact["id"], claim=label, text=text,
            bbox=fact["bbox"], reason="fixture_context"))
