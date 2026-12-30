"""在通道和小型消火栓箱旁补找门顶垂杆。轮廓只作疑点，不能确认门型或机械故障。"""
import re

from PIL import ImageChops, ImageStat

from backend.modules.inspection.image_evidence import (
    _open_image, candidate_regions, detail_content, normalized_box, same_subject,
)
from backend.modules.inspection.linkage import CLOSER


def _paths(gray):
    # 两侧都有亮度差的窄线，按行追踪，允许反光短暂中断，不跨越背景。
    w, h = gray.size
    sides = ImageChops.lighter(ImageChops.offset(gray, -4, 0), ImageChops.offset(gray, 4, 0))
    ridge = ImageChops.subtract(gray, sides).tobytes()
    active = {}
    for y in range(6, int(.8 * h)):
        row = ridge[y * w:(y + 1) * w]
        occupied = {}
        for m in re.finditer(rb"[\x14-\xff]+", row):
            if m.start() < 6 or m.end() >= w - 6 or m.end() - m.start() > 4:
                continue
            x = max(range(m.start(), m.end()), key=row.__getitem__)
            last = min((i for i in range(x - 2, x + 3) if i in active),
                       key=lambda i: abs(i - x) + y - active[i][-1][1], default=None)
            path = active.pop(last, [])
            path.append((x, y))
            occupied[x] = path
        for x, path in active.items():
            if y - path[-1][1] > 3:
                yield path
            elif x not in occupied:
                occupied[x] = path
        active = occupied


def _shape(gray, path):
    w, h = gray.size
    a, b = path[0]
    x, t = path[-1]
    span = t - b
    if (not max(24, .05 * h) < span < .34 * h or len(path) < .72 * span
            or abs(x - a) > .72 * span or not 12 < x < w - 12
            or not .55 * span < a < w - .55 * span or b < .6 * span or t + 16 >= h):
        return
    # 竖框、电缆直线和锯齿反光不算折臂；末端下方应有连续背景。
    bend = max(abs(px - a - (py - b) * (x - a) / span) for px, py in path)
    low, high = gray.crop((x - 8, t + 5, x + 9, t + 16)).getextrema()
    if not max(2, .03 * span) <= bend <= .30 * span or high - low > 32:
        return

    def level(y):
        band = gray.crop((a - .55 * span, y - .1 * span, a + .55 * span, y + .1 * span))
        return ImageStat.Stat(band).median[0]

    if level(b - .42 * span) - level(b + .36 * span) < 40:
        return
    xs = [i for i, _ in path]
    return dict(top=[a / w, b / h], tip=[x / w, t / h],
                bbox=[(min(xs) - 3) / w, b / h, (max(xs) + 3) / w, t / h],
                bend=round(bend, 2), size=[w, h])


def locate(image):
    gray = image.convert("L")
    gray.thumbnail((960, 960))
    if min(gray.size) < 180:
        return
    found = None
    for path in _paths(gray):
        item = _shape(gray, path)
        if item:
            if found:
                return  # 多个候选不任选其一。
            found = item
    return found


def _anchor(image, arm, detect):
    w, h = image.size
    x, y = arm["top"]
    span = (arm["tip"][1] - y) * h
    # 小目标保留两倍上下文，避免只有门扇局部纹理，看不到相接的上横框。
    if span < 96:
        span *= 2
    left, top = max(0, round(x * w - 2 * span)), round(y * h - span)
    window = (left, max(0, top), min(w, round(x * w + 2 * span)), min(h, round(y * h + 2 * span)))
    tile = image.crop(window)
    result = detect(detail_content(tile, "")[0]["image_url"]["url"], task="unified")
    matches = []
    regions = candidate_regions(result)
    for row in regions:
        a, b, r, d = row["bbox"]
        x0, x1 = [(left + v * tile.width) / w for v in (a, r)]
        y0, y1 = [(window[1] + v * tile.height) / h for v in (b, d)]
        box = [x0, y0, x1, y1]
        if row["name"] in ("防火门/顺序器", "室内消火栓/消火栓箱门") and same_subject(arm["bbox"], box):
            return
        if row["name"] not in ("防火门/门框", "防火门/门扇") or row["confidence"] < .4:
            continue
        # 整框避开中央顺序器；外开的单扇门需与上横框相接，不能借用对侧五金。
        header = None
        if row["name"] == "防火门/门扇":
            header = next((s for s in regions if s["name"] == "防火门/门框" and s["confidence"] >= .25
                           and _joins_header(row["bbox"], s["bbox"])), None)
            if not header:
                continue
        elif min(x - x0, x1 - x) > (x1 - x0) / 3:
            continue
        if (x0 <= arm["tip"][0] <= x1 and x0 <= x <= x1
                and y0 <= y <= y0 + (y1 - y0) / 4 and arm["tip"][1] <= y1):
            matches.append(dict(name=row["name"], confidence=row["confidence"], bbox=box,
                                window=window, headerInCrop=header))
    if len(matches) == 1:
        return matches[0]


def _joins_header(leaf, bar):
    a, b, x, y = leaf
    left, t, r, d = bar
    return (r - left > 3 * (d - t) and min(abs(x - left), abs(a - r)) < .12
            and abs(t - b) < .2 * (y - b))


def retain_arm_clue(source, branch, detections, review, detect):
    if (not detect or branch not in ("evacuation_passage", "indoor_hydrant")
            or review.get("captureContext") != "onsite" or review.get("error")
            or review.get("followUp", {}).get("error") or review.get("sceneDoor")
            or CLOSER in review.get("conflicts", []) or CLOSER in review.get("followUp", {}).get("conflicts", [])
            or any(c["label"] == CLOSER for c in review["checks"])
            or any(c["label"] == CLOSER for c in review.get("spatialRisks", []))):
        return
    owner = normalized_box(detections.get("subjectBox"))
    if branch == "indoor_hydrant":
        if (not owner or (owner[2] - owner[0]) * (owner[3] - owner[1]) >= .1
                or review.get("linkageReview", {}).get("locator") != {}):
            return
    image = _open_image(source)
    if image is None or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    arm = locate(image)
    if not arm or (branch == "indoor_hydrant" and same_subject(arm["bbox"], owner)):
        return
    door = _anchor(image, arm, detect)
    review["armSearch"] = dict(arm=arm, door=door)
    if not door or (branch == "indoor_hydrant" and (
            same_subject(owner, door["bbox"]) or same_subject(door["bbox"], owner))):
        return
    used = {o["id"] for o in review["observations"]}
    ref = "door_arm"
    while ref in used:
        ref += "_"
    text = "通行门上缘可见弯折细杆下垂，末端下方有空隙"
    if review.get("checkPlan", {}).get("scope"):
        review["checkPlan"]["scope"] += "、通行门"
    review["observations"].append(dict(id=ref, text=text, bbox=arm["bbox"], kind="visual",
                                       readable=False, coverage_complete=False))
    review.setdefault("spatialRisks", []).append(dict(
        label=CLOSER, category="疑似异常", level="suspected", source="spatial", facility="fire_door",
        subjectBox=door["bbox"], bbox=arm["bbox"], evidenceIds=[ref], detail="",
        description=text + "，疑似闭门器连杆脱开。", action="请核实闭门器连杆两端的连接情况。"))
