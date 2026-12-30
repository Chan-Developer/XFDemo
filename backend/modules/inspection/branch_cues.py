"""支管的间接风险线索。投影不能确定机械开度，禁止写入阀位读数。"""

import itertools
import re
from statistics import median

from PIL import Image, ImageOps

from backend.modules.inspection.branch_projection import eligible, pixels
from backend.modules.inspection.detail_reads import ALARM, PIPE, record
from backend.modules.inspection.visual_claims import matches_claim

DELAY = PIPE.rsplit("/", 1)[0] + "/延迟器"


def aligned(box, other):
    if not box or not other:
        return False
    return all(abs(a - b) <= 0.12 * (box[j % 2 + 2] - box[j % 2]) for j, (a, b) in enumerate(zip(box, other)))


def crossing(image, box, tank, *, mirror=False):
    """支管拐弯处不用整个框的长边作轴向。以延迟器出口为中心找连续竖管。"""
    x, y, e, f = pixels(image, box)
    a, _, b, d = pixels(image, tank)
    h = f - y
    mid = round((a + b) / 2)
    if not (h >= 20 and 1.2 * h <= e - x <= 2.4 * h and x < mid < e and 0 < y - d <= 1.5 * h):
        return
    if y < h or f > image.height or min(mid, image.width - mid) < h:
        return
    tile = image.crop((mid - h, y - h, mid + h, f)).resize((64, 64), Image.Resampling.BILINEAR)
    if mirror:
        tile = ImageOps.mirror(tile)
    # 仅用低饱和度的实物轮廓。彩色标注、邻阀彩柄均不补作通道或杆身。
    rgb = tile.load()
    p = tile.convert("L").load()

    def dark(u, v, level):
        c = rgb[u, v]
        return max(c) - min(c) < 36 and p[u, v] < level

    # 下接管可稍倾斜，不能在两侧分别挑选无关的竖线。
    for cx in range(27, 38):

        def shaft(v, cx=cx):
            return (
                sum(dark(u, v, 117) for u in range(cx - 2, cx + 3)) >= 4
                and max(p[cx - 10, v], p[cx + 10, v]) > median(p[u, v] for u in range(cx - 2, cx + 3)) + 36
            )

        for row in range(32, 45):
            if not dark(cx, row, 56):
                continue
            ridge = [
                u
                for u in range(cx - 20, cx + 21)
                if dark(u, row, 56) and min(p[u, row - 4], p[u, row + 4]) - p[u, row] >= 22
            ]
            if len(ridge) < 16 or min(ridge) > cx - 5 or max(ridge) < cx + 5:
                continue
            if max(b - a for a, b in itertools.pairwise(ridge)) > 5:
                continue
            upper = sum(shaft(v) for v in range(row - 18, row - 6))
            lower = sum(shaft(v) for v in range(row + 5, row + 15))
            if upper >= 9 and lower >= 7:
                return {
                    "center": [63 - cx if mirror else cx, row],
                    "bar": len(ridge),
                    "upper": upper,
                    "lower": lower,
                }


def _delay_above(box, regions):
    tanks = [
        r["bbox"]
        for r in regions
        if r["name"] == DELAY
        and r["confidence"] >= 0.75
        and box[0] < sum(r["bbox"][::2]) / 2 < box[2]
        and r["bbox"][3] < box[1]
    ]
    return tanks[0] if len(tanks) == 1 else None


