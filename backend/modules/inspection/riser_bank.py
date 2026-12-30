"""并排湿式报警阀：先归属立管，再核对盘旁的自由端。只确认局部关闭，不排除整组。"""

from PIL import Image, ImageOps

from backend.modules.inspection.detail_reads import ask, record
from backend.modules.inspection.image_evidence import candidate_regions, detail_content, owns_region
from backend.modules.inspection.instrument_reads import point
from backend.modules.inspection.visual_claims import matches_claim

ROD = "看这张局部图中心的阀门。先把圆形的操作盘和接在盘上的扁长杆区分开，忽略钢管、法兰、电线和圆盘上印的文字。只判断扁长杆是否实际从圆盘中心附近接出、另一端悬空，若两端不可辨则clear写false。按当前画面方向填写自由端相对圆盘中心的位置（左、右、上、下、未知）。只输出 JSON 对象，字段 disk 为是否能辨认圆盘的布尔值，free 为是否能辨认独立杆端的布尔值，tip 为方向，clear 为布尔值，note 用20字描述方向依据。"


def associations(regions, size):
    width, height = size

    def anchors(name):
        return [
            r["bbox"]
            for r in regions
            if not r.get("reviewOnly") and r["confidence"] >= 0.7 and r["name"].endswith("/" + name)
        ]

    cores = anchors("湿式报警阀")
    if len(cores) < 2:
        return
    pipes = anchors("配水管道")
    for r in regions:
        if r["confidence"] < 0.5 or not r["name"].endswith(("/进水口控制阀", "/出水口控制阀")):
            continue
        role = r["name"].split("/")[-1][:3]
        box = r["bbox"]
        x, y, e, f = box
        w, h = (e - x) * width, (f - y) * height
        if h < 32 or not 1.6 <= w / h <= 3.6 or min(x, y, 1 - e, 1 - f) < 0.005:
            continue
        # 只用本列上下游归属，不能按到整图中心的距离选择阀组。
        owners = [c for c in cores if x < (c[0] + c[2]) / 2 < e]
        if len(owners) != 1:
            continue
        core = owners[0]
        gap = y - core[3] if role == "进水口" else core[1] - f
        if not 0 <= gap * height <= 2.6 * w:
            continue
        links = []
        for p in pipes:
            cx = (p[0] + p[2]) / 2
            if (
                x < cx < e
                and core[0] < cx < core[2]
                and (p[3] - p[1]) * height > 3 * (p[2] - p[0]) * width
                and p[1] < min(y, core[1])
                and p[3] < min(f, core[1])
                and (min(y, core[1]) - p[3]) * height < w
            ):
                links.append(p)
        if len(links) == 1:
            yield role, box, core, links[0]


_TIP_NAMES = {"left": "左", "right": "右", "up": "上", "down": "下"}


def aligned_tip(rows):
    if len(rows) != 3:
        return None
    # 三视图可能混用中英文。只对枚举值做归一化，不从说明里猜方向，也不改原始读数。
    tips = []
    for row in rows:
        if not isinstance(row, dict) or not all(row.get(k) is True for k in ("disk", "free", "clear")):
            return None
        tip = row.get("tip")
        if not isinstance(tip, str):
            return None
        value = tip.strip().lower()
        tips.append(_TIP_NAMES.get(value, value))
    return tips[0] if tips in (["左", "右", "上"], ["右", "左", "下"]) else None


def tip_witness(tile, side):
    # 自由端应有一条相对上下背景突出的连续红带，整片红色管身不计。
    pixels = tile.resize((80, 48)).load()

    def red(x, y):
        r, g, b = pixels[x, y]
        return r - max(g, b)

    start = 4 if side == "左" else 65
    return any(
        sum(red(x, y) > max(10, red(x, y - 10) + 8, red(x, y + 10) + 8) for x in range(start, start + 11))
        >= 10
        for y in range(10, 38)
    )


def crossbar(image, read, core):
    """旋转复读无结果时，按初读端点在原图核实横杆及自由端，只提供疑点。"""
    first = read.get("first", {})
    if (
        read.get("rotated") != {}
        or read.get("tight")
        or read.get("verifiedPose")
        or read.get("pipeAxis") != "vertical"
        or first.get("axis") != "vertical"
        or first.get("kind") != "lever"
        or first.get("clear") is not True
        or not all(point(first.get(k)) for k in ("hub", "tip"))
    ):
        return
    x, y, r, b = [round(q * s) for q, s in zip(read["bbox"], image.size * 2)]
    w, h = r - x, b - y
    if h < 32 or not 1.5 <= w / h <= 3.6 or min(x, y, image.width - r, image.height - b) < 1:
        return
    left, top, right, bottom = read["window"]
    (cx, cy), (tx, ty) = [
        (left + u * (right - left) / 1000, top + v * (bottom - top) / 1000)
        for u, v in (first["hub"], first["tip"])
    ]
    if not (
        core[0] <= cx / image.width <= core[2]
        and x < cx < r
        and y < cy < b
        and x <= tx < r
        and y < ty < b
        and abs(cx - tx) >= 0.45 * w
        and abs(cy - ty) < 0.15 * abs(cx - tx)
    ):
        return
    side = "左" if tx < cx else "右"
    tile = image.crop((x, y, r, b))
    if [s for s in ("左", "右") if tip_witness(tile, s)] != [side]:
        return
    # 不能仅用红色指向开闭：杆身要连续，两侧有边界，自由端之外回到背景。
    pixels = image.load()

    def red(t, offset=0):
        u, v = round(tx + (cx - tx) * t), round(ty + (cy - ty) * t + offset * h)
        if not (0 <= u < image.width and y <= v < b):
            return None
        red, green, blue = pixels[u, v]
        return red - max(green, blue)

    for j in range(1, 15):
        mid, upper, lower = (red(j / 20, d) for d in (0, -0.2, 0.2))
        if None in (mid, upper, lower) or mid <= max(10, upper + 8, lower + 8):
            return
    if all(v is not None and v < 10 for v in (red(-0.08), red(-0.12))):
        return side


