"""按实物绑定局部证据。相邻目标不能互借读数，弱证据仅触发风险复核。"""

from statistics import median

from PIL import ImageOps

from backend.modules.inspection.detail_reads import ask, record, unresolved
from backend.modules.inspection.image_evidence import (
    _open_image,
    candidate_regions,
    contains_detail,
    detail_content,
    normalized_box,
    owns_region,
)
from backend.modules.inspection.visual_claims import COVER

DIRECTION = "室内消火栓栓口方向错误"
RING = '只给出红色铸件和紧贴它的灰色金属环的相对位置。以图片为准，灰色环的中心在红色主体中心的左边left、右边right，还是正中center？忽略旁边另一个接软管的零件。仅报 JSON：{"ring":"left|right|center|unknown","connected":true或false,"text":"简述两个颜色的位置"}'
SHIELD = '检查中间的圆形探测器。是否另有半透明外罩覆盖在格栅外面？透过外罩看见的孔不等于裸露，只有红色不是证据。返回JSON：{"outer_rim":true或false,"vent":"behind|exposed|unknown","detail":"25字内写明直接可见的关系"}'


def pixels(image, box):
    return tuple(round(n * s) for n, s in zip(box, image.size * 2))


def focused(image, box, scale):
    x, y, e, f = [n * s for n, s in zip(box, image.size * 2)]
    d = max(e - x, f - y) * scale
    tile = image.crop(
        [round(z) for z in (max(x - d, 0), max(0, y - d), min(e + d, image.width), min(f + d, image.height))]
    )
    return tile.resize(tuple(round(s * 480 / max(tile.size)) for s in tile.size))


def outlet_shape(image, body, ring, *, follow_edge=False):
    """侧视的接口应明显收窄，且接口边缘与阀身相接。单独一个偏心框不够。"""
    if not contains_detail(ring, body):
        return
    x, _, e, _ = pixels(image, body)
    a, b, c, d = pixels(image, ring)
    w = e - x
    if not (c - a >= 28 and d - b >= 42 and 0.35 <= (c - a) / (d - b) <= 0.76 and c - a <= 0.52 * w):
        return
    if min(abs(a - x), abs(e - c)) > 0.12 * w or abs(a + c - x - e) < 0.4 * w:
        return
    tile = image.crop((x, b, e, d)).resize((48, 36))
    left = a + c < x + e
    if not left:
        tile = ImageOps.mirror(tile)
    p = tile.load()
    boundary = round(48 * (c - x if left else e - a) / w)
    if not 12 <= boundary <= 28:
        return

    def casting(u, v):
        r, g, b = p[u, v]
        return r - max(g, b) > 25

    def joint_contrast(v):
        edge = boundary
        if follow_edge:
            # 斜拍时弧形金属环与红色铸件的交界不是垂直线，逐行找连续红色的起点。
            edge = next((u for u in range(2, boundary + 5)
                         if all(casting(i, v) for i in range(u, u + 4))), 0)
            if edge < max(10, .6 * boundary):
                return None
        collar = [p[u, v] for u in range(2, edge)]
        neutral = sum(max(rgb) - min(rgb) < 30 for rgb in collar)
        light = [sum(rgb) / 3 for rgb in collar]
        if (
            neutral >= 0.7 * len(collar)
            and any(casting(u, v) for u in range(edge - 2, edge + 5))
            and sum(casting(u, v) for u in range(26, 43)) >= 12
        ):
            return max(light) - min(light)

    contrasts = [value for v in range(6, 30) if (value := joint_contrast(v)) is not None]
    # 弧面反光并非每行都强；跟随弧线时只用相接行的中位差，避免孤立亮点触发。
    if len(contrasts) >= 14 and (median(contrasts) > 22 if follow_edge else sum(c > 22 for c in contrasts) >= 14):
        return "left" if left else "right"


def matched_sides(side, reads):
    return (
        len(reads) == 2
        and all(r.get("connected") is True for r in reads)
        and [r.get("ring") for r in reads] == [side, "right" if side == "left" else "left"]
    )


