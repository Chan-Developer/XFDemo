"""已认定的点型探测器：仰拍看得见孔槽，不等同于孔槽直接外露。"""
import re
from itertools import combinations

from PIL import Image, ImageChops

from backend.modules.inspection.image_evidence import _open_image, normalized_box, owns_region
from backend.modules.inspection.visual_claims import COVER


def tinted_slots(image, box):
    """在原图核对外缘、亮面和分离的暗槽。颜色仅表明可能隔着有色层，不能证明外罩在位。"""
    x, y, u, v = [round(p * scale) for p, scale in zip(box, image.size * 2)]
    w, h = u - x, v - y
    if min(w, h) < 40 or max(w, h) > 1.6 * min(w, h):
        return
    pad = round(.2 * min(w, h))
    if min(x, y, image.width-u, image.height-v) < pad:
        return
    tile = image.crop((x-pad, y-pad, u+pad, v+pad))
    tile.thumbnail((128, 128), Image.Resampling.LANCZOS)
    red, green, blue = tile.split()
    tint = ImageChops.subtract(red, ImageChops.lighter(green, blue))
    mask = tint.point(lambda n: 255 if n >= 20 else 0)
    # 罩沿应环绕中心且与周围背景分开，指示灯、红色光照和单侧饰物不满足。
    bounds = mask.getbbox()
    if not bounds:
        return
    left, top, right, bottom = bounds
    if (min(left, top, tile.width-right, tile.height-bottom) < 2
            or right-left < .56*tile.width or bottom-top < .56*tile.height
            or abs(left+right-tile.width) > .2*tile.width or abs(top+bottom-tile.height) > .2*tile.height):
        return
    disk = mask.crop(bounds).resize((24, 24), Image.Resampling.BOX)
    fill = sum(disk.tobytes()) / (24*24*255)
    if not .53 <= fill <= .89 or any(
            disk.getpixel(p) < 100 for p in ((3, 12), (20, 12), (12, 3), (12, 20))):
        return
    slots = _dark_pair(tile, tint, bounds)
    if slots:
        return dict(window=[x-pad, y-pad, u+pad, v+pad], size=list(tile.size),
                    fill=round(fill, 3), slots=slots)


def _dark_pair(tile, tint, bounds):
    # 一对孔槽须有各自的局部暗谷，槽内仍有红色色差。黑孔、实心罩壳或一条色带都不算。
    left, top, right, bottom = bounds
    shade = tile.convert("L")
    pixels = shade.load()
    chroma = tint.load()
    step = max(3, round(.1 * min(right-left, bottom-top)))
    points = set()
    for j in range(top+2*step, bottom-2*step):
        for i in range(left+2*step, right-2*step):
            if not 50 <= pixels[i, j] <= 170 or chroma[i, j] < 40:
                continue
            if any(min(pixels[i-dx, j-dy], pixels[i+dx, j+dy]) - pixels[i, j] >= 45
                   for dx, dy in ((0, step), (step, 0))):
                points.add((i, j))
    groups = []
    while points:
        group = [points.pop()]
        for a, c in group:
            for p in ((a-1, c), (a+1, c), (a, c-1), (a, c+1)):
                if p in points:
                    points.remove(p)
                    group.append(p)
        if len(group) >= max(4, step*step//4):
            groups.append(tuple(round(sum(q)/len(group)) for q in zip(*group)))
    for (a, c), (d, f) in combinations(groups, 2):
        if (min(chroma[a, c], chroma[d, f]) >= 40 and 2*step <= max(abs(a-d), abs(c-f)) <= 6*step
                and pixels[(a+d)//2, (c+f)//2] >= max(pixels[a, c], pixels[d, f]) + 45):
            return [[a, c], [d, f]]


def _exposed_claim(review, check, box):
    follow = review.get("followUp", {})
    pool = [o for o in review["observations"] if o.get("id") in check.get("evidence_ids", [])]
    if check["state"] == "uncertain" and COVER in follow.get("conflicts", []):
        pool = [d["observation"] for d in follow.get("disputed", []) if d["label"] == COVER]
    if len(pool) != 1:
        return
    fact = pool[0]
    region = normalized_box(fact.get("bbox"))
    if (not region or not owns_region(region, box) or not owns_region(box, region)
            or fact.get("claim") != COVER or fact.get("kind") != "visual"):
        return
    text = fact["text"]
    if (re.search(r"侧面|侧视|侧缘|侧边|罩沿|独立外层|无外层|无外罩|已摘除|已拆除|已取下|未见.{0,5}外露", text)
            or not re.search(r"(?:进烟孔|格栅|孔槽|进烟口).{0,6}(?:外露|裸露|敞开)|(?:裸露|外露)的?(?:格栅|进烟孔)", text)):
        return
    return fact


def retain_cover_clue(source, branch, review, detections):
    """只质疑同一目标的正面孔槽读数，保留原始读数，不判定实物缺陷。"""
    follow = review.get("followUp", {})
    if (review.get("captureContext") != "onsite" or review.get("error") or follow.get("error")
            or COVER in follow.get("failed", []) or COVER in review.get("detailLimits", {})
            or review.get("coverTint") or (detections.get("secondary") and not review.get("pairedCeiling"))):
        return
    if branch == "fire_detector":
        box = normalized_box(detections.get("subjectBox"))
    elif branch == "sprinkler" and (detections.get("secondary") or {}).get("branch") == "fire_detector":
        box = normalized_box(detections["secondary"].get("bbox"))
    else:
        return
    check = next((c for c in review["checks"] if c["label"] == COVER), None)
    if not box or not check or check["state"] not in ("uncertain", "refuted"):
        return
    fact = _exposed_claim(review, check, box)
    if not fact or not source:
        return
    image = _open_image(source)
    if image is None or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    signal = tinted_slots(image, box)
    if not signal:
        return
    ref = "cover_tint"
    used = {o["id"] for o in review["observations"] + review.get("weakObservations", [])}
    while ref in used:
        ref += "_"
    review["coverTint"] = dict(signal, bbox=box, previous=check.copy(), reading=fact, evidenceId=ref)
    check.update(state="uncertain", evidence_ids=[])
    review.setdefault("weakObservations", []).append(dict(
        id=ref, claim=COVER, bbox=box, reason="tinted_slots",
        text="探测器外缘和孔槽暗部均呈红色，疑似仍有防尘罩。仅凭孔槽轮廓不能确认是否外露。"))
    return True
