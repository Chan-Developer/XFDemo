"""主体冲突后，只允许按门顶实物单独核验连杆，不推断整扇门或其功能。"""

import math
import re

from PIL import Image, ImageOps

from backend.modules.inspection.detail_reads import ask, unresolved
from backend.modules.inspection.image_evidence import (
    _open_image,
    candidate_regions,
    detail_content,
    normalized_box,
    review_box,
    same_subject,
)
from backend.modules.inspection.linkage import CLOSER, LOCATE
from backend.modules.inspection.observed_risks import observation_findings

ARM_CONTACT = '只看门扇与上框之间的闭门器。找出两段金属折臂与中间转轴，沿杆两头追踪到上框和门扇，不评判功能。分别判断上框端、门扇端是与对应结构相接(attached)、有可见空隙或悬空(free)、无法看清(unknown)。只看可见接合部，不推测隐藏螺丝；末端在画外或被遮挡不能确认时填unknown。另判肘节是否连接，连杆有无可见断裂、脱开。输出一行JSON：{"shape":"arm|wire|bar|unknown","upper":"attached|free|unknown","lower":"attached|free|unknown","elbow":"joined|broken|unknown","broken":true或false或null,"note":"两端各接何物，20字以内"}。'

CONTACT = '图里是门上缘附近的一小块。仅核对可见的金属连杆与两端的接触。区分线缆、独立一段的拨杆和两节刚性折臂。末端若到达画外或被遮挡，看不见接触点，请明确填unknown；悬空要求端点周围有可见空隙。仅输出JSON：{"shape":"arm|wire|bar|unknown","upper":"attached|free|unknown","lower":"attached|free|unknown","elbow":"joined|broken|unknown","broken":true或false或null,"end":[x,y],"note":"末端与门扇或框的接触情况"}。end 填远离上框安装处的末端位置，当前图0到1000，不确定填null。broken表示杆件或连接脱断。'
IDENTITY = '只描述门扇侧边上方的五金。追踪从金属安装座出发的细长部件。有无刚性杆、铰接或弯折、下端与背景之间的独立轮廓？排除软线、门框直线、单只挂钩和中央顺序器。不要把向下倾斜当成脱落。输出 JSON：{"object":"闭门器连杆|电线|挂钩|其他|不明","base":"固定座可辨|不明","end":"连接|与门面间有空隙|画外|不清","detail":"看得清的形状"}。'


def _crop(image, box):
    window = [round(min(max(v, 0), 1) * s) for v, s in zip(box, image.size * 2)]
    tile = image.crop(window)
    return tile, [v / s for v, s in zip(window, image.size * 2)]


def _views(model, tile, prompt, usage):
    if min(tile.size) < 300:
        tile = tile.resize((tile.width * 3, tile.height * 3), Image.Resampling.LANCZOS)
    return [ask(model, detail_content(v, prompt), usage) for v in (tile, ImageOps.mirror(tile))]


def _pair(regions):
    def boxes(part):
        return sorted(
            r["bbox"]
            for r in regions
            if r["name"].startswith("防火门/") and r["name"].endswith(part) and r["confidence"] >= 0.65
        )

    leaves, arms, frames = boxes("门扇"), boxes("闭门器"), boxes("门框")
    if len(leaves) != 2 or len(arms) != 2 or len(frames) != 1:
        return
    a, b, c, d = frames[0]
    if c - a < 0.35 or d - b < 0.25 or leaves[0][2] > leaves[1][0]:
        return
    for leaf, arm, edge in zip(leaves, arms, (a, c)):
        x, y, u, v = arm
        if not (
            x - 0.04 <= edge <= u + 0.04
            and y - 0.09 <= leaf[1] <= v + 0.09
            and b <= v <= b + 0.5 * (d - b)
            and x <= leaf[2]
            and u >= leaf[0]
        ):
            return
    if arms[0][2] < arms[1][0]:
        return arms


def _connected(rows):
    return (
        len(rows) == 2
        and any(r.get("shape") == "arm" for r in rows)
        and all(
            r.get("shape") in ("bar", "arm")
            and r.get("upper") == "attached"
            and r.get("lower") == "attached"
            and r.get("elbow") == "joined"
            and r.get("broken") is False
            for r in rows
        )
    )


