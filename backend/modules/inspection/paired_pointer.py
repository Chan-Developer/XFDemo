"""柜面双旋钮：按各自的三角标志对刻度，不用整柜文字代替指向。"""

from math import atan2, degrees, hypot
from statistics import median

from PIL import ImageOps

from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.detail_reads import ask, record
from backend.modules.inspection.edge_review import crops
from backend.modules.inspection.image_evidence import (
    _open_image,
    candidate_regions,
    contains_detail,
    detail_content,
)
from backend.modules.inspection.panel_index import SCALE
from backend.modules.inspection.water_supply import MODE

CONTEXT = "核查拍摄环境，不判断按钮开关状态。区分实际在用或已装配的柜子现场、商品展示图或无法确认来源的特写。纯净背景、宣传字样或商品样机不能当作已安装现场。只报JSON：scene 取现场、商品或未知，assembled 为能否确认已装配到同一整柜的布尔值，wear 为是否明显可见使用痕迹，pair 为面板上所有的旋转式模式开关数量，service 为是否有检修、试验、停用标牌或手动运行指示灯亮起（有、无、未知），note 不超过40字写出环境依据。"
MARK = "只核实黑色转换开关实物。注意凸起握柄中间的金属螺钉。手柄的两个端部哪端表面有一个模压的小三角形实物箭头？不看面板文字，不猜开关状态。请仅返回JSON对象：mark 是是否看到三角的布尔值；end 是有三角标记的一端相对螺钉的位置（仅填左上、右上、左下、右下、未知），note 写出三角的颜色和位置，20字。"


def grip(tile):
    # 用暖色底板的中位亮度归一化。只保留连到中心的暗区，剔除外框。
    p = tile.resize((64, 48)).load()
    plate = [r for r, g, b in (p[x, y] for x in range(64) for y in range(48)) if r > g > b and r - b > 45]
    if len(plate) < 640:
        return None
    level = median(plate) * 0.65
    points = [
        (x, y)
        for x in range(10, 54)
        for y in range(12, 42)
        if max(p[x, y]) < level and max(p[x, y]) - min(p[x, y]) < 40
    ]
    todo = set(points)
    if not todo:
        return None
    seed = min(todo, key=lambda p: (p[0] - 31.5) ** 2 + (p[1] - 24) ** 2)
    if (seed[0] - 31.5) ** 2 + (seed[1] - 24) ** 2 > 49:
        return None
    points = [seed]
    todo.remove(seed)
    for x, y in points:
        for z in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if z in todo:
                todo.remove(z)
                points.append(z)
    # 主轴只约束斜率；有向端必须另读模压箭头及刻度。
    n = len(points)
    if not 120 <= n < 1050:
        return None
    x0 = sum(x for x, y in points) / n
    y0 = sum(y for x, y in points) / n
    xx = sum((x - x0) ** 2 for x, y in points)
    yy = sum((y - y0) ** 2 for x, y in points)
    xy = sum((x - x0) * (y - y0) for x, y in points)
    if not xx + yy:
        return None
    angle = degrees(atan2(2 * xy, xx - yy)) / 2
    aspect = hypot(2 * xy, xx - yy) / (xx + yy)
    if aspect > 0.25 and 22 <= abs(angle) <= 68:
        return "左上" if xy > 0 else "右上"
    return None


def joint_mode(reads):
    if len(reads) != 2:
        return None
    modes = []
    for r in reads:
        scale = r["scale"]
        marks = scale.get("marks")
        if (
            scale.get("location") != "above"
            or scale.get("legible") is not True
            or marks not in (["自动", "停", "手动"], ["手动", "停", "自动"])
        ):
            return None
        axis = r["axis"]
        opposite = {"左上": "右上", "右上": "左上"}.get(axis)
        if not opposite or [v.get("end") for v in r["views"] if v.get("mark") is True] != [axis, opposite]:
            return None
        modes.append(marks[0 if axis == "左上" else -1])
    return modes[0] if modes[0] == modes[1] else None


def _field_view(row):
    return (
        row.get("scene") == "现场"
        and row.get("wear") is True
        and row.get("assembled") is True
        and row.get("pair") == 2
        and row.get("service") == "无"
    )


def field_pair(rows):
    return len(rows) == 2 and all(_field_view(row) for row in rows)


def _paired_views(model, image, scene, reads, usage):
    """整柜与两处局部一起核对。反射视图只读箭头，不让反字污染刻度。"""
    tiles = [next(crops(image, r["box"])) for r in reads]
    context = []
    for flip in (False, True):
        views = [scene, *tiles]
        if flip:
            views = [ImageOps.mirror(t) for t in views]
        prompt = (
            "图1为整柜，图2、3为两只旋钮的独立局部。图1：" + CONTEXT
            + "图2、3分别按以下规则读取：" + MARK
            + ("本轮不要抄字。" if flip else "每张局部还需抄录上方从左到右三个刻度，模糊时填空串。")
            + "合并为一个JSON：context填图1的对象，switches按图2、3的顺序给两个对象，"
            + ("各含mark、end、note。" if flip else "各含mark、end、note、刻度位置location(above或other)、刻度字符串数组marks、刻度均清楚的布尔值legible。")
        )
        content = [detail_content(t, "")[0] for t in views] + [{"type": "text", "text": prompt}]
        result = ask(model, content, usage)
        ctx, switches = result.get("context"), result.get("switches")
        if not isinstance(ctx, dict):
            break
        context.append(ctx)
        if (not _field_view(ctx) or not isinstance(switches, list) or len(switches) != 2
                or not all(isinstance(s, dict) for s in switches)):
            break
        for r, switch in zip(reads, switches):
            if not flip:
                r["scale"] = {key: switch.get(key) for key in ("marks", "location", "legible")}
            r.setdefault("views", []).append(switch)
    return context


