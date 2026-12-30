"""报警支管的短投影风险复核。只增加疑点，不把长度直接换算为开度。"""

from statistics import median

from PIL import Image, ImageOps

from backend.modules.inspection.branch_geometry import segments
from backend.modules.inspection.detail_reads import ALARM, record
from backend.modules.inspection.visual_claims import matches_claim


def eligible(audit):
    items = audit.get("lines", [])
    return (
        audit.get("reason") == "unverified_branch"
        and len(items) in (1, 3)
        and all(
            r.get("valve")
            and r.get("state") is None
            and r.get("reason") in ("small_valve", "unconfirmed_handle", "ambiguous_projection")
            for r in items
        )
    )


def pixels(image, box):
    return tuple(round(n * s) for n, s in zip(box, image.size * 2))


def profile(image, item):
    """以阀框高度统一尺度，独立测量管线上方暗色杆身，避免把框宽本身当作证据。"""
    x, y, e, f = pixels(image, item["valve"])
    a, b, c, d = pixels(image, item["pipe"])
    h = f - y
    if min(h, e - x) < 24 or c - a < 3 * (d - b) or not 0.25 * h < d - b < 1.3 * h:
        return
    if not y < b < f <= d + h * 0.4:
        return
    side = 1 if x + e < a + c else -1
    start = x if side == 1 else e
    stop = start + side * round(2.25 * h)
    if not (0 <= stop <= image.width and y >= h / 4):
        return
    tile = image.crop((min(start, stop), y - round(0.25 * h), max(start, stop), f))
    if side < 0:
        tile = ImageOps.mirror(tile)
    tile = tile.resize((72, 40))
    p = tile.convert("L").load()
    scores = [max(min(p[u, v - 4], p[u, v + 4]) - p[u, v] for v in range(8, 20)) for u in range(72)]
    # 排除预期延长区被截断、反光或黑影完全覆盖的情况。
    background = [p[u, v] for u in range(32, 56) for v in range(9, 19)]
    return {
        "x": start,
        "y": f,
        "height": h,
        "width": e - x,
        "side": side,
        "clear": 45 <= median(background) <= 218,
        "inner": sum(i > 18 for i in scores[6:30]),
        "outer": sum(i > 18 for i in scores[30:56]),
    }


def outlier(rows):
    """仅在三条同排同向支管中，两处具有完整长柄作参照时筛查第三处。"""
    if len(rows) != 3 or not all(rows):
        return
    h = median(r["height"] for r in rows)
    xs = sorted(r["x"] for r in rows)
    if (
        len({r["side"] for r in rows}) != 1
        or max(r["y"] for r in rows) - min(r["y"] for r in rows) > 0.4 * h
        or min(xs[2] - xs[1], xs[1] - xs[0]) < 2.5 * h
        or any(not 0.8 * h <= r["height"] <= 1.2 * h for r in rows)
    ):
        return
    full = [r for r in rows if r["width"] >= 1.5 * r["height"] and r["outer"] >= 13]
    if len(full) != 2 or max(r["width"] for r in full) > 1.25 * min(r["width"] for r in full):
        return
    for i, r in enumerate(rows):
        if (
            r["clear"]
            and r["inner"] >= 12
            and r["outer"] <= 4
            and r["width"] <= r["height"] * 1.1
            and r["width"] < 0.62 * min(p["width"] for p in full)
        ):
            return i


