"""门扇侧边及成排转换开关的局部复核，不能用一个开关排除其他开关的风险。"""

import itertools
import re
from statistics import median

from PIL import Image, ImageOps

from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.detail_reads import ask, record, unresolved
from backend.modules.inspection.image_evidence import (
    _open_image,
    candidate_regions,
    detail_content,
    owns_region,
)
from backend.modules.inspection.water_supply import MODE

EDGE = "防火门门扇或门框可见破损"
EDGE_PROMPT = "只看这扇门的侧边。逐项核对金属板与门芯。掉漆、划痕、胶带、门缝和铰链不能当成门板破损。只返回 JSON：edge 为是否能看清门扇侧边的布尔值，gap 为是否有门扇金属面板起翘分离或开裂的布尔值，core 为是否有内部填充材料明显外露的布尔值，detail 填20字以内肉眼依据。不明确则填null。"
MODE_PROMPT = "看图中央的转换开关。只读开关本身，不按面板灯、颜色、相邻铭牌猜测。按左中右依次抄录三个刻度（原样保留数字和备用字样）。凸起长柄的尾部不是指针，要找到实际箭头或指示尖端。如果文字或尖端无法辨认，对应值写空字符串。只报 JSON 对象：marks 是三个字符串的数组，pointer 为指示尖端对准的那一项原文，tip 为尖端位置（左、中、右或空字符串），feature 为尖端形状的简短描述。"


def door_gap(rows):
    return len(rows) == 2 and all(all(row.get(k) is True for k in ("edge", "gap", "core")) for row in rows)


def manual_index(rows):
    if len(rows) != 2:
        return False
    for row in rows:
        marks = row.get("marks")
        if (
            not isinstance(marks, list)
            or len(marks) != 3
            or not all(isinstance(m, str) and m for m in marks)
            or marks[1] != "手动"
            or row.get("tip") != "中"
            or row.get("pointer") != "手动"
            or "自动" not in marks[0]
            or "备用" not in marks[2]
            or marks != rows[0]["marks"]
        ):
            return False
    return True


def crops(image, box):
    x, y, e, f = [n * s for n, s in zip(box, image.size * 2)]
    for pad in (0.1, 0):
        edges = (
            max(0, x - pad * (e - x)),
            max(0, y - pad * (f - y)),
            min(image.width, e + pad * (e - x)),
            min(image.height, f + pad * (f - y)),
        )
        tile = image.crop([round(v) for v in edges])
        if not pad:
            tile = ImageOps.autocontrast(tile, cutoff=1)
        yield tile.resize(tuple(round(v * 600 / max(tile.size)) for v in tile.size), Image.Resampling.LANCZOS)


def blue_tip(image, box):
    # 只对上方刻度、蓝色凸起尖端明确的旋钮补读；不从长柄方向推断。
    tile = image.crop([round(v * s) for v, s in zip(box, image.size * 2)])
    if min(tile.size) < 72:
        return False
    p = tile.resize((64, 64)).load()

    def blue(x, y):
        r, g, b = p[x, y]
        return b - max(r, g) > 26

    for y in range(7, 25):
        xs = [x for x in range(8, 56) if blue(x, y)]
        if len(xs) < 3:
            continue
        mid = round(sum(xs) / len(xs))
        return (
            15 <= y <= 23
            and 20 <= mid <= 42
            and max(xs) - min(xs) < 8
            and all(sum(blue(x, v) for x in range(mid - 7, mid + 8)) >= 6 for v in range(y + 4, y + 12))
        )
    return False


def _central_peak(tile):
    """核对上缘收尖轮廓和上方三组刻字，仅用于提示复查。"""
    p = tile.convert("L").resize((96, 96)).load()
    background = median(p[x, y] for x in range(12, 84) for y in range(10, 25))
    if background < 90:
        return None
    # 从握柄上部向上追踪暗区，尖端必须窄于根部，不能是横框或圆孔。
    bounds = []
    for y in range(34, 14, -1):
        xs = [x for x in range(18, 78) if p[x, y] < background * .5]
        if not xs:
            break
        if len(xs) != xs[-1] - xs[0] + 1:
            return None
        bounds.append((xs[0], xs[-1]))
    if not 7 <= len(bounds) <= 16:
        return None
    left, right = bounds[-1]
    mid = (left + right) / 2
    top = 35 - len(bounds)
    if (right - left > 5 or not 38 <= mid <= 58
            or not (bounds[-6][0] <= left - 3 and bounds[-6][1] >= right + 3)):
        return None
    # 中间一组的墨迹与边缘两组之间均须留白，拒绝无刻度、连排文字及错位。
    ink = [x for x in range(14, 82)
           if sum(p[x, y] < background * .75 for y in range(top - 9, top)) >= 2]
    groups = []
    for x in ink:
        if not groups or x - groups[-1][-1] > 4:
            groups.append([])
        groups[-1].append(x)
    if len(groups) != 3 or any(len(g) < 4 for g in groups):
        return None
    a, b = groups[1][0], groups[1][-1]
    if a <= mid <= b and b - a <= 20:
        return {"tip": [mid, top], "scaleSpans": [[g[0], g[-1]] for g in groups]}