def review_pair(model, source, review, detections, usage):
    """同一门框的左右闭门器逐一复核。只排除可见破损，不推断闭门功能。"""
    check = unresolved(review, CLOSER)
    owner = normalized_box(detections.get("subjectBox"))
    if not check or not owner or CLOSER in review.get("hardwareReview", {}):
        return
    if any(row["label"] == CLOSER for row in observation_findings(review)):
        return
    arms = _pair(candidate_regions(detections, limit=64))
    if not arms or not all(same_subject(arm, owner) for arm in arms):
        return
    image = _open_image(source)
    if image is None or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    audit = {"arms": arms, "contact": [], "windows": [], "reason": "unconfirmed_endpoints"}
    review.setdefault("hardwareReview", {})[CLOSER] = audit
    for l, t, r, b in arms:
        w, h = r-l, b-t
        if w*image.width < 96 or h*image.height < 48:
            return
        # 保留门扇上沿和横梁。只看杆件框时两处接点往往刚好在框外。
        tile, box = _crop(image, [l-.8*w, t-1.4*h, r+.8*w, b+1.65*h])
        tile.thumbnail((720, 720), Image.Resampling.LANCZOS)
        rows = _views(model, tile, ARM_CONTACT, usage)
        audit["windows"].append(box)
        audit["contact"].append(rows)
        if not _connected(rows) or any(
                not isinstance(row.get("note"), str) or not row["note"].strip()
                or re.search("画外|遮挡|不清|无法|悬空|断裂|脱开|疑似|可能|不明", row["note"]) for row in rows):
            return
    refs = []
    for side, box in zip(("左", "右"), arms):
        ref = "paired_closer_" + str(len(review["observations"]))
        while any(o["id"] == ref for o in review["observations"]):
            ref += "_"
        review["observations"].append(dict(
            id=ref, claim=CLOSER, kind="visual", readable=True, coverage_complete=False, bbox=box,
            text=f"{side}侧闭门器连杆两端与门框、门扇相接，肘节连续，未见明显断裂"))
        refs.append(ref)
    check.update(state="refuted", evidence_ids=refs)
    audit["reason"] = None


def _tip(rows):
    result = []
    for i, r in enumerate(rows):
        end = r.get("end")
        if (
            r.get("shape") not in ("arm", "bar")
            or r.get("upper") != "attached"
            or r.get("lower") != "free"
            or not isinstance(end, list)
            or len(end) != 2
            or not all(type(v) is int and 0 < v < 1000 for v in end)
        ):
            return
        result.append(((1000 - end[0] if i else end[0]) / 1000, end[1] / 1000))
    if len(result) == 2 and math.dist(*result) <= 0.06:
        return [sum(q) / 2 for q in zip(*result)]


def _free_trace(tile, tip):
    """在原像素核对向下的窄亮杆：需有折向、端点后留空。长直门框不计。"""
    gray = tile.convert("L")
    gray.thumbnail((320, 320))
    w, h = gray.size
    x, y = round(w * tip[0]), round(h * tip[1])
    if min(w, h) < 96 or not (0.25 * h < y < h - 14 and 12 < x < w - 12):
        return None
    pic = gray.load()

    def ridge(xx, yy):
        if not 5 <= xx < w - 5:
            return 0
        return pic[xx, yy] - max(pic[xx - 4, yy], pic[xx + 4, yy])

    if any(ridge(xx, yy) > 25 for xx in range(x - 5, x + 6) for yy in range(y + 7, y + 14)):
        return None
    # 亮线围绕模型给出的自由端向上追踪。允许小范围反光中断，不跨到背景。
    cx = x
    points = []
    for yy in range(y + 3, max(0, y - int(0.55 * h)), -1):
        radius = 6 if not points else 2
        xx = max(range(cx - radius, cx + radius + 1), key=lambda k: ridge(k, yy))
        if ridge(xx, yy) >= 20:
            cx = xx
            points.append((xx, yy))
        elif (points and points[-1][1] - yy >= 4) or (not points and yy < y - 4):
            break
    if len(points) < max(26, 0.16 * h):
        return None
    low, high = points[0], points[-1]
    height = low[1] - high[1]
    if not (
        0.16 * h <= height <= 0.5 * h
        and len(points) > 0.72 * height
        and 0.12 * height <= abs(low[0] - high[0]) <= height
    ):
        return None
    offset = max(abs(px - low[0] - (low[1] - py) * (high[0] - low[0]) / height) for px, py in points)
    if offset >= max(2, 0.055 * height):
        return {"tip": low, "base": high, "size": [w, h], "length": height, "bend": round(offset, 2)}


