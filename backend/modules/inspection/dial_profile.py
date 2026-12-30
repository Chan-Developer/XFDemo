"""灭火器仪表读数：仅对孤立、正视且分辨率足够的圆盘做复核。"""

from math import cos, hypot, radians, sin

from PIL import Image

from backend.modules.inspection import compact_review
from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.image_evidence import detail_content


def _hue(rgb):
    r, g, b = rgb
    if r - max(g, b) > 14 and r > 65 and g - b < 22:
        return "red"
    if g - r > 15 and g - b > 4 and g > 55:
        return "green"


def candidate_needle(im, *, dark=False):
    """展开表盘 1/4 至 0.39 直径处的圆环，在同一色带的双侧寻找径向亮脊。"""
    data = []
    for angle in range(360):
        t = radians(angle)
        data.append(
            [
                im.getpixel(
                    (
                        round((0.5 + sin(t) * d / 1000) * im.width - 0.5),
                        round((0.5 - cos(t) * d / 1000) * im.height - 0.5),
                    )
                )
                for d in range(250, 391, 8)
            ]
        )

    scores = []
    for angle, strip in enumerate(data):
        for zone in ("green", "red"):
            votes = []
            for idx, (r, g, b) in enumerate(strip):
                flanks = [data[(angle + j) % 360][idx] for j in (-9, -7, -5, 5, 7, 9)]
                if any(sum(_hue(p) == zone for p in side) < 2 for side in (flanks[:3], flanks[3:])):
                    continue
                if dark:
                    # 深色针须比同一色带左右两侧都暗，单侧阴影、色带交界与高光不算。
                    contrast = min(max(p) for p in flanks) - max(r, g, b)
                    if contrast >= 42 and max(r, g, b) < 110:
                        votes.append((idx, min(contrast, 80)))
                    continue
                rr, gg, _ = [sum(t) / len(flanks) for t in zip(*flanks)]
                if zone == "green":
                    score = min(r - rr, (r - g) - (rr - gg))
                else:
                    score = min(g - gg, (g - r) - (gg - rr)) * 1.75
                if score > 12 and r >= b and max(r, g, b) < 220:
                    votes.append((idx, min(score, 55)))
            if dark and (len(votes) < 10 or votes[0][0] > 2 or votes[-1][0] < 11
                         or any(b[0] - a[0] > 2 for a, b in zip(votes, votes[1:]))):
                continue
            if len(votes) >= 4 and votes[-1][0] >= 7 and votes[-1][0] - votes[0][0] >= 4:
                scores.append((round(sum(s for j, s in votes)), angle, zone, len(votes)))
    return sorted(scores, reverse=True)


def _gap(a, b):
    return abs((a - b + 180) % 360 - 180)


def isolate(im, *, dark=False):
    return _peak(candidate_needle(im, dark=dark))


def _peak(choices):
    # 弱峰、多个近似强峰、色带分界线均不能作为落点。
    if not choices:
        return None
    score, angle, zone, count = choices[0]
    if score < 90 or count < 5 or any(p[0] > 0.65 * score and _gap(angle, p[1]) > 10 for p in choices[1:]):
        return None
    return angle, zone


def _hub_offset(im):
    """只用内圈灰度边缘拟合轴心。色带和候选针尖均不参与中心选择。"""
    pixels = im.convert("L").resize((160, 160), Image.Resampling.BILINEAR).load()
    cx = cy = 79.5
    edges = []
    for x in range(40, 120, 2):
        for y in range(40, 120, 2):
            if not 7 < hypot(x - cx, y - cy) < 38:
                continue
            dx = pixels[x + 1, y] - pixels[x - 1, y]
            dy = pixels[x, y + 1] - pixels[x, y - 1]
            length = hypot(dx, dy)
            if length >= 22:
                edges.append((x, y, -dy / length, dx / length, min(length, 80)))

    # 圆环边缘的梯度线应穿过圆心。逐轮压低反光、文字等离群边缘的权重。
    for tolerance in (13, 8, 5, 4):
        xx = xy = yy = bx = by = 0
        quadrants = [0] * 4
        total = 0
        for x, y, a, b, strength in edges:
            radius = hypot(x - cx, y - cy)
            if not 7 < radius < 33:
                continue
            total += 1
            distance = abs(a * (x - cx) + b * (y - cy))
            if distance > min(tolerance, radius * 0.65):
                continue
            quadrants[2 * (y > cy) + (x > cx)] += 1
            w = strength * (1 - (distance / tolerance) ** 2)
            xx += a * a * w
            xy += a * b * w
            yy += b * b * w
            bx += a * (a * x + b * y) * w
            by += b * (a * x + b * y) * w
        determinant = xx * yy - xy * xy
        if determinant <= 0.05 * (xx + yy) ** 2:
            return None
        cx, cy = (bx * yy - by * xy) / determinant, (by * xx - bx * xy) / determinant
    if min(quadrants) < 10 or sum(quadrants) < max(70, total * 0.25):
        return None
    if not 1 <= hypot(cx - 79.5, cy - 79.5) <= 8:
        return None
    return (cx - 79.5) / 160, (cy - 79.5) / 160