def disputed_index(image, box, rows):
    if len(rows) != 2 or any(not isinstance(r, dict) for r in rows):
        return None
    marks = rows[0].get("marks")
    if (not isinstance(marks, list) or len(marks) != 3 or marks[1] != "手动"
            or not all(isinstance(s, str) for s in marks)
            or not re.fullmatch(r"(?:[1-9]\d?[#号]泵?)?自动", marks[0])
            or not re.fullmatch(r"(?:[1-9]\d?[#号]泵?)?备用", marks[2])):
        return None
    if not all(r.get("marks") == marks and r.get("tip") in ("左", "右")
               and r.get("pointer") == marks[0 if r["tip"] == "左" else 2]
               and isinstance(r.get("feature"), str)
               and re.search("圆孔|凹孔|螺钉|螺丝", r["feature"])
               and not re.search("箭头|尖端|三角|标线|未见|无孔|不是", r["feature"]) for r in rows):
        return None
    tile = image.crop([round(v * s) for v, s in zip(box, image.size * 2)])
    if min(tile.size) < 72:
        return None
    return _central_peak(tile)


def inspect_edges(model, source, branch, review, detections, usage):
    label = {"water_supply": MODE, "fire_door": EDGE}.get(branch)
    if (
        not label
        or review.get("captureContext") != "onsite"
        or review.get("error")
        or review.get("followUp", {}).get("error")
    ):
        return
    check = unresolved(review, label)
    if not check:
        return
    regions = candidate_regions(detections, limit=64)
    if label == MODE:
        panels = [v for v in review.get("stateReadings", []) if v["part"] == "控制柜"]
        if len(panels) != 1:
            return
        row = panels[0].get("raw") or {}
        if (
            row.get("service") not in (None, "unknown", "normal")
            or row.get("auto_light") == "on"
            or row.get("pointer") not in (None, "unknown")
            or row.get("pointer_text") not in (None, "", "unknown")
        ):
            return
        boxes = sorted(
            r["bbox"]
            for r in regions
            if r["name"].endswith("手动自动状态转换开关")
            and r["confidence"] >= 0.7
            and owns_region(r["bbox"], panels[0]["bbox"])
        )
        if (
            len(boxes) != 3
            or max(b[1] for b in boxes) >= min(b[3] for b in boxes)
            or any(a[2] >= b[0] for a, b in itertools.pairwise(boxes))
        ):
            return
        prompt = MODE_PROMPT
    else:
        # 初检只看见漆损还不能报结构破损，必须在同一扇门上重查。
        clues = [
            o["bbox"]
            for o in review["observations"]
            if o.get("claim") == EDGE and o.get("bbox") and "破损" in o["text"] and "剥落" in o["text"]
        ]
        boxes = [
            r["bbox"]
            for r in regions
            if r["name"] == "防火门/门扇"
            and r["confidence"] >= 0.75
            and any(owns_region(r["bbox"], b) for b in clues)
        ]
        if not 1 <= len(boxes) <= 2:
            return
        prompt = EDGE_PROMPT
    image = _open_image(source)
    if image is None or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    for box in boxes:
        if label == MODE and not blue_tip(image, box):
            continue
        if label == EDGE and min((box[2] - box[0]) * image.width, (box[3] - box[1]) * image.height) < 48:
            continue
        rows = [ask(model, detail_content(t, prompt), usage) for t in crops(image, box)]
        audit = review.setdefault("instrumentReview", {}).setdefault(
            label, {"method": "edge_detail", "windows": []}
        )
        audit["windows"].append({"bbox": box, "reads": rows})
        if label == EDGE and door_gap(rows):
            record(review, check, box, "门扇侧边破损，面板与门芯分离，填充物外露")
            review["observations"][-1].update(kind="visual", claim=label)
            return
        if label == MODE and manual_index(rows):
            record(review, check, box, "一处泵柜转换开关尖端指向中间手动挡")
            return
        if (label == MODE and is_local_q4(model) and row.get("device") == "pump_panel"
                and not review.get("selectorRead") and not review.get("bankSelectors")):
            peak = disputed_index(image, box, rows)
            if peak and not any(re.search("检修|维护中|试验中|停用", o["text"])
                                for o in review["observations"] + review.get("weakObservations", [])):
                audit["windows"][-1]["peak96"] = peak
                review.setdefault("weakObservations", []).append(dict(
                    id="selector_peak_" + str(len(audit["windows"])), claim=MODE, bbox=box,
                    text="一处旋钮上缘尖端疑似对准中间手动挡，与凹孔位置不一致",
                    reason="disputed_index",
                ))