def _lintel(image, frame, owner):
    """只在模型给出的通行门附近对齐连续横框，不用吊顶设备框替代门框。"""
    gray = image.convert("L")
    gray.thumbnail((640, 800))
    w, h = gray.size
    l, t, r, b = frame
    if (r - l) * image.width < 96 or (b - t) * image.height < 240 or t <= owner[3]:
        return None
    pixels = gray.load()
    best = None
    for y in range(max(6, round(max(owner[3], t - 0.16) * h)), min(h - 3, round(min(t + 0.16, b) * h))):
        start = last = None
        for x in range(0, w, 2):
            if pixels[x, y - 6] - pixels[x, y + 3] < 60:
                continue
            if last is None or x - last > max(6, 0.024 * w):
                start = x
            last = x
            span = x - start
            if span < 0.40 * w or span < 0.52 * (r - l) * w or span > 2.4 * (r - l) * w:
                continue
            if min(r, x / w) - max(l, start / w) < 0.65 * min(r - l, span / w):
                continue
            if not best or span > best[0]:
                best = (span, start, y, x)
    if not best:
        return None
    span, x, y, u = best
    return [x / w, y / h, u / w, b]


def _snap_trace(tile, tip):
    """只在两次读数共同指向的端点附近吸附到原图亮线，不能跨侧搜索。"""
    traces = []
    for dy in (0, -0.02, 0.02, -0.04, 0.04):
        for dx in (0, -0.02, 0.02, -0.04, 0.04):
            trace = _free_trace(tile, (tip[0] + dx, tip[1] + dy))
            if trace:
                x, y = trace["tip"]
                a, b = trace["size"]
                if math.dist((x / a, y / b), tip) <= 0.06 and abs(trace["base"][1] / b - 0.20) < 0.12:
                    traces.append(trace)
    return max(traces, key=lambda v: v["length"], default=None)


def _recover_free(model, image, owner, usage):
    loc = ask(model, detail_content(image, LOCATE), usage)
    frame = review_box(loc.get("frame"), "norm1000")
    if (
        not frame
        or loc.get("pedestrian_door") is not True
        or same_subject(owner, frame)
        or same_subject(frame, owner)
    ):
        return
    anchor = _lintel(image, frame, owner)
    if not anchor:
        return
    l, t, r, b = anchor
    if (r - l) * image.width < 180 or (b - t) * image.height < 240 or t <= owner[3]:
        return
    w = (r - l) * 0.70
    h = w * image.width / image.height
    for side, u in zip(("左", "右"), (l, r)):
        tile, box = _crop(image, [u - w * 0.5, t - 0.20 * h, u + w * 0.5, t + 0.73 * h])
        rows = _views(model, tile, CONTACT, usage)
        tip = _tip(rows)
        if not tip:
            continue
        trace = _snap_trace(tile, tip)
        if not trace:
            continue
        verify = _views(model, tile, IDENTITY, usage)
        if all(
            v.get("object") == "闭门器连杆"
            and v.get("base") == "固定座可辨"
            and v.get("end") == "与门面间有空隙"
            for v in verify
        ):
            return {
                "state": "supported",
                "boxes": [box],
                "texts": [f"{side}侧闭门器连杆从固定座垂下，末端悬空，未与门扇或门框相连"],
                "audit": {
                    "locator": loc,
                    "lintel": anchor,
                    "contact": rows,
                    "outline": trace,
                    "identity": verify,
                },
            }


def recover(model, source, detections, meta, usage):
    if meta.get("error") != "unresolved_facility_conflict":
        return
    conflict = meta.get("conflict") or {}
    kind = conflict.get("candidateType")
    owner = normalized_box((meta.get("grounding") or {}).get("bbox"))
    if not owner or kind not in ("fire_door", "fire_detector"):
        return
    regions = candidate_regions(detections, limit=64)
    image = _open_image(source)
    if image is None or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    if kind == "fire_detector":
        # 小型顶装设备只触发查找独立通行门，不将设备框用作连杆证据。
        if (
            conflict.get("initialType") == conflict.get("reviewedType") == kind
            and (owner[2] - owner[0]) * (owner[3] - owner[1]) < 0.08
            and owner[3] < 0.5
            and any(r["name"].endswith("/点型火灾探测器") and r["confidence"] >= 0.65 for r in regions)
        ):
            return _recover_free(model, image, owner, usage)
        return
    arms = _pair(regions)
    if not arms or conflict.get("initialType") != "evacuation_passage":
        return
    views = []
    for l, t, r, b in arms:
        w, h = r - l, b - t
        if w * image.width < 96 or h * image.height < 48:
            return
        tile, _ = _crop(image, [l - 0.38 * w, t - 0.7 * h, r + 0.38 * w, b + 0.7 * h])
        rows = _views(model, tile, CONTACT, usage)
        if not _connected(rows):
            return
        views.append(rows)
    return {
        "state": "refuted",
        "boxes": arms,
        "texts": [f"{s}侧闭门器连杆连续，肘节及连接处未见明显断裂或脱开" for s in ("左", "右")],
        "audit": {"arms": arms, "contact": views},
    }
