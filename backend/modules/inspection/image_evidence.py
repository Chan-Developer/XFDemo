"""Bounded image context shared by routing and final evidence review."""
from __future__ import annotations

import base64
import io
import json
import math
from contextlib import contextmanager
from contextvars import ContextVar

from PIL import Image


def detail_content(im, prompt):
    view = im.copy()
    view.thumbnail((1120, 1120), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    view.save(buf, "JPEG", quality=94)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    return [{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": prompt}]


def normalized_box(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value):
        return None
    box = [float(v) for v in value]
    if not all(math.isfinite(v) and 0 <= v <= 1 for v in box):
        return None
    return box if box[0] < box[2] and box[1] < box[3] else None


def review_box(box, units):
    """只转换显式声明的千分制，不按图像尺寸猜测单位。"""
    if units == "norm1000":
        if not isinstance(box, list) or not all(type(v) is int and 0 <= v <= 1000 for v in box):
            return None
        box = [v / 1000 for v in box]
    elif units not in (None, "norm1"):
        return None
    return normalized_box(box)


def same_subject(box, anchor):
    """细部允许落在主体内，不能引用旁边物体或覆盖整张图的泛化框。"""
    x1, y1, x2, y2 = box
    a, b, c, d = anchor
    overlap = max(0, min(x2, c) - max(x1, a)) * max(0, min(y2, d) - max(y1, b))
    return overlap >= 0.4 * (x2 - x1) * (y2 - y1)


def owns_region(box, anchor):
    """中心必须在框内。局部补核允许裁剪带一圈背景，不能跨到相邻部件。"""
    x, y, r, b = box
    left, top, right, bottom = anchor
    overlap = max(0, min(r, right)-max(x, left)) * max(0, min(b, bottom)-max(y, top))
    padded = contains_detail(anchor, box) and same_subject(box, anchor)
    return (left <= (x+r)/2 <= right and top <= (y+b)/2 <= bottom
            and (overlap > .5 * (r-x) * (b-y) or padded))


def unique_owner(box, owners):
    """相邻同型部件按实例归属；横跨两个部件的证据不替任何一方作证。"""
    hits = [i for i, owner in enumerate(owners) if owns_region(box, owner)]
    return hits[0] if len(hits) == 1 else None


def hinged_door(box, anchor, regions):
    """箱门打开后在箱体外。要求同一立边、垂直对齐、唯一箱体和独立门框定位。"""
    cabinets = [r["bbox"] for r in regions if r["name"] == "室内消火栓/消火栓箱体"]
    doors = [r["bbox"] for r in regions if r["name"] == "室内消火栓/消火栓箱门"]
    if len(cabinets) != 1 or not contains_detail(cabinets[0], anchor) or not contains_detail(anchor, cabinets[0]):
        return False
    idx = unique_owner(box, doors)
    if idx is None or not contains_detail(doors[idx], box):
        return False
    x, y, r, b = doors[idx]
    left, top, right, bottom = cabinets[0]
    overlap = min(bottom, b) - max(top, y)
    return (overlap >= .75 * max(bottom-top, b-y)
            and min(abs(right-x), abs(left-r)) <= .1 * min(right-left, r-x))


def candidate_regions(result: dict | None, include_review: bool = False, *, limit=24) -> list[dict]:
    candidates = []
    rows = list((result or {}).get("detections") or [])
    if include_review:
        rows.extend((result or {}).get("reviewCandidates") or [])
    for item in rows:
        only = item.get("reviewOnly") is True
        if only and not include_review:
            continue
        box = normalized_box(item.get("bboxNorm"))
        name = str(item.get("className") or item.get("label") or "")
        try:
            confidence = float(item.get("confidence", 0))
        except (TypeError, ValueError):
            continue
        floor = 0.12 if only else (0.17 if item.get("viewVotes") in (1, 2) else 0.20)
        if not box or not name or not math.isfinite(confidence) or confidence < floor:
            continue
        box = normalized_box([round(v, 4) for v in box])
        if not box:
            continue
        candidates.append({"name": name, "bbox": box, "confidence": round(confidence, 4),
                           **({"reviewOnly": True} if only else {})})
    candidates.sort(key=lambda item: item["confidence"], reverse=True)
    # Keep distinct component types ahead of repeated instances of one class.
    seen, distinct, repeated = set(), [], []
    for item in candidates:
        (repeated if item["name"] in seen else distinct).append(item)
        seen.add(item["name"])
    return (distinct + repeated)[:limit]


def inspection_focus(result, branch):
    """识别框可能只覆盖阀体；仅用同一阀组的整机框补充取图范围，不改主体或证据坐标。"""
    anchor = normalized_box(result.get("subjectBox"))
    if branch != "wet_alarm_valve" or not anchor:
        return result
    groups = [r["bbox"] for r in candidate_regions(result)
              if r["name"] == "湿式自动喷水灭火系统/湿式报警阀组" and r["confidence"] >= .7
              and contains_detail(anchor, r["bbox"])]
    if len(groups) != 1:
        return result
    return {**result, "focusBox": groups[0]}


def contains_detail(box, owner):
    """要求中心落在主体内且至少八成面积归属该主体，避免借用相邻实例。"""
    x, y, r, b = box
    left, top, right, bottom = owner
    intersection = max(0, min(r, right)-max(x, left)) * max(0, min(b, bottom)-max(y, top))
    return (left <= (x+r)/2 <= right and top <= (y+b)/2 <= bottom
            and intersection >= .8 * (r-x) * (b-y))


def cabinet_hydrant(regions, subject):
    """同箱同阀的成组证据才触发复核，不拼接邻柜的接口和手轮。"""
    for valve in regions:
        body = valve["bbox"]
        if valve["name"] != "室内消火栓/室内消火栓" or not owns_region(body, subject):
            continue
        inside = any(r["name"] == "室内消火栓/消火栓箱体" and owns_region(body, r["bbox"])
                     for r in regions)
        parts = {r["name"] for r in regions if owns_region(r["bbox"], body)}
        if inside and {"室内消火栓/消防接口", "室内消火栓/消火栓手轮"} <= parts:
            return body
    return None


def conflicting_facility_evidence(branch: str, subject_box, result: dict | None) -> str | None:
    """Only flag coherent rival components at the selected subject's location.

    This does not select a class: it requires a separate image-based resolution.
    """
    subject = normalized_box(subject_box)
    if not subject:
        return None

    def overlaps(box):
        intersection = max(0, min(box[2], subject[2]) - max(box[0], subject[0])) * max(
            0, min(box[3], subject[3]) - max(box[1], subject[1]))
        smaller = min((box[2] - box[0]) * (box[3] - box[1]),
                      (subject[2] - subject[0]) * (subject[3] - subject[1]))
        return intersection / smaller >= 0.5

    regions = [r for r in candidate_regions(result) if r["confidence"] >= 0.65]
    if branch == "fire_detector":
        detectors = [r for r in regions if r["name"] == "火灾自动报警系统/点型火灾探测器"]
        if detectors and not any(overlaps(r["bbox"]) for r in detectors):
            return branch  # Same class name, but the VLM is describing a different object.
    names = {r["name"] for r in regions if overlaps(r["bbox"])}
    # 整图管线易掩盖唯一的喷头特写。只触发同位置复读，不用检测置信度代替身份确认。
    if branch == "water_supply" and regions and all("/洒水喷头/" in r["name"] for r in regions):
        if any(r["confidence"] >= .8 and overlaps(r["bbox"]) for r in regions):
            return "sprinkler"
    if branch == "evacuation_passage" and "防火门/门扇" in names:
        # 近景门组可能被出口灯带偏；背景小门、单个普通闭门器均不触发。
        for r in regions:
            x, y, right, bottom = r["bbox"]
            if (r["name"] != "防火门/门框" or not overlaps(r["bbox"])
                    or (right - x) * (bottom - y) < .18):
                continue
            header = [max(0, x-.06), max(0, y-.06), min(1, right+.06), y+.48*(bottom-y)]
            hardware = {p["name"] for p in regions if owns_region(p["bbox"], header)}
            if ({"防火门/顺序器", "防火门/常闭式防火门闭门器"} <= hardware
                    and any(p["name"] == "防火门/门扇" and overlaps(p["bbox"])
                            and p["bbox"][3] > header[3] and abs(p["bbox"][1]-y) < .2
                            and p["bbox"][0] <= right+.04 and p["bbox"][2] >= x-.04 for p in regions)):
                return "fire_door"
    # 喷头和探测器均为小目标，只比较同一位置上的强候选，不让远处其他设备改写路由。
    if branch == "sprinkler" and "火灾自动报警系统/点型火灾探测器" in names:
        return "fire_detector"
    if branch == "fire_detector" and any("/洒水喷头/" in name for name in names):
        return "sprinkler"
    connector = {"消防水泵接合器/本体", "消防水泵接合器/消防接口"}
    if (branch == "water_pump_connector" and not names.intersection(connector)
            and cabinet_hydrant(regions, subject)):
        return "indoor_hydrant"
    pipe_valve = {"消防供水设施/管网蝶阀", "消防供水设施/消防给水管道"}
    # 两根带阀立管不是两个接合器接口。只触发重看，不直接用检测框改判。
    if branch == "water_pump_connector" and pipe_valve <= names and not names.intersection(connector):
        return "water_supply"
    if branch == "water_supply" and connector <= names and not names.intersection(pipe_valve):
        return "water_pump_connector"
    outdoor = {"室外消火栓/消火栓栓体", "室外消火栓/消防接口"}
    supply = {"消防供配电/消防设备控制柜", "消防供水设施/水泵控制柜/手动自动状态转换开关"}
    alarm = {"火灾自动报警系统/火灾报警控制器", "火灾自动报警系统/火灾报警控制器/报警控制器显示器"}
    for selected, alternative, required in (
        ("outdoor_hydrant", "water_pump_connector", connector),
        ("water_pump_connector", "outdoor_hydrant", outdoor),
        ("fire_alarm_controller", "water_supply", supply),
        ("water_supply", "fire_alarm_controller", alarm),
    ):
        if branch == selected and required <= names:
            return alternative
    return None


_decoded = ContextVar("inspection_image", default=None)


@contextmanager
def image_session():
    """只在同一请求内复用原始 RGB 像素，退出即释放，避免跨用户缓存。"""
    cache = {}
    token = _decoded.set(cache)
    try:
        yield
    finally:
        _decoded.reset(token)
        for original in cache.values():
            original.close()


def _open_image(image: str):
    if not image.startswith("data:"):
        return None
    cache = _decoded.get()
    if cache is not None and image in cache:
        return cache[image]
    try:
        with Image.open(io.BytesIO(base64.b64decode(image.partition(",")[2], validate=True))) as original:
            rgb = original.convert("RGB")
        if cache is not None and not cache:
            cache[image] = rgb
        return rgb
    except (ValueError, OSError, Image.DecompressionBombError):
        return None


def dial_crops(image: str, regions: list[dict]):
    """表盘单独阅读，不在裁剪图上叠字、绘框或传入上次读数。"""
    original = _open_image(image)
    if original is None:
        return
    w, h = original.size
    for region in regions:
        x, y, right, bottom = region["bbox"]
        width, height = (right - x) * w, (bottom - y) * h
        if min(width, height) < 32:
            continue
        margin = max(width, height) * 0.15
        crop = original.crop((max(0, round(x * w - margin)), max(0, round(y * h - margin)),
                              min(w, round(right * w + margin)), min(h, round(bottom * h + margin))))
        crop.thumbnail((700, 700))
        if max(crop.size) < 420:
            size = tuple(round(a * 420 / max(crop.size)) for a in crop.size)
            crop = crop.resize(size, Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=95)
        yield region["bbox"], "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def crop_window(item, size, close_up):
    width, height = size
    x1, y1, x2, y2 = item["bbox"]
    margin = 8
    if close_up and item["name"].endswith(("保险装置", "灯具", "主体复核区域")):
        margin = max(8, round(.3 * max((x2-x1)*width, (y2-y1)*height)))
    if close_up and item["name"].endswith(("报警管路", "报警管路控制阀", "进水口控制阀", "出水口控制阀")):
        margin = max(8, round(.65 * max((x2-x1)*width, (y2-y1)*height)))
    return [max(0, int(x1 * width) - margin), max(0, int(y1 * height) - margin),
            min(width, math.ceil(x2 * width) + margin), min(height, math.ceil(y2 * height) + margin)]


def image_review_content(image: str, prompt: str, result: dict | None = None, *, include_review=False,
                         checks=None, close_up=False, views=None, shown=None, locked=False, ordered=False,
                         local_coordinates=False) -> list[dict]:
    regions = candidate_regions(result, include_review)
    if checks is not None:
        # 只把该主体、该检查项的候选作为局部提示；原始全图始终保留。
        source = result or {}
        anchor = normalized_box(source.get("focusBox") or source.get("subjectBox"))
        owners = {name: item.get("subjectBox", anchor) for item in checks for name in item["components"]}
        regions = [r for r in regions if r["name"] in owners
                   and (not owners[r["name"]] or same_subject(r["bbox"], owners[r["name"]]))]
        # 第二设备可以由原图独立识别。没有组件候选时也提供其原图裁剪，不伪造检测分数。
        extra = next((item["subjectBox"] for item in checks if "subjectBox" in item), None)
        if extra:
            regions.insert(0, {"name": "第二设备", "bbox": extra})
        if locked:
            # 按已确认的设备框取图，低分组件和同位置的第二设备框不重复占用视图。
            for ref, box in (("第二设备", extra), ("主体复核区域", anchor)):
                if not box or max(box[2]-box[0], box[3]-box[1]) >= .18:
                    continue
                regions = [r for r in regions if not (
                    same_subject(box, r["bbox"]) and same_subject(r["bbox"], box))]
                regions.insert(0, {"name": ref, "bbox": box})
        if "supplyRegions" in (result or {}):
            # 原图定位是核验线索，不伪造 YOLO 置信度或修改前端检测框数量。
            regions = [{"name": r["part"], "bbox": r["bbox"]} for r in result["supplyRegions"]
                       if r["part"] in owners]
            regions.sort(key=lambda r: r["name"] not in ("控制阀", "压力表", "控制柜"))
        elif close_up and anchor and any(not c["components"] and "subjectBox" not in c for c in checks):
            # 漏检时给出同一设备的上下文裁剪，不能把候选框为空当成缺失证据。
            if not any(r["bbox"] == anchor for r in regions) and max(anchor[2]-anchor[0], anchor[3]-anchor[1]) < .95:
                regions.insert(0, {"name": "主体复核区域", "bbox": anchor})
    if views is not None:
        regions = views
    hints = [{k: v for k, v in region.items() if k != "window"} for region in regions]
    text = prompt + "\n候选区域（可能误检；不可直接当作事实）：" + json.dumps(hints, ensure_ascii=False)
    if any(item.get("reviewOnly") for item in regions):
        text += "标记reviewOnly的区域仅供定向回看，未从原图确认不得认定存在、缺失或异常。"
    parts = [{"type": "image_url", "image_url": {"url": image}}, {"type": "text", "text": text}]
    if not regions:
        return parts
    original = _open_image(image)
    if original is None:
        return parts
    if close_up and max(original.size) > 1600:
        # 首轮已看原图。补核全景只用于辨别归属，局部仍直接从原始分辨率裁剪。
        with original.copy() as overview:
            overview.thumbnail((1280, 1280))
            buffer = io.BytesIO()
            overview.save(buffer, format="JPEG", quality=92)
            parts[0]["image_url"]["url"] = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()
    # Small identity/reading regions receive priority. Crops never invent resolution.
    priority = ("主体复核区域", "第二设备", "压力指示器", "保险装置", "铭牌", "状态转换开关", "点型火灾探测器", "洒水喷头/", "消防水枪", "控制柜", "接合器/本体")
    def crop_order(item):
        name = item["name"]
        if name.endswith(("转换开关细节", "灯排", "报警管路控制阀")):
            return 0
        return 1 if any(term in name for term in priority) else 2
    # 已编号的组件批次与问题一一对应，不能按类别优先级再次洗牌。
    selected = (regions if ordered else sorted(regions, key=crop_order))[:6]
    width, height = original.size
    for item in selected:
        x1, y1, x2, y2 = item["bbox"]
        # 定向复核的窗口已经包含所需上下文，按原图像素裁剪，不再二次扩框。
        window = item.get("window") if views is not None else None
        if not window:
            window = crop_window(item, original.size, close_up)
        if shown is not None:
            shown.append(window)
        crop = original.crop(window)
        native_size = crop.size
        crop.thumbnail((768, 768))
        minimum = 512 if views is not None or item["name"].endswith(("转换开关细节", "灯排")) else 320
        if (close_up or locked) and max(native_size) < minimum:
            # 仅改变补核时的展示尺寸，证据校验仍使用原图坐标和原始像素。
            scale = min(8, minimum / max(native_size))
            crop = crop.resize(tuple(round(v * scale) for v in native_size), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        crop.save(buffer, format="JPEG", quality=92)
        focus = ""
        if local_coordinates:
            # 以局部图本身为坐标系，编号紧邻图片；不在原图或细小手柄上覆盖框线。
            local = [round(1000 * (pos - offset) / span) for pos, offset, span in zip(
                (x1*width, y1*height, x2*width, y2*height), window[:2]*2, native_size*2)]
            focus = f"该编号在下张局部图的千分制左上、右下坐标为{local}。"
        parts.extend([
            {"type": "text", "text": f"局部候选 {item['name']}，原图坐标 {item['bbox']}，"
             f"原始裁剪像素 {native_size}。{focus}须回到全图核对目标身份，模糊细节不可猜读。"},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()}},
        ])
    return parts
