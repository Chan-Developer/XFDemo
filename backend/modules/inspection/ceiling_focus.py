"""Qwen4 的顶棚身份复核：分开提供原图位置和局部纹理，不改检测框。"""
import re
from PIL import Image

from backend.modules.inspection.image_evidence import (
    _open_image, candidate_regions, detail_content, image_review_content, same_subject,
)


def is_local_q4(model):
    return (getattr(getattr(model, "settings", None), "local_review", False)
            and getattr(model, "model", None) in {"Qwen4-35B-A3B", "Qwen/Qwen4-35B-A3B"})


PROMPT = """只识别带编号的放大局部中心，最后一张全景只供核对安装位置，不要改选全景中的其他对象。
目标是顶棚设备，不是房间用途。区分带底环和开孔或独立罩体的盘形火灾探测器 fire_detector、
有金属支架或溅水盘的喷头 sprinkler（表面覆漆时仍按结构辨认）、灯具、吊杆、装饰物。
不能仅凭红色或圆形认定探测器，裸管和紧固件不是喷头。若有两个不同设备，位置分离且结构可辨，
优先辨认探测器，另一设备写入secondary（同样字段）；否则secondary为null。不能区分则unknown。
仅输出一行JSON。view填局部编号，不输出坐标。每个证据不超过25字，写出实际看见的区分结构，不用排除法。
{"view":1,"inspection_type":"fire_detector|sprinkler|unknown","identity_status":"confirmed|uncertain","confidence":0.0,
"scope_hint":"facility_checks","evidence":"可见结构","distinguishing_evidence":"实际看见的区分结构","secondary":null}"""


PER_VIEW = """逐个核对每张编号局部的中央物体，最后一张仅供确认安装背景。不能把其他局部的结构移过来。
每个局部都必须返回一项，包括灯、吊杆、悬挂物、紧固件等非设备，非设备或看不清填unknown。
fire_detector 需见进烟孔或感烟格栅，或盘形底座与独立罩沿两层结构。sprinkler 需见喷头支架、
溅水盘、感温元件或玻璃球。单凭红色、圆形、灯罩或装饰不能认定。不要判断异常。
只输出JSON，view沿用图号，不输出坐标。每段证据不超过25字，只写本局部实际看见的结构。
{"views":[{"view":1,"inspection_type":"fire_detector|sprinkler|unknown","identity_status":"confirmed|uncertain",
"confidence":0.0,"evidence":"中心物体外观","distinguishing_evidence":"区分依据"}]}"""


def _boxes(detections, extra):
    boxes = [r["bbox"] for r in candidate_regions(detections)]
    return boxes + [extra] if extra else boxes


def _local_detail(item, supplemental):
    branch = item.get("inspection_type")
    pattern = {"fire_detector": r"进烟|开孔|孔槽|格栅|罩沿|防尘罩|底环",
               "sprinkler": r"溅水盘|感温元件|玻璃球|喷头支架"}.get(str(branch))
    if not pattern:
        return False
    if not all(isinstance(item.get(k, ""), str) for k in ("evidence", "distinguishing_evidence")):
        return False
    phrases = re.split("[，。；,;]", item.get("evidence", "") + "。" + item.get("distinguishing_evidence", ""))
    seen = "；".join(p for p in phrases if not re.search("无|未|不|非|疑似|无法|没有|区别于|排除|可能|看似", p))
    if re.search("吸顶灯|灯笼|装饰|吊杆|灯罩|灯具|悬挂物", seen):
        return False
    if supplemental:
        # 无检测器定位的色块只作取景；需要比圆形、红色或孤立罩壳更强的结构证据。
        return branch == "fire_detector" and bool(
            re.search("进烟孔|进烟口|感烟格栅", seen)
            or (re.search("底座|底环", seen) and re.search("罩沿|独立罩体|感烟罩体|外加罩", seen)))
    return bool(re.search(pattern, seen))


def bind_views(data, detections, extra=None):
    """裁图的身份由模型读，位置只从同一轮的编号取，不把邻近候选强制当成正确答案。"""
    boxes = _boxes(detections, extra)
    for item in (data, data.get("secondary")):
        if not isinstance(item, dict):
            continue
        item.pop("evidence_bbox", None)
        index = item.get("view")
        if type(index) is not int or not 1 <= index <= len(boxes):
            continue
        if _local_detail(item, bool(extra) and index == len(boxes)):
            item.update(evidence_bbox=boxes[index-1], bbox_format="norm1")


def select_views(data, detections, extra=None):
    """只能在已独立定位的视图里选主次，不根据检测标签猜测缺失的行。"""
    boxes = _boxes(detections, extra)
    rows = data.get("views")
    if not isinstance(rows, list) or len(rows) != len(boxes):
        return {}
    if any(not isinstance(row, dict) or type(row.get("view")) is not int for row in rows):
        return {}
    if sorted(row["view"] for row in rows) != list(range(1, len(boxes)+1)):
        return {}
    picks = {}
    for row in rows:
        score = row.get("confidence")
        if (row.get("identity_status") != "confirmed" or type(score) not in (int, float)
                or not .8 <= score <= 1 or not all(isinstance(row.get(k), str) and row[k].strip()
                                                   for k in ("evidence", "distinguishing_evidence"))):
            continue
        item = {k: row.get(k) for k in ("view", "inspection_type", "identity_status", "confidence",
                                        "evidence", "distinguishing_evidence")}
        bind_views(item, detections, extra)
        if "evidence_bbox" not in item:
            continue
        branch = item["inspection_type"]
        if branch not in picks or score > picks[branch]["confidence"]:
            picks[branch] = item
    if not picks:
        return {}
    primary = picks.pop("fire_detector", None) or picks.pop("sprinkler")
    return dict(primary, scope_hint="facility_checks", secondary=picks.get("sprinkler"))


