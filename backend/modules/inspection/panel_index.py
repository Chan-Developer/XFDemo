"""将刻度识别与物理指向分开核验。没有定位标记不采用长柄朝向。"""

from math import cos, degrees, pi, sin

from PIL import Image, ImageOps

from backend.modules.inspection.detail_reads import ask, record
from backend.modules.inspection.image_evidence import (
    candidate_regions,
    contains_detail,
    detail_content,
)

SCALE = """抄录中心旋钮手自动模式的档位牌，每档单独一项。常见刻度有停、手动、自动，顺序可能不同，严格按图上从左往右抄写。
若为电压表或电压相位选择开关，marks只填["voltage"]。空白、反光、相邻铭牌不能猜。
分清文字贴在旋钮上方、下方还是印在旋钮外环。不要判断开关状态。
返回JSON：{"marks":["左","中","右"]或["左","右"]或[],"location":"above|below|ring|unknown","legible":true或false}"""


def plate_crop(image, box):
    x, y, r, b = [v * s for v, s in zip(box, image.size * 2)]
    w, h = r - x, b - y
    pad = 0.42
    edges = [
        max(0, x - pad * w),
        max(0, y - pad * h),
        min(image.width, r + pad * w),
        min(image.height, b + pad * h),
    ]
    tile = image.crop([round(t) for t in edges])
    return tile.resize(tuple(round(512 * n / max(tile.size)) for n in tile.size), Image.Resampling.LANCZOS)


def stripe(image, location):
    # 通过深色圆盘和浅色金属外圈的环向反差拟合圆心，不假设检测框中心是旋钮中心。
    mono = image.convert("L").resize((160, 160))
    p = mono.load()
    theta = [i * pi / 24 for i in range(48)]
    circles = {r: [(round(cos(t) * r), round(sin(t) * r)) for t in theta] for r in range(17, 56)}

    def score(x, y, r):
        if min(x, y, 159 - x, 159 - y) < r + 2:
            return -1
        rim = [p[x + i, y + j] for i, j in circles[r]]
        inner = [p[x + i, y + j] for i, j in circles[round(0.8 * r)]]
        return sum(min(160, a - b) if b < 105 else -80 for a, b in zip(rim, inner)) / 48

    cy = 50 if location == "below" else 109
    circles_found = sorted(
        (score(x, y, r), x, y, r)
        for x in range(62, 98, 2)
        for y in range(cy - 28, cy + 29, 2)
        for r in range(25, 56, 2)
    )[-16:]

    def sample(t, k, d=0):
        return p[round(x + r * (cos(t) * k - sin(t) * d)), round(y + r * (sin(t) * k + cos(t) * d))]

    def profile(t):
        return [round(sum(sample(t, i / 20, d) for d in (-0.035, 0, 0.035)) / 3) for i in range(-16, 17)]

    def contrast(t):
        return (
            sum(
                sample(t, i / 20) - max(sample(t, i / 20, -0.22), sample(t, i / 20, 0.22))
                for i in range(-13, 14)
            )
            / 27
        )

    found = []
    for score0, x, y, r in circles_found:
        if score0 < 50:
            continue
        peak, t = max((contrast(t), t) for t in [i * pi / 90 for i in range(90)])
        found.append((peak + score0, peak, t, score0, x, y, r))
    if not found:
        return {}
    _, peak, t, score0, x, y, r = max(found)
    out = {
        "rim": round(score0),
        "circle": [x, y, r],
        "contrast": round(peak),
        "angle": round(degrees(t)),
        "axis": profile(t),
    }

    if score0 < 50 or peak < 75 or not 24 <= abs(degrees(t) - 90) <= 66:
        return out
    # 指示点是白条两段间唯一的暗缺口，外圈和白条的两个端点不参与。
    axis = out["axis"]
    gaps = [d for d in range(5, 28) if axis[d] < 65 and min(axis[d - 4], axis[d + 4]) >= 95]
    if not gaps or max(gaps) - min(gaps) > 4:
        return out
    offset = sum(gaps) / len(gaps) - 16
    if abs(offset) < 4 or (offset > 0) != (location == "below"):
        return out
    out["side"] = "right" if offset * cos(t) > 0 else "left"
    return out


def arrow(image):
    """红三角用相对于中心螺钉的位置定向，排除柄尾和相位表。"""
    pixels = image.resize((120, 120)).load()
    screw, mark = [], []
    for x in range(30, 90):
        for y in range(30, 90):
            r, g, b = pixels[x, y]
            if r > 135 and r - max(g, b) > 65:
                mark.append((x, y))
            elif max(r, g, b) < 128 and 46 < x < 74 and 46 < y < 74:
                screw.append((x, y))
    if not 20 <= len(mark) <= 200 or len(screw) < 40:
        return {}

    def mean(points):
        return [sum(line) / len(points) for line in zip(*points)]

    x, y = mean(screw)
    u, v = mean(mark)
    if any(abs(a - u) > 10 or abs(b - v) > 10 for a, b in mark) or not (
        5 < abs(x - u) < 24 and 5 < y - v < 24
    ):
        return {}
    return {"screw": [x, y], "tip": [u, v], "side": "left" if u < x else "right"}