def retain_branch_clue(image, review, check, audit, regions):
    """未决的单支管只保留疑点，不用邻管、颜色或投影判断开度。"""
    follow = review.get("followUp", {})
    if (
        check.get("label") != ALARM
        or check.get("state") != "uncertain"
        or review.get("captureContext") != "onsite"
        or review.get("error")
        or follow.get("error")
        or ALARM in review.get("conflicts", [])
        or ALARM in follow.get("conflicts", [])
        or not eligible(audit)
        or len(audit["lines"]) != 1
        or len(audit["mirror"]) != 1
        or any(
            o.get("claim") == ALARM for o in review.get("weakObservations", []) + follow.get("observed", [])
        )
    ):
        return
    line = audit["lines"][0]
    box, mirrored = line["valve"], audit["mirror"][0]
    if not aligned(box, mirrored):
        return
    if line["reason"] == "unconfirmed_handle":
        return _retain_offset(image, review, audit, line, mirrored)
    if line["reason"] != "small_valve":
        return
    a, _, c, _ = pixels(image, line["pipe"])
    x, _, e, _ = pixels(image, box)
    if a < x < e < c or min(abs(x - a), abs(e - c)) >= 0.65 * (e - x):
        return
    notes = [o for o in review["observations"] if o.get("claim") == ALARM]
    if len(notes) != 1 or any(matches_claim(ALARM, "refuted", o) for o in review["observations"]):
        return
    note = notes[0]
    text = note["text"]
    if (
        note.get("kind") != "visual"
        or not aligned(box, note.get("bbox"))
        or not re.search("报警(?:管路|支管).{0,6}(?:手柄|阀柄|扁柄)", text)
        or re.search(
            "手轮|标牌|挂牌|疑似|(?:未见|没有|未发现|不见|看不到|无法确认).{0,10}柄|遮挡|无法辨"
            "|刻字|阀轴|已开|全开|开位|开度指示|阀位指示|开关指示|位置指针|位置标识", text
        )
    ):
        return
    tank = _delay_above(box, regions)
    if not tank or tank != _delay_above(mirrored, regions):
        return
    # 使用反投影框重新取样，比较同一延迟器下方交点；不是第二张独立照片。
    first = crossing(image, box, tank)
    second = crossing(image, mirrored, tank, mirror=True)
    if not first or not second:
        return
    # shaft 在交点左右各采两列。两次从相反方向取首个命中，五列窗口必须相交。
    cx, cy = first["center"]
    mx, my = second["center"]
    if abs(cx - mx) >= 5 or abs(cy - my) > 3:
        return
    contrary = any(
        re.search("开启|打开", part) and not re.search("不|无|未|否|非|难|没|模糊|看不清", part)
        for part in re.split("[，,。；;]", text)
    )
    audit["elbowClue"] = dict(
        original=first, mirrored=second, tank=tank, reference=note["id"], contrary=contrary
    )
    conflict = "全景看似开启，但" if contrary else ""
    review.setdefault("weakObservations", []).append(
        dict(
            id="branch_elbow",
            claim=ALARM,
            bbox=box,
            reason="branch_elbow",
            text=f"{conflict}延迟器下方横杆与竖管交叉，报警支管阀门疑似关闭。横杆与阀轴的连接不清。",
        )
    )


def _silhouettes(p, lo, hi, limit):
    """找连续暗色上缘。核对柄下留白、杆身下接宽管；单独一条投影不成立。"""

    def top(x):
        for v in range(lo, hi):
            if p[x, v - 3] > 176 and p[x, v] < limit and p[x, v + 3] < limit:
                return v

    edges = []
    for x in range(10, 191):
        y = top(x)
        if y is not None and (not edges or abs(edges[-1][1] - y) <= 5):
            edges.append((x, y))
            continue
        if 26 <= len(edges) <= 68:
            yield edges
        edges = [] if y is None else [(x, y)]


