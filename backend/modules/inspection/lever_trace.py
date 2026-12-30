"""进出口长柄阀的同杆复核。只用于两次同向、柄端重合但轴心沿长柄漂移的场景。"""

from math import cos, dist, pi, sin
from statistics import median

from PIL import Image

from backend.modules.inspection.instrument_reads import point

# 柄端之外须有同一段连续背景，轮廓检测与中心线复核共用可见范围。
END_MARGIN = 6


def _project(data, bounds):
    left, top, right, bottom = data["window"]
    x, y, xx, yy = bounds
    points = []
    for turn, read in enumerate((data["first"], data.get("rotated") or {})):
        if (
            read.get("clear") is not True
            or read.get("kind") != "lever"
            or read.get("axis") != ("horizontal" if turn else "vertical")
            or not all(point(read.get(k)) for k in ("hub", "tip"))
        ):
            return None
        for key in ("hub", "tip"):
            u, v = read[key]
            if turn:
                u, v = v, 1000 - u
            a = left + u * (right - left) / 1000
            b = top + v * (bottom - top) / 1000
            if not (x < a < xx and y < b < yy):
                return None
            points.append((a - x, b - y))
    return points


def _fasteners(tile):
    """在归一化局部中寻找有两圈红色支撑的金属中心，不能只凭一块红色。"""
    p = tile.load()
    w, h = tile.size
    offsets = [(round(r * cos(n * pi / 8)), round(r * sin(n * pi / 8))) for r in (10, 19) for n in range(16)]
    hits = []
    for y in range(20, h // 2):
        for x in range(20, w - 20):
            rgb = p[x, y]
            if min(rgb) < 125 or max(rgb) - min(rgb) > 65:
                continue
            if sum(r - max(g, b) > 55 for r, g, b in (p[x + i, y + j] for i, j in offsets)) >= 29:
                hits.append((x, y))
    if not 6 <= len(hits) <= 100:
        return None
    center = tuple(round(median(axis)) for axis in zip(*hits))
    if all(dist(q, center) <= 7 for q in hits):
        return center


def _strip(tile, pivot, tip):
    """沿螺钉至柄尾检查连续杆身、两侧背景与末端回亮，拒绝整片暗区。"""
    x, y = pivot
    a, b = tip
    length = b - y
    if length < 80 or abs(a - x) > length / 4 or b + END_MARGIN >= tile.height:
        return None
    rgb = tile.load()
    p = tile.convert("L").load()
    light = []
    stop = b + 1 + END_MARGIN
    for v in range(y + 20, stop):
        u = round(x + (a - x) * (v - y) / length)
        if not 10 <= u < tile.width - 10:
            return None
        if not light:
            red, green, blue = rgb[u, v]
            if red - max(green, blue) > 55:
                continue
        if not light and (v > y + 42 or p[u, v] >= 80):
            return None
        light.append(median(p[u + i, v] for i in range(-3, 4)))
    if not light:
        return None
    rod = light[:-END_MARGIN]
    body = rod[:-8]
    if (
        sum(c < 75 for c in body) < 0.85 * len(body)
        or median(light[-4:]) < 95
        or median(rod[-6:]) >= 75
        or any(min(body[j : j + 5]) >= 85 for j in range(len(body) - 4))
    ):
        return None
    # 暗带两侧至少一侧有连续亮边，另一侧不得整段与背景融为一体。
    edges = []
    for sign in (-1, 1):
        count = 0
        for j, c in enumerate(body):
            v = stop - len(light) + j
            u = round(x + (a - x) * (v - y) / length)
            if max(p[u + sign * i, v] for i in (8, 9, 10)) > c + 40:
                count += 1
        edges.append(round(count / len(body), 3))
    if min(edges) >= 0.25 and max(edges) >= 0.75:
        return edges


def _end_edge(tile, pivot, guess):
    """寻找深色杆身结束的连续边缘。只允许一个端面，不能用另一段管件替代。"""
    w, h = tile.size
    x, y = pivot
    p = tile.convert("L").load()
    candidates = []
    for u in range(4, w - 4):
        if abs(u - x) > h // 4:
            continue
        for v in range(y + 80, h - END_MARGIN):
            if abs(u - x) > (v - y) / 4 or p[u, v] >= 75 or p[u, v + 1] < 75:
                continue
            above = [p[u, v - j] for j in range(10)]
            below = [p[u, v + j] for j in range(1, END_MARGIN + 1)]
            if sum(t < 75 for t in above) >= 9 and min(below) > 70 and median(below) - median(above) > 65:
                candidates.append((u, v))
    # 连通的轮廓按水平宽度和端面高度筛选，不能接受两个相邻手柄或大片背景。
    groups = []
    todo = set(candidates)
    while todo:
        group = [todo.pop()]
        for col, row in group:
            for i in (-1, 1):
                for j in range(-2, 3):
                    neighbor = (col + i, row + j)
                    if neighbor in todo:
                        group.append(neighbor)
                        todo.remove(neighbor)
        if 6 <= len(group) <= 22 and max(t[1] for t in group) - min(t[1] for t in group) <= 6:
            groups.append(tuple(round(median(coords)) for coords in zip(*group)))
    groups = [q for q in groups if dist(q, guess) <= h / 16]
    if len(groups) == 1:
        return groups[0]


def trace_lever(image, data):
    """将两个视图反投影后，统一旋到柄端朝下；不交换轴心和自由端。"""
    bounds = [round(v * s) for v, s in zip(data["bbox"], image.size * 2)]
    x, y, xx, yy = bounds
    w, h = xx - x, yy - y
    if (
        data.get("pipeAxis") != "vertical"
        or min(w, h) < 64
        or max(w, h) < 144
        or max(w, h) > min(w, h) * 3
        or data.get("tight")
        or data.get("verifiedPose")
        or data.get("pose")
    ):
        return None
    points = _project(data, bounds)
    if not points:
        return None
    length = max(w, h)
    first, end, second, other = points
    if dist(end, other) > 0.08 * length or dist(first, second) < 0.10 * length:
        return None
    directions = []
    for (a, b), (c, d) in ((first, end), (second, other)):
        dx, dy = c - a, d - b
        if max(abs(dx), abs(dy)) < max(0.18 * length, 3 * min(abs(dx), abs(dy))):
            return None
        directions.append(
            ("right" if dx > 0 else "left") if abs(dx) > abs(dy) else ("down" if dy > 0 else "up")
        )
    if directions[0] != directions[1]:
        return None
    side = directions[0]
    vertical = side in ("up", "down")
    if vertical != (h > w):
        return None
    tile = image.crop(bounds)
    if side != "down":
        tile = tile.transpose(
            {
                "right": Image.Transpose.ROTATE_270,
                "left": Image.Transpose.ROTATE_90,
                "up": Image.Transpose.ROTATE_180,
            }[side]
        )
    tile = tile.resize((round(tile.width * 192 / length), 192))
    pivot = _fasteners(tile)
    if not pivot:
        return None
    projected = []
    for u, v in points:
        a, b = {"right": (h - v, u), "left": (v, w - u), "down": (u, v), "up": (w - u, h - v)}[side]
        projected.append((round(a * 192 / length), round(b * 192 / length)))
    tip = tuple(round((a + b) / 2) for a, b in zip(projected[1], projected[3]))
    guess = tip
    tip = _end_edge(tile, pivot, guess)
    if not tip:
        return None
    dx, dy = tip[0] - pivot[0], tip[1] - pivot[1]
    if dy <= 0 or any(
        v < pivot[1] - 6 or v > tip[1] + 8 or abs(u - pivot[0] - dx * (v - pivot[1]) / dy) > 10
        for u, v in projected
    ):
        return None
    edges = _strip(tile, pivot, tip)
    if edges:
        return dict(
            direction=side,
            pose="open" if vertical else "closed",
            size=list(tile.size),
            pivot=list(pivot),
            tip=list(tip),
            guess=list(guess),
            edges=edges,
        )
