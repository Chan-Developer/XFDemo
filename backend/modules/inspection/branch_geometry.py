"""报警支管实例配对及扁柄轴向估计。不根据阀牌、颜色或单一检测框判定阀位。"""

from math import atan2, cos, degrees, sin

from backend.modules.inspection.detail_reads import PIPE
from backend.modules.inspection.image_evidence import owns_region


def aggregate(poses):
    if "closed" in poses:
        return "supported"
    if poses and all(p == "open" for p in poses):
        return "refuted"


def branches(regions, owner):
    """保留无读数的支管；一个控制阀不能同时解释两个支路。"""
    scoped = [r for r in regions if owns_region(r["bbox"], owner)]
    candidates = [r for r in scoped if r["name"] == PIPE + "控制阀" and r["confidence"] >= 0.30]

    def attached(valve, pipe):
        x, y, r, b = valve["bbox"]
        left, top, right, bottom = pipe["bbox"]
        return left <= (x + r) / 2 <= right and top <= (y + b) / 2 <= bottom

    # 主体框可能只截到边缘支管的一端。已归属本设备的阀心也可定位该支管。
    pipes = [
        p
        for p in regions
        if p["name"] == PIPE
        and p["confidence"] >= 0.55
        and (owns_region(p["bbox"], owner) or any(attached(v, p) for v in candidates))
    ]
    grouped = [[] for _ in pipes]
    for valve in candidates:
        hits = [i for i, p in enumerate(pipes) if attached(valve, p)]
        if not hits:
            return []
        for i in hits:
            grouped[i].append(valve if len(hits) == 1 else None)
    return [(p, items[0] if len(items) == 1 else None) for p, items in zip(pipes, grouped)]


def pigment(rgb, color):
    r, g, b = rgb
    if color == "green":
        return g - r > 21 and g - b > 5 and g > 38
    if color == "blue":
        return b - r > 16 and b - g > 9 and b > 48
    if color == "red":
        return r - max(g, b) > 18 and r > 53
    if color == "yellow":
        return r - b > 31 and g - b > 11 and 4 < r - g < 65 and r > 80
    return False


def segments(tile, color):
    # 连通域按主轴投影取 93% 跨度，避免把阀体边缘或少数反光点算入柄长。
    size = 160
    pixels = tile.resize((size, size)).load()
    mask = {(x, y) for x in range(size) for y in range(size) if pigment(pixels[x, y], color)}
    while mask:
        part = [mask.pop()]
        for x, y in part:
            for z in (
                (x - 1, y),
                (x + 1, y),
                (x, y - 1),
                (x, y + 1),
                (x + 1, y + 1),
                (x - 1, y - 1),
                (x + 1, y - 1),
                (x - 1, y + 1),
            ):
                if z in mask:
                    part.append(z)
                    mask.remove(z)
        n = len(part)
        if n < 25:
            continue
        u, v = [sum(c) / n for c in zip(*part)]
        xx, xy, yy = [
            sum(c) for c in zip(*[((x - u) ** 2, (x - u) * (y - v), (y - v) ** 2) for x, y in part])
        ]
        t = 0.5 * atan2(2 * xy, xx - yy)
        a, b = cos(t), sin(t)

        def span(d, e, part=part, n=n):
            dots = sorted(x * d + y * e for x, y in part)
            return dots[-1 - int(0.035 * n)] - dots[int(0.035 * n)] + 1

        length, width = span(a, b), span(-b, a)
        yield [
            round(u),
            round(v),
            round(length),
            round(width),
            round(degrees(t)),
            n,
            min(min(x, y, 159 - x, 159 - y) for x, y in part),
        ]


def pose(tile, color, axis):
    """只处理单个、完整且细长的有色扁柄。黑灰区域易与投影、管体混淆。"""
    candidates = []
    for x, y, length, width, angle, _, margin in segments(tile, color):
        if (
            margin < 4
            or max(abs(x - 80), abs(y - 80)) > 42
            or length < 40
            or length < 2.65 * width
            or width < 4
            or length > 114
            or 18 < abs(angle) < 72
        ):
            continue
        candidates.append({"center": [x, y], "span": [length, width], "angle": angle})
    result = {"segments": candidates, "state": None}
    if len(candidates) == 1 and axis in ("x", "y"):
        aligned = (abs(candidates[0]["angle"]) <= 18) == (axis == "x")
        result["state"] = "open" if aligned else "closed"
    return result