def inspect_pair(model, source, review, detections, usage):
    check = next(
        (c for c in review.get("checks", []) if c["label"] == MODE and c["state"] == "uncertain"), None
    )
    follow = review.get("followUp", {})
    if (
        not check
        or review.get("error")
        or follow.get("error")
        or MODE in review.get("conflicts", [])
        or MODE in follow.get("conflicts", [])
    ):
        return
    if (
        review.get("captureContext") not in ("onsite", "product")
        or review.get("bankSelectors")
        or review.get("selectorRead")
    ):
        return
    panels = [r for r in review.get("stateReadings", []) if r.get("part") == "控制柜"]
    if len(panels) != 1 or panels[0].get("result") is not None or panels[0].get("localPose"):
        return
    raw = panels[0].get("raw") or {}
    if raw.get("device") != "pump_panel":
        return
    # 整柜初读只有检修分类，未定位标牌，不能借此跳过物理挡位核对。
    disputed = (
        is_local_q4(model) and review.get("captureContext") == "onsite"
        and raw.get("service") == "maintenance" and raw.get("clear") is True
        and raw.get("manual_light") == raw.get("auto_light") == "unknown"
        and raw.get("pointer") == "manual" and raw.get("pointer_text") == "手动"
        and not panels[0].get("lampStrip")
        and not any(w in o.get("text", "") for w in ("检修", "维护", "试验", "停用")
                    for o in review.get("observations", []) + review.get("weakObservations", []))
    )
    if not disputed and (raw.get("service") not in ("normal", "unknown")
                         or raw.get("manual_light") != "off" or raw.get("auto_light") != "off"):
        return
    # 商品域不放开整柜判定。仅当现场痕迹及装配关系均被独立复核时，记录旋钮的局部机械位置。
    if review["captureContext"] == "product" and not any(
        o.get("readable") and any(w in o.get("text", "") for w in ("磨损", "污渍", "使用痕迹"))
        for o in review.get("observations", [])
    ):
        return
    regions = candidate_regions(detections, limit=120)
    boxes = sorted(r["bbox"] for r in regions if r["name"] == "消防供水设施/水泵控制柜/手动自动状态转换开关")
    cabinet = [r["bbox"] for r in regions if r["name"].endswith("/消防设备控制柜") and r["confidence"] >= 0.6]
    if (
        len(cabinet) != 1
        or len(boxes) != 2
        or boxes[0][2] >= boxes[1][0]
        or min(b[3] for b in boxes) <= max(b[1] for b in boxes)
    ):
        return
    if any(r["confidence"] < 0.8 for r in regions if r["bbox"] in boxes) or not all(
        contains_detail(b, cabinet[0]) and contains_detail(b, panels[0]["bbox"]) for b in boxes
    ):
        return
    image = _open_image(source)
    if not image or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    reads = []
    for b in boxes:
        tile = image.crop([round(n * s) for n, s in zip(b, image.size * 2)])
        axis = grip(tile) if min(tile.size) >= 96 else None
        if not axis:
            return
        reads.append({"box": b, "axis": axis})
    scene = image.resize((896, 672))
    audit = review.setdefault("instrumentReview", {}).setdefault(MODE, {"method": "paired_pointer"})
    if disputed:
        audit["serviceConflict"] = True
        context = _paired_views(model, image, scene, reads, usage)
    else:
        context = [ask(model, detail_content(t, CONTEXT), usage) for t in (scene, ImageOps.mirror(scene))]
    audit["pointerPair"] = {"context": context, "reads": reads}
    if not field_pair(context):
        return
    if not disputed:
        for r in reads:
            tile = next(crops(image, r["box"]))
            r["scale"] = ask(model, detail_content(tile, SCALE), usage)
            r["views"] = [ask(model, detail_content(t, MARK), usage) for t in (tile, ImageOps.mirror(tile))]
    mode = joint_mode(reads)
    if not mode:
        return
    audit["pointerPair"]["position"] = mode
    # 没有现场运行与检修证据时不由局部照片认定手动隐患。
    if mode == "自动":
        audit["selectedOwner"] = cabinet[0]
        record(
            review,
            check,
            [boxes[0][0], min(b[1] for b in boxes), boxes[1][2], max(b[3] for b in boxes)],
            "两只转换开关的指针均指向自动挡。",
            "refuted",
        )