def retain_crossbar(image, review, check):
    label = check["label"]
    follow = review.get("followUp", {})
    audit = review.get("instrumentReview", {}).get(label, {})
    groups = audit.get("groups", [])
    if (
        review.get("captureContext") != "onsite"
        or review.get("error")
        or follow.get("error")
        or check["state"] != "uncertain"
        or len(groups) != 1
        or audit.get("riserReads")
        or label in review.get("conflicts", [])
        or label in follow.get("conflicts", [])
        or any(
            o.get("claim") == label for o in review.get("weakObservations", []) + follow.get("observed", [])
        )
    ):
        return
    group = groups[0]
    core = group["core"]
    hits = [
        (role, item["bbox"], side)
        for role, item in zip(group["roles"], group["reads"])
        if (side := crossbar(image, item, core))
    ]
    if len(hits) != 1:
        return
    role, box, side = hits[0]
    # 主体裁剪可能只含报警阀本体。只扩至同列且已配对的这只主阀，不能借用邻组边界。
    audit["selectedOwner"] = [
        min(box[0], core[0]),
        min(box[1], core[1]),
        max(box[2], core[2]),
        max(box[3], core[3]),
    ]
    conflict = [
        o["id"]
        for o in review["observations"]
        if o.get("claim") == label
        and owns_region(o["bbox"], box)
        and "平行" in o["text"]
        and not any(t in o["text"] for t in ("不平行", "未见", "无法", "非平行", "并非"))
    ]
    audit["crossbar"] = dict(role=role, side=side, bbox=box, reason="empty_rotation", contrary=conflict)
    note = "与全景读数不一致，" if conflict else ""
    review.setdefault("weakObservations", []).append(
        dict(
            id="main_crossbar",
            claim=label,
            bbox=box,
            reason="main_crossbar",
            text=f"{role}控制阀局部可见向{side}横伸的手柄，{note}疑似关闭。",
        )
    )


def inspect_bank(model, image, review, detections, usage, check):
    label = check["label"]
    if (
        review.get("captureContext") != "onsite"
        or check["state"] != "uncertain"
        or review.get("error")
        or review.get("followUp", {}).get("error")
    ):
        return
    if any(matches_claim(label, "refuted", o) for o in review["observations"]):
        return
    regions = candidate_regions(detections, include_review=True, limit=120)
    for role, box, core, pipe in associations(regions, image.size):
        audit = review.setdefault("instrumentReview", {}).setdefault(
            label, {"method": "valve_pair", "groups": []}
        )
        rows = audit.setdefault("riserReads", [])
        if len(rows) >= 3:
            break
        x, y, e, f = [n * s for n, s in zip(box, image.size * 2)]
        raw = image.crop([round(n) for n in (x, y, e, f)])
        sides = [side for side in ("左", "右") if tip_witness(raw, side)]
        if len(sides) != 1:
            continue
        d = (e - x) * 0.79
        l, t = (x + e) / 2, (y + f) / 2
        tile = image.crop(
            [
                round(n)
                for n in (max(0, l - d), max(0, t - d), min(image.width, l + d), min(image.height, t + d))
            ]
        )
        tile = tile.resize(
            tuple(round(s * 504 / max(tile.size)) for s in tile.size), Image.Resampling.LANCZOS
        )
        views = [
            ask(model, detail_content(view, ROD), usage)
            for view in (tile, ImageOps.mirror(tile), tile.transpose(Image.Transpose.ROTATE_270))
        ]
        rows.append({"role": role, "core": core, "pipe": pipe, "box": box, "views": views, "edge": sides[0]})
        if aligned_tip(views) != sides[0]:
            continue
        audit["selectedOwner"] = [
            min(box[0], core[0]),
            min(box[1], core[1]),
            max(box[2], core[2]),
            max(box[3], core[3]),
        ]
        record(
            review,
            check,
            box,
            f"并排阀组中有一只{role}控制阀手柄向{sides[0]}，与对应立管垂直，外观指示关闭。",
        )
        return