def cross_grip(tile):
    """区分横向管身与向镜头伸出的短柄：检测端帽、连续的两侧边及带反差的握把宽面。"""
    tile = tile.resize((64, 64), Image.Resampling.BICUBIC)
    p = tile.convert("L").load()
    candidates = []
    for color in ("green", "blue", "red"):
        for x, y, length, width, angle, n, margin in segments(tile, color):
            if not (
                42 <= x <= 118
                and 48 <= y <= 104
                and 14 <= length <= 34
                and 6 <= width <= 17
                and abs(angle) < 28
                and margin >= 10
                and n >= 90
            ):
                continue
            cx, cy = round((x + 0.5) * 0.4 - 0.5), round((y + 0.5) * 0.4 - 0.5)
            # 端面下方必须有横贯管身，不能把管道反光点当成柄端。
            if not all(max(p[u, cy + v] for v in (4, 5, 6)) > p[u, cy] + 18 for u in range(cx - 1, cx + 2)):
                continue
            matches = []
            for slope in (-0.5, -0.25, 0, 0.25, 0.5):
                rails = []
                for rise in range(3, 10):
                    mid = cx + round(rise * slope)
                    v = cy - rise
                    top = median(p[mid + u, v] for u in (-1, 0, 1))
                    left = min(p[mid - u, v] for u in range(3, 6))
                    right = min(p[mid + u, v] for u in range(3, 6))
                    if top - max(left, right) >= 14 and top - min(left, right) >= 34:
                        rails.append(rise)
                if len(rails) >= 5 and max(rails) >= 8 and min(rails) <= 4:
                    matches.append((len(rails), slope))
            if matches:
                count = max(n for n, s in matches)
                slope = median(s for n, s in matches if n == count)
                candidates.append({"color": color, "tip": [cx, cy], "slope": slope, "rails": count})
    if len(candidates) == 1:
        return candidates[0]


def tip_views(image, box):
    x, y, e, f = [n * s for n, s in zip(box, image.size * 2)]
    if min(e - x, f - y) < 24 or not 0.65 < (e - x) / (f - y) < 1.45:
        return
    l, t = (x + e) / 2, (y + f) / 2
    samples = []
    for scale in (0.90, 0.94, 0.98):
        d = max(e - x, f - y) * scale
        if min(l, t, image.width - l, image.height - t) < d:
            return
        tile = image.crop(tuple(round(u) for u in (l - d, t - d, l + d, t + d)))
        one, flip = cross_grip(tile), cross_grip(ImageOps.mirror(tile))
        if (
            one
            and flip
            and one["color"] == flip["color"]
            and abs(one["slope"] + flip["slope"]) <= 0.25
            and abs(one["tip"][0] + flip["tip"][0] - 63) <= 1
        ):
            samples.append(dict(scale=scale, **one))
    return samples


def review_projection(image, review, check, audit):
    """风险筛查不报告开度，也不能替代现场阀位确认。"""
    if not eligible(audit) or any(matches_claim(ALARM, "refuted", o) for o in review["observations"]):
        return
    items = audit["lines"]
    if len(items) == 3:
        profiles = [profile(image, line) for line in items]
        audit["profiles"] = profiles
        idx = outlier(profiles)
        if idx is None:
            return
        pos = sorted(row["x"] for row in profiles).index(profiles[idx]["x"])
        fact = ("左侧", "中间", "右侧")[pos] + "阀柄投影明显短于同排另外两处，实际阀位需复核"
        method = "peer_projection"
    else:
        idx = 0
        line = items[0]
        a, b, c, d = pixels(image, line["pipe"])
        x, y, e, f = pixels(image, line["valve"])
        if c - a < 3 * (d - b) or not (a < x < e < c and y < b < f <= d):
            return
        views = tip_views(image, line["valve"])
        audit["tipViews"] = views
        if not views or len(views) < 2 or len({v["color"] for v in views}) != 1:
            return
        if max(v["slope"] for v in views) - min(v["slope"] for v in views) > 0.25:
            return
        if any(max(abs(a - b) for a, b in zip(v["tip"], views[0]["tip"])) > 3 for v in views):
            return
        fact = "阀柄端面可见，握把与支管呈较大夹角，实际阀位需复核"
        method = "cross_grip"
    record(review, check, items[idx]["valve"], fact, "supported")
    audit.update(reason=None, projection=method, selected=idx)
    check["evidenceBasis"] = "projection_risk"