def _other_band(view, zone):
    """同一半径还须看见另一段连续色带，排除单色盘面、孤立高光和外圈背景。"""
    other = "green" if zone == "red" else "red"
    run = 0
    for deg in range(0, 368, 2):
        t = radians(deg)
        samples = [
            view.getpixel((int(view.width * (0.5 + r * sin(t))), int(view.height * (0.5 - r * cos(t)))))
            for r in (0.32, 0.35, 0.38)
        ]
        run = run + 1 if sum(_hue(pixel) == other for pixel in samples) >= 2 else 0
        if run >= 4:
            return True
    return False


def _recenter(im, views, peaks):
    # 已有冲突峰时不移动采样窗口去挑结论。仅补查原本没有稳定亮脊的视图。
    if any(rows and rows[0][0] >= 90 and rows[0][3] >= 5 and not _peak(rows) for rows in peaks):
        return None
    offset = _hub_offset(im)
    if not offset:
        return None
    u, v = offset
    adjusted = [
        view.transform(view.size, Image.Transform.AFFINE, (1, 0, round(u * view.width), 0, 1, round(v * view.height)))
        for view in views
    ]
    a, b = map(isolate, adjusted)
    if not a or not b or a[1] != b[1] or _gap(a[0], b[0]) > 4:
        return None
    if not _other_band(adjusted[-1], b[1]):
        return None
    for rows in peaks:
        prior = _peak(rows)
        if prior and (prior[1] != b[1] or _gap(prior[0], b[0]) > 6):
            return None
    return adjusted, a, b, offset


TIP = """这是灭火器表盘的一段，只描述实际看见的物体。先区分圆形金属轴、刻度线与指针。
只有金属细针从内圈向外伸进连续色带，尖端清楚才读数。忽略印刷字、反光、刻度线和分界线。
先定位同心圆的圆心，再从圆心沿金属细针到最细端。方向填在当前图中从同心圆中心伸向尖端的方向。
色区是针尖两侧紧邻的共同底色，不是指针颜色。boundary表示色带之间的分界线是否压在针尖上，过界填edge，未过界填clear，模糊填unknown。
只返回JSON：{"object":"needle|tick|glare|unknown","direction":"left|right|up|down|unknown",
"band":"green|red|yellow|unknown","boundary":"clear|edge|unknown"}"""


def inspect_tip(model, im, usage):
    # 双尺度只能减少采样抖动，不等于增加原图分辨率。极小表盘不参与补读。
    if min(im.size) < 128 or not 0.85 <= im.width / im.height <= 1.18:
        return None
    views = [im.resize((n, n), Image.Resampling.BILINEAR) for n in (384, 512)]
    dark = False
    offset = None
    if compact_review.enabled(model):
        # 不用另一种算法打破亮峰冲突。两种尺度均无亮峰才搜索深色针。
        peaks = [candidate_needle(view) for view in views]
        dark = not any(peaks)
        dark_peaks = [candidate_needle(view, dark=True) for view in views] if dark else []
        a, b = map(_peak, dark_peaks or peaks)
        if (not a or not b) and not any(dark_peaks):
            shifted = _recenter(im, views, peaks)
            if shifted:
                views, a, b, offset = shifted
                dark = False
    else:
        a, b = map(isolate, views)
    if not a or not b or a[1] != b[1] or _gap(a[0], b[0]) > 4:
        return None
    angle, zone = b
    data = {"peaks": [a, b], "angle": angle, "zone": zone, "views": [], "confirmed": False}
    if offset:
        data["hubOffset"] = list(offset)
    if dark:
        data["ridge"] = "dark"
    side = views[-1].rotate(angle - 90, resample=Image.Resampling.BICUBIC).crop((180, 168, 482, 344))
    # 不告诉模型候选色带、朝向或首轮结论。
    for image, direction in [(side, "right"), (side.transpose(Image.Transpose.FLIP_LEFT_RIGHT), "left")]:
        row = ask(model, detail_content(image, TIP), usage)
        data["views"].append(row)
        if (
            row.get("object") != "needle"
            or row.get("direction") != direction
            or row.get("band") != zone
            or row.get("boundary") != "clear"
        ):
            return data
    data["confirmed"] = True
    return data