def focus_messages(image, detections, extra=None):
    regions = candidate_regions(detections)
    if not image or not 1 <= len(regions) <= 4 or (len(regions) == 1 and not extra) or not all(
            "/洒水喷头/" in r["name"] or "/点型火灾探测器" in r["name"] for r in regions):
        return None
    boxes = _boxes(detections, extra)
    views = [{"name": "局部", "bbox": box} for box in boxes]
    parts = image_review_content(image, "", views=views, close_up=True)
    if len(parts) != 2+2*len(views):
        return None
    content = []
    for i, box in enumerate(boxes):
        label = f"放大局部{i+1}，全景位置{[round(x*1000) for x in box]}"
        content.extend([{"type": "text", "text": label}, parts[3+i*2]])
    mixed = extra or len({"/洒水喷头/" in r["name"] for r in regions}) > 1
    content.extend([{"type": "text", "text": "全景"}, parts[0], {"type": "text", "text": PER_VIEW if mixed else PROMPT}])
    return [{"role": "user", "content": content}]


def companion_view(image, detections, primary, anchor):
    """已选中一处时，只取另一种器件的唯一独立候选。框只决定取景，不提供身份答案。"""
    if primary not in ("fire_detector", "sprinkler") or not anchor:
        return
    regions = candidate_regions(detections)
    if not 2 <= len(regions) <= 4:
        return
    source, targets = [], []
    for row in regions:
        if "/点型火灾探测器" in row["name"]:
            kind = "fire_detector"
        elif "/洒水喷头/" in row["name"]:
            kind = "sprinkler"
        else:
            return
        box = row["bbox"]
        if kind != primary:
            targets.append(box)
        elif same_subject(anchor, box) and same_subject(box, anchor):
            source.append(box)
    if len(source) != 1 or len(targets) != 1:
        return
    target = targets[0]
    im = _open_image(image)
    if im is None or im.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    x, y, r, b = [round(v*n) for v, n in zip(target, im.size*2)]
    if min(r-x, b-y) < 24:
        return
    pad = round(.4 * max(r-x, b-y))
    if min(x, y, im.width-r, im.height-b) < pad:
        return
    window = [x-pad, y-pad, r+pad, b+pad]
    # 不把已识别的强目标或第三个候选也送进第二张单物体裁片。
    l, t, u, v = [n/s for n, s in zip(window, im.size*2)]
    for left, top, right, bottom in [anchor] + [row["bbox"] for row in regions if row["bbox"] != target]:
        if min(u, right) > max(l, left) and min(v, bottom) > max(t, top):
            return
    tile = im.crop(window)
    scale = min(6, 448 / max(tile.size))
    tile = tile.resize(tuple(round(n * scale) for n in tile.size), Image.Resampling.LANCZOS)
    prompt = (
        "只辨认这张裁图中央的实物，不判断状态。若是点型探测器，写出进烟孔或感烟格栅的位置；"
        "若是喷头，写出溅水盘、喷头支架或感温元件的位置。灯具、吊杆、装饰或看不清均为unknown。"
        "只写直接可见结构，不用排除法，不猜颜色含义。仅返回单个JSON，不输出坐标："
        '{"inspection_type":"fire_detector|sprinkler|unknown","identity_status":"confirmed|uncertain",'
        '"confidence":0.0,"evidence":"物体外观","distinguishing_evidence":"区分结构与位置"}'
    )
    audit = dict(bbox=target, window=window, size=list(tile.size))
    return audit, [{"role": "user", "content": detail_content(tile, prompt)}]


def companion_identity(row, box):
    """单个裁片不能改写位置、重选主体，或通过多个候选答案认领同一处。"""
    if not isinstance(row, dict) or row.get("secondary") or "views" in row or not _local_detail(row, False):
        return
    evidence = row.get("evidence", "")
    text = evidence + "。" + row.get("distinguishing_evidence", "")
    if not evidence.strip() or re.search("不清|模糊|疑似|可能|无|未|不见|非|没有|灯具|灯笼|装饰|吊杆|悬挂物", text):
        return
    return dict(row, evidence_bbox=box, bbox_format="norm1")


def nozzle_retry(image, box):
    """全景有歧义时，在同一个强候选上读结构，位置由原图传入而非裁图重定位。"""
    im = _open_image(image)
    if im is None:
        return None
    x, y, u, v = [p*s for p, s in zip(box, im.size*2)]
    cx, cy = (x+u)/2, (y+v)/2
    d = max(u-x, v-y) * 1.02
    if min(u-x, v-y) < 24 or d > min(cx, cy, im.width-cx, im.height-cy):
        return None
    tile = im.crop([round(z) for z in (cx-d, cy-d, cx+d, cy+d)]).resize((512, 512), Image.Resampling.LANCZOS)
    prompt = (
        "仔细观察顶棚中央凸起物的轮廓：下端是否为带缺口的齿形圆盘、上端是否为镂空支架？"
        "区分喷头、破损墙面与紧固件。仅按可见结构辨认，不能根据颜色判断。"
        "区分依据只写确实看到的溅水盘、喷头支架或感温元件特征；没有则unknown。"
        f"本裁图中心对象在原图千分制位置为{[round(x*1000) for x in box]}，只用此位置。"
        '只返回JSON：{"inspection_type":"sprinkler|unknown","identity_status":"confirmed|uncertain",'
        '"scope_hint":"facility_checks","confidence":0.0,"evidence":"可见形态",'
        '"distinguishing_evidence":"区分依据","bbox_format":"norm1000","evidence_bbox":[左,上,右,下]}'
    )
    return [{"role": "user", "content": detail_content(tile, prompt)}]