def outlet(model, image, review, detections, usage, check):
    regions = candidate_regions(detections, limit=64)
    owner = normalized_box(detections.get("subjectBox"))
    if not owner:
        return

    def boxes(part, threshold):
        return [
            r["bbox"]
            for r in regions
            if r["name"] == "室内消火栓/" + part
            and r["confidence"] >= threshold
            and owns_region(r["bbox"], owner)
        ]

    bodies, rings = boxes("室内消火栓", 0.75), boxes("消防接口", 0.75)
    if len(bodies) != 1 or len(rings) != 1:
        return
    body, ring = bodies[0], rings[0]
    cabinets = [b for b in boxes("消火栓箱体", 0.4) if contains_detail(body, b)]
    if len(cabinets) != 1:
        return
    # 已有相反观察只在明确错绑到旁边水枪时才可重读，不能覆盖同一接口的反证。
    guns = boxes("消防水枪", 0.75)
    for o in review["observations"]:
        if o.get("claim") == DIRECTION:
            previous = normalized_box(o.get("bbox"))
            if (
                not previous
                or owns_region(previous, body)
                or owns_region(ring, previous)
                or not any(owns_region(g, previous) and not owns_region(g, body) for g in guns)
            ):
                return
    side = outlet_shape(image, body, ring)
    if not side:
        return
    views = [focused(image, body, 0.25), ImageOps.mirror(focused(image, body, 0.5))]
    reads = [ask(model, detail_content(t, RING), usage) for t in views]
    review.setdefault("hardwareReview", {})[DIRECTION] = {
        "body": body,
        "ring": ring,
        "side": side,
        "reads": reads,
    }
    if matched_sides(side, reads):
        where = "左" if side == "left" else "右"
        record(review, check, ring, f"出水接口横接在红色栓体{where}侧，端面呈窄椭圆，栓口朝{where}")
        review["observations"][-1].update(kind="visual", claim=DIRECTION)
        check["evidenceBasis"] = "side_outlet"


def hood_tint(tile):
    """只有外缘、透光区与深色孔槽同时可见才补读。排除纯色盖面和像素不足。"""
    if min(tile.size) < 48:
        return False
    p = tile.resize((32, 32)).load()

    def tint(x, y):
        r, g, b = p[x, y]
        return r - max(g, b) > 25

    return (
        all(
            sum(tint(x, y) for x in band for y in range(8, 21)) >= 16 for band in (range(1, 7), range(25, 31))
        )
        and sum(tint(x, y) and max(p[x, y][1:]) < 160 for x in range(7, 25) for y in range(13, 21)) >= 8
        and sum(min(p[x, y]) > 190 for x in range(7, 25) for y in range(6, 13)) >= 30
    )


def shield_reads(reads):
    return len(reads) == 2 and all(
        r.get("outer_rim") is True
        and r.get("vent") == "behind"
        and isinstance(r.get("detail"), str)
        and "罩" in r["detail"]
        and any(w in r["detail"] for w in ("孔", "格栅"))
        and not any(w in r["detail"] for w in ("不清", "不确定", "无法", "无外罩", "疑似", "可能"))
        for r in reads
    )


def shield(model, image, review, usage, check):
    alt = review.get("ceilingReview", {}).get("alternate") or {}
    box = normalized_box(alt.get("bbox"))
    views = alt.get("views", [])
    if not box or len(views) != 2 or any(v["raw"].get("device") != "detector" for v in views):
        return
    if all(v["raw"].get("clear") is True for v in views) or not hood_tint(image.crop(pixels(image, box))):
        return
    crops = [focused(image, box, 0.4), ImageOps.autocontrast(focused(image, box, 1.1), cutoff=1)]
    reads = [ask(model, detail_content(t, SHIELD), usage) for t in crops]
    review.setdefault("hardwareReview", {})[COVER] = {"box": box, "reads": reads}
    if shield_reads(reads):
        record(review, check, box, "相邻探测器格栅外可见透光红色边沿，是否有额外罩层需侧面复核")
        check["evidenceBasis"] = "cover_risk"
        review["observations"][-1].update(kind="visual", claim=COVER)


def inspect_bound(model, source, branch, review, detections, usage):
    label = {"indoor_hydrant": DIRECTION, "sprinkler": COVER}.get(branch)
    check = unresolved(review, label) if label else None
    if not check:
        return
    image = _open_image(source)
    if not image or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    if label == DIRECTION:
        outlet(model, image, review, detections, usage, check)
    else:
        shield(model, image, review, usage, check)
