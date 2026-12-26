"""指示灯行定位与亮度复核。只测量灯芯，不按灯的颜色或固定排列猜测功能。"""
from collections import deque
from statistics import median

from PIL import Image, ImageChops, ImageStat

from backend.modules.inspection.image_evidence import _open_image


def _lamp_boxes(panel):
    # 缩小后找饱和彩色环，跳过大片面板底色和文字。坐标仅用于选区，不改动原图。
    r, g, b = panel.split()
    high = ImageChops.lighter(r, ImageChops.lighter(g, b))
    low = ImageChops.darker(r, ImageChops.darker(g, b))
    mask = ImageChops.subtract(high, low).point(lambda x: 255 if x > 65 else 0)
    pixels = mask.load()
    w, h = mask.size
    for y in range(h):
        for x in range(w):
            if not pixels[x, y]:
                continue
            left = right = x
            top = bottom = y
            seen = 0
            todo = deque([(x, y)])
            pixels[x, y] = 0
            while todo:
                i, j = todo.popleft()
                left, right = min(left, i), max(right, i)
                top, bottom = min(top, j), max(bottom, j)
                seen += 1
                for a, c in ((i+1, j), (i-1, j), (i, j-1), (i, j+1)):
                    if 0 <= a < w and 0 <= c < h and pixels[a, c]:
                        pixels[a, c] = 0
                        todo.append((a, c))
            dx, dy = right-left+1, bottom-top+1
            if 10 <= dx <= w*.12 and .72 <= dy/dx <= 1.35 and .24 < seen/(dx*dy) < .9:
                yield ((left+right)/2, (top+bottom)/2, dx)


def _light(panel, x, y, diameter):
    d = diameter * .15
    core = panel.crop((round(x-d), round(y-d), round(x+d), round(y+d)))
    rgb = ImageStat.Stat(core).median
    if min(rgb) > 145 and max(rgb) > 235:
        return "on"
    if max(rgb) < 90:
        return "off"
    return "unknown"


def lamp_strip(image, box):
    """只对同一柜内尺寸接近、成排且明暗可区分的灯，返回含上方文字的局部。"""
    original = _open_image(image)
    if original is None:
        return None
    x0, y0, x1, y1 = box
    panel = original.crop(tuple(round(v*n) for v, n in zip(box, original.size*2)))
    panel.thumbnail((768, 768), Image.Resampling.LANCZOS)
    w, h = panel.size
    lamps = list(_lamp_boxes(panel))
    if len(lamps) > 96:
        return None
    groups = []
    for _, y, d in lamps:
        row = sorted(c for c in lamps if abs(c[1]-y) < .8*d and .65 <= c[2]/d <= 1.55)
        if not 3 <= len(row) <= 12:
            continue
        size = median(p[2] for p in row)
        if not all(size < b[0]-a[0] < 3.2*size for a, b in zip(row, row[1:])):
            continue
        states = [_light(panel, *p) for p in row]
        if {"on", "off"} <= set(states):
            groups.append((row, size, states))
    if not groups:
        return None
    row, size, states = max(groups, key=lambda item: len(item[0]))
    def norm(x, y):
        return [x0 + (x1-x0)*max(0, min(x/w, 1)), y0 + (y1-y0)*max(0, min(y/h, 1))]
    bbox = (norm(row[0][0]-size, min(p[1] for p in row)-2*size)
            + norm(row[-1][0]+size, max(p[1] for p in row)+size))
    return {"bbox": bbox, "centers": states}
