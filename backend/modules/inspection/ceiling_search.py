"""顶棚定位补充视图。只决定给模型看哪里，不产生检测框、设备类别或隐患。"""
from PIL import Image, ImageChops

from backend.modules.inspection.image_evidence import _open_image, candidate_regions, detail_content, same_subject


def _patches(mask):
    """在限尺寸二值图上取连通域；大面积偏色的照片不适用。"""
    width, height = mask.size
    raw = mask.tobytes()
    if raw.count(b"\xff") > .08 * width * height:
        return
    pending = set()
    pos = raw.find(b"\xff")
    while pos >= 0:
        pending.add((pos % width, pos // width))
        pos = raw.find(b"\xff", pos+1)
    while pending:
        points = [pending.pop()]
        for x, y in points:
            for p in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
                if p in pending:
                    pending.remove(p)
                    points.append(p)
        if len(points) < 24:
            continue
        xs, ys = zip(*points)
        l, t, r, b = min(xs), min(ys), max(xs)+1, max(ys)+1
        w, h = r-l, b-t
        if not (min(w, h) >= 6 and max(w, h) <= .16*min(width, height)
                and .7 <= w/h <= 1.45 and .44 <= len(points)/(w*h) <= .92):
            continue
        # 仅接收中心有色、外围有留白的紧凑目标；排除线缆、标牌和贴边物体。
        cx, cy = (l+r)/2, (t+b)/2
        if abs(sum(xs)/len(xs)+.5-cx) > .15*w or abs(sum(ys)/len(ys)+.5-cy) > .15*h:
            continue
        pad = max(2, .18*max(w, h))
        if min(l, t, width-r, height-b) < pad:
            continue
        yield [(l-pad)/width, (t-pad)/height, (r+pad)/width, (b+pad)/height]


def extra_view(image, detections):
    regions = candidate_regions(detections)
    if not image or not 1 <= len(regions) <= 4 or any("/洒水喷头/" not in r["name"] for r in regions):
        return None
    im = _open_image(image)
    if im is None:
        return None
    # 解码对象可能由后续取证共享，不能原地缩图。
    if max(im.size) > 896:
        size = tuple(max(1, round(v*896/max(im.size))) for v in im.size)
        im = im.resize(size, Image.Resampling.LANCZOS)
    red, green, blue = im.split()
    mask = ImageChops.subtract(red, ImageChops.lighter(green, blue)).point(lambda v: 255 if v > 18 else 0)
    # 同一喷头的感温元件不能再当另一台设备；多个可能的装饰物不强选。
    candidates = [box for box in _patches(mask) if not any(
        same_subject(box, r["bbox"]) or same_subject(r["bbox"], box) for r in regions
    )]
    return candidates[0] if len(candidates) == 1 else None


def context_box(owners):
    """用一个窗口看小目标附近的物体。只作位置对照，不参与状态读数。"""
    boxes = [box for branch, box in owners.values() if branch in ("sprinkler", "fire_detector")
             and max(box[2]-box[0], box[3]-box[1]) < .045]
    if not boxes:
        return None
    l, t = min(x[0] for x in boxes), min(x[1] for x in boxes)
    r, b = max(x[2] for x in boxes), max(x[3] for x in boxes)
    pad = min(.16, 7*max(max(x[2]-x[0], x[3]-x[1]) for x in boxes))
    if max(r-l, b-t) > .35:
        return None
    return [max(0., l-pad), max(0., t-pad), min(1., r+pad), min(1., b+pad)]


def append_context(content, image, owners):
    box = context_box(owners)
    if not box or not image:
        return None
    im = _open_image(image)
    if im is None:
        return None
    window = [round(v*n) for v, n in zip(box, im.size*2)]
    if min(window[2]-window[0], window[3]-window[1]) < 64:
        return None
    crop = im.crop(window)
    crop.thumbnail((512, 512), Image.Resampling.LANCZOS)
    position = [round(v/n*1000) for v, n in zip(window, im.size*2)]
    text = (f"此图为原图千分制区域{position}的周边环境，不是新设备。单独核对每个已编号设备附近的物体。"
            "存在邻近或遮挡线索才填relations，框住其他物体，坐标用第一张原图的千分制，不用裁图坐标。")
    content.extend(detail_content(crop, text))
    return window