def _handles(p, lo, hi, limit):
    for edge in _silhouettes(p, lo, hi, limit):
        n = len(edge)
        x = edge[0][0]
        y = round(median(v for _, v in edge[5:12]))
        end = edge[-1][0]
        # 以柄根为锚，末端下方必须有空隙，排除阴影块、线缆及交叠手柄。
        if end > 183 or x < 18:
            continue
        if sum(p[u, y + v] > 170 for u in range(end - 8, end) for v in range(26, 32)) < 36:
            continue
        stem = sum(min(p[u, y + v] for u in range(x - 6, x + 11)) < limit for v in range(6, 37))
        if stem < 26:
            continue
        pipe = next(
            (
                v
                for v in range(32, 58)
                if sum(p[u, y + v] < limit + 20 for u in range(x - 15, end + 5)) >= 0.8 * (n + 20)
            ),
            None,
        )
        if pipe is None:
            continue
        slope = (median(v for _, v in edge[-7:-2]) - median(v for _, v in edge[n // 3 : n // 3 + 5])) / (
            n - n // 3 - 7
        )
        yield {"x": x, "y": y, "width": n, "pipe": pipe, "slope": round(slope, 2)}


def _one_view(image, box):
    """光照形成的第二轮廓只能提示纵深差，不能当作第二只阀或第二张独立照片。"""
    x, y, e, f = pixels(image, box)
    h = f - y
    if not (h >= 80 and 0.45 * h <= e - x <= h and y >= h * 1.5):
        return
    center = round((x + e) / 2)
    if min(center, image.width - center) < h:
        return
    tile = image.crop((center - h, y - round(h * 1.5), center + h, f)).resize((200, 250)).convert("L")
    # 以浅色背景作曝光参照，低反差或暗背景不做影形匹配。
    white = sorted(tile.getdata())[round(tile.width * tile.height * 0.9)]
    if white < 170:
        return
    tile = tile.point(lambda v: v * 220 / white)
    hits = []
    for side, view in ((1, tile), (-1, ImageOps.mirror(tile))):
        p = view.load()
        bodies = [
            r
            for r in _handles(p, 137, 179, 135)
            if 64 <= r["x"] <= 102 and 100 <= r["x"] + r["width"] <= 140 and abs(r["slope"]) <= 0.15
        ]
        if len(bodies) != 1:
            continue
        real = bodies[0]
        # 墙上可能还有其他管件的影子。分层提取，重叠带去重。
        shades = {}
        for lo in (6, 30, 54, 78):
            for r in _handles(p, lo, lo + 40, 110):
                anchor = (r["x"], r["y"])
                if anchor not in shades or r["width"] > shades[anchor]["width"]:
                    shades[anchor] = r
        for shade in shades.values():
            if (
                abs(real["x"] - shade["x"]) <= 50
                and 0.72 <= shade["width"] / real["width"] <= 1.45
                and abs(real["pipe"] - shade["pipe"]) <= 18
                and 0.30 <= abs(shade["slope"] - real["slope"]) <= 1.2
            ):
                hits.append({"side": side, "grip": real, "shadow": shade})
    if len(hits) == 1:
        return hits[0]


def parallax(image, box):
    x, y, e, f = box
    views = []
    # 向外扩框保留可能被截断的阀杆和管身，至少两档尺度相符才提示。
    for k in (0, 0.02, 0.04, 0.06):
        margin = k * (f - y)
        cue = _one_view(image, [x, y - margin, e, f + margin])
        if cue:
            views.append(dict(padding=k, **cue))
    if len(views) < 2 or len({v["side"] for v in views}) != 1:
        return
    for key in ("grip", "shadow"):
        for field, delta in (("x", 12), ("width", 18), ("slope", 0.25)):
            values = [v[key][field] for v in views]
            if max(values) - min(values) > delta:
                return
    return {"views": views}


def _retain_offset(image, review, audit, line, mirrored):
    """金属柄没有可分割的彩色掩码。用两次定位核对轮廓，不改变阀位读数。"""
    reads = line.get("reads", [])
    if line.get("axis") != "x" or len(reads) != 1:
        return
    handle = reads[0]
    if (
        handle.get("attached") is not True
        or handle.get("bar") != "x"
        or handle.get("shape") != "long"
        or handle.get("color") != "metal"
    ):
        return
    box = line["valve"]
    for note in review["observations"]:
        if matches_claim(ALARM, "refuted", note):
            return
        if note.get("claim") == ALARM or aligned(box, note.get("bbox")):
            if re.search("开启|打开|平行|已开|全开|开位|处于开|手轮|遮挡|看不清", note.get("text", "")):
                return
    a, b, c, d = pixels(image, line["pipe"])
    if c - a <= 3 * (d - b):
        return
    cues = []
    for region in (box, mirrored):
        x, y, e, f = pixels(image, region)
        if not (a < x < e < c and y < b < f <= d):
            return
        cue = parallax(image, region)
        if not cue:
            return
        cues.append(cue)
    views = cues[0]["views"] + cues[1]["views"]
    if len({v["side"] for v in views}) != 1:
        return
    for part in ("grip", "shadow"):
        slopes = [v[part]["slope"] for v in views]
        if max(slopes) - min(slopes) > 0.25:
            return
    audit["offsetClue"] = dict(original=cues[0], mirrored=cues[1])
    review.setdefault("weakObservations", []).append(
        dict(
            id="branch_offset",
            claim=ALARM,
            bbox=box,
            reason="branch_offset",
            text="报警支管阀柄与墙面投影角度不一致，阀门疑似关闭，实际开度未确认。",
        )
    )


def inspect_cues(image, review, check, audit, regions):
    """只处理未决的单支管，原框和镜像都须定位到同一个阀。"""
    if check.get("state") != "uncertain" or not eligible(audit) or len(audit["lines"]) != 1:
        return
    line = audit["lines"][0]
    box = line["valve"]
    if len(audit["mirror"]) != 1 or not aligned(box, audit["mirror"][0]):
        return
    notes = [o for o in review["observations"] if o.get("claim") == ALARM]
    if any(matches_claim(ALARM, "refuted", o) for o in review["observations"]) or any(
        re.search("开启|打开|平行|全开|处于开", o.get("text", "")) for o in notes
    ):
        return
    x, y, e, f = pixels(image, box)
    a, b, c, d = pixels(image, line["pipe"])
    if (
        line["reason"] == "small_valve"
        and min(abs(x - a), abs(e - c)) < 0.65 * (e - x)
        and not (a < x < e < c)
    ):
        if not any(
            aligned(box, o.get("bbox"))
            and re.search(r"(?:横向|水平)", o.get("text", ""))
            and not re.search(r"并非|不呈|看不清|无法确认|不确定", o.get("text", ""))
            for o in notes
        ):
            return
        tank = _delay_above(box, regions)
        if not tank:
            return
        cue = crossing(image, box, tank)
        method = "riser_crossing"
        fact = "延迟器下方可见横杆与竖向接管交叉，阀柄归属和开闭位置需复核"
    elif (
        line["reason"] == "unconfirmed_handle"
        and a < x < e < c
        and c - a > 3 * (d - b)
        and y < b < f <= d
        and any(
            r.get("color") == "black" and r.get("attached") is True and r.get("bar") == "x"
            for r in line.get("reads", [])
        )
    ):
        cue = parallax(image, box)
        method = "offset_silhouette"
        fact = "支管阀柄较短，实物和墙面投影角度不一致，阀位需复核"
    else:
        return
    if not cue:
        return
    record(review, check, box, fact, "supported")
    check["evidenceBasis"] = "projection_risk"
    audit.update(reason=None, projection=method, selected=0, geometry=cue)