def _unread_pointer(previous):
    raw, initial = previous.get("raw") or {}, previous.get("initial") or {}
    if previous.get("reason") != "ambiguous_pointer" or raw.get("clear") is not False:
        return False
    return all(
        row.get(key) in (None, "", "unknown", "未知")
        for row, keys in ((raw, ("position", "pointer_text")), (initial, ("pointer", "pointer_text")))
        for key in keys
    )


def locate(model, image, box, usage, previous):
    tile = image.crop([round(s * v) for s, v in zip(image.size * 2, box)])
    if min(tile.size) < 64:
        return {"bbox": box, "scale": {}}
    plate = plate_crop(image, box)
    scale = ask(model, detail_content(plate, SCALE), usage)
    data = {"bbox": box, "scale": scale}
    marks, location = scale.get("marks"), scale.get("location")
    if not scale.get("legible") is True:
        return data
    if location == "ring" and marks in (["手动", "自动"], ["自动", "手动"]):
        data["indicator"] = arrow(tile)
    elif (
        location in ("above", "below")
        and marks in (["手动", "停", "自动"], ["自动", "停", "手动"])
        and (previous.get("reason") == "stop_position" or _unread_pointer(previous))
        and previous.get("selector") == box
        and previous.get("raw", {}).get("marks") == marks
    ):
        indicator = data["indicator"] = stripe(tile, location)
        if previous["reason"] == "ambiguous_pointer" and indicator.get("side"):
            # 两次读到同一套刻字但没读出指针。反射后标记必须换侧，排除不稳定的圆心拟合。
            mirrored = data["mirrored"] = stripe(ImageOps.mirror(tile), location)
            opposite = {"left": "right", "right": "left"}[indicator["side"]]
            if mirrored.get("side") != opposite:
                data["reason"] = "unstable_index"
                return data
    side = data.get("indicator", {}).get("side")
    if side:
        data["mode"] = marks[0 if side == "left" else -1]
    return data


def verify_selector(model, image, review, detections, usage, check, owner, *, tentative=None):
    boxes = [
        r["bbox"]
        for r in candidate_regions(detections)
        if r["name"].endswith("手动自动状态转换开关")
        and contains_detail(r["bbox"], owner)
        and r["confidence"] >= 0.65
    ]
    if not 1 <= len(boxes) <= 2:
        return
    if tentative:
        # 初读给出挡位但不清晰：先独立找原图标记，不因文字猜测扩大复读范围。
        regions = candidate_regions(detections, limit=120)
        cabinets = [r for r in regions if r["name"].endswith("/消防设备控制柜")]
        all_switches = [r for r in regions if r["name"].endswith("手动自动状态转换开关")]
        if len(cabinets) != 1 or cabinets[0]["confidence"] < .6 or len(all_switches) != len(boxes):
            return
        tiles = [image.crop([round(s * v) for s, v in zip(image.size * 2, b)]) for b in boxes]
        # 只采纳柜内唯一的实物标记。其余框只能排除为电压选择器，不能为挡位投票。
        active = [b for b, tile in zip(boxes, tiles) if arrow(tile)]
        if (any(min(t.size) < 64 for t in tiles) or len(active) != 1
                or not contains_detail(active[0], cabinets[0]["bbox"])):
            return
    reads = [locate(model, image, b, usage, review.get("selectorRead") or {}) for b in boxes]
    review.setdefault("instrumentReview", {})[check["label"]] = {"method": "index_point", "reads": reads}
    # 柜内另一只旋钮必须明确是电压表选择器，不得把未读出的第二只泵开关排除。
    modes = [r for r in reads if r.get("mode")]
    others = [r for r in reads if not r.get("mode")]
    if len(modes) != 1 or any(not voltage_scale(r["scale"]) for r in others):
        return
    item = modes[0]
    if tentative and (item["mode"] != tentative or item["scale"].get("location") != "ring"
                      or item["bbox"] != active[0]):
        review["instrumentReview"][check["label"]]["reason"] = "conflicting_pointer"
        return
    state = "supported" if item["mode"] == "手动" else "refuted"
    record(review, check, item["bbox"], "控制柜转换开关指示标记指向" + item["mode"] + "挡。", state)


def voltage_scale(scale):
    marks = scale.get("marks")
    if not isinstance(marks, list) or not all(isinstance(m, str) for m in marks):
        return False
    marks = [m.upper() if m != "voltage" else m for m in marks]
    return scale.get("legible") is True and (
        marks == ["voltage"]
        or (len(set(marks) & {"UAB", "UBC", "UCA"}) >= 2 and set(marks) <= {"0", "UAB", "UBC", "UCA"})
    )
