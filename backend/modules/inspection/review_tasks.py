"""只规划下一次取景和核查范围。定位候选、模型建议框都不能直接用作判定证据。"""
from backend.modules.inspection.check_plan import decode_checks
from backend.modules.inspection.facility_checks import EXTENDED_TYPES, PIN, SEQUENCER, WIRING
from backend.modules.inspection.visual_claims import SITE_SIGN, SPRINKLER
from backend.modules.inspection.water_context import surroundings
from backend.modules.inspection.image_evidence import (
    _open_image, candidate_regions, normalized_box, owns_region, review_box, same_subject,
)


def detail_hints(data, items, detections):
    """只接受同一问题、同一主体内唯一的细节线索，不把模型自由文本带入下一轮。"""
    targets = {item["label"]: item.get("subjectBox", detections.get("subjectBox")) for item in items}
    hints = {}
    for row in decode_checks(data.get("checks"), targets, []):
        label = row["label"]
        owner = normalized_box(targets.get(label))
        box = review_box(row.get("focus_bbox"), data.get("bbox_format"))
        if owner and box and row.get("state") == "uncertain" and owns_region(box, owner):
            hints[label] = box
    return hints


def pin_joint(candidates, owner):
    """单表灭火器：沿表盘与压把交界找销孔，不预设握柄朝向。只用于取景。"""
    if not owner:
        return
    dials = [box for name, box in candidates if name == "灭火器/压力指示器" and owns_region(box, owner)]
    if len(dials) != 1:
        return
    x, y, r, b = dials[0]
    w, h = r-x, b-y
    sides = set()
    for name, (left, top, right, bottom) in candidates:
        if name != "灭火器/提压把" or bottom < y or top > b or left > r+w*.3 or right < x-w*.3:
            continue
        if not owns_region([left, top, right, bottom], owner):
            continue
        if right > r+w*.24 and left > x-w*.24:
            sides.add(r)
        if left < x-w*.24 and right < r+w*.24:
            sides.add(x)
    if len(sides) == 1:
        edge = sides.pop()
        return [max(0, edge-.35*w), max(0, y-.10*h), min(1, edge+.35*w), min(1, y+.66*h)]


def _targets(item, review, detections, candidates):
    label = item["label"]
    owner = normalized_box(item.get("subjectBox") or detections.get("focusBox") or detections.get("subjectBox"))
    hint = review.get("detailHints", {}).get(label)
    if label == PIN:
        joint = pin_joint(candidates, owner)
        if joint:
            yield "压把根部与表盘交界", joint
    if hint:
        yield "待辨部位", hint
    for name, box in candidates:
        if name in item["components"] and (not owner or same_subject(box, owner)):
            yield name, box
    for fact in review["observations"]:
        if fact.get("claim") == label and owner and same_subject(fact["bbox"], owner):
            yield "首轮观察区域", fact["bbox"]
    if owner:
        yield "第二设备" if "subjectBox" in item else "主体复核区域", owner


def _view(name, box, size, padding):
    x, y, right, bottom = box
    w, h = size
    dx, dy = (right - x) * w, (bottom - y) * h
    if min(dx, dy) < 8:
        return None
    # 细节周围一并保留进线走向、连接端或销孔边缘，裁剪位置始终按原图计算。
    pad = max(4, round(padding * max(dx, dy)))
    window = [max(0, round(x*w)-pad), max(0, round(y*h)-pad),
              min(w, round(right*w)+pad), min(h, round(bottom*h)+pad)]
    if window == [0, 0, w, h]:
        return None
    return {"name": name, "bbox": [round(v / d, 6) for v, d in zip(window, (w, h, w, h))],
            "window": window}


def _duplicate(window, previous):
    # 同一物体的检测框与视觉观察框常只差几个像素；这种平移不是新证据。
    x, y, right, bottom = window
    for a, b, r, d in previous:
        common = max(0, min(right, r)-max(x, a)) * max(0, min(bottom, d)-max(y, b))
        if common >= .9 * max((right-x)*(bottom-y), (r-a)*(d-b)):
            return True
    return False


def _new_views(item, targets, size, shown, *, grouped_signs=False):
    # 线路需要沿灯具追踪至线管端点，销孔需要压把枢轴附近的近景。
    pads = {WIRING: (.8, .25), PIN: (.12, .35)}.get(item["label"], (.32, .08))
    if grouped_signs:
        pads = (.08,)
    views = []
    # 顺序器安装位通常只占整个门框的一小段。保留两端闭门器作参照，
    # 仅在已绑定到同一扇门的唯一门框上取上沿，不从门扇位置臆造安装位。
    if item["label"] == SEQUENCER:
        frames = [box for name, box in targets if name == "防火门/门框"]
        if len(frames) == 1:
            x, y, right, bottom = frames[0]
            width = (right - x) * size[0]
            height = (bottom - y) * size[1]
            end = bottom if height < .5 * width else y + .28 * (bottom - y)
            header = _view("门框上沿与两端连接件", (x, y, right, end), size, .11)
            if header and not _duplicate(header["window"], shown):
                views.append(header)
    if item["label"] == SPRINKLER:
        # 喷头周围保留安装面，局部轮廓和天花板颜色必须同时可见。
        pads = (.7, .32)
    for name, box in targets:
        for pad in pads:
            view = _view(name, box, size, pad)
            if not view or _duplicate(view["window"], shown + [v["window"] for v in views]):
                continue
            views.append(view)
            if len(views) == 2:
                return views
            if item["label"] not in (WIRING, PIN):
                break
    if not targets and min(size) >= 64:
        # 已知类别而完全没有定位线索时，沿长边分两幅重叠视图找主体，不预设它在哪里。
        windows = ([0, 0, .60, 1], [.40, 0, 1, 1]) if size[0] >= size[1] else (
            [0, 0, 1, .60], [0, .40, 1, 1])
        for box in windows:
            view = _view("分区查找", box, size, 0)
            if view and not _duplicate(view["window"], shown):
                views.append(view)
    return views


def _fits(views, additions):
    # 与实际组批用同一去重口径，避免数个微移窗口把同组问题拆成两次调用。
    windows = [v["window"] for v in views]
    for view in additions:
        if not _duplicate(view["window"], windows):
            windows.append(view["window"])
    return len(windows) <= 6


def plan_rechecks(image, items, review, detections, trace, *, fixture_context=False):
    """按主体和取证方式分组。每组至多六张局部图，不能静默丢掉排在末尾的部位。"""
    source = _open_image(image)
    candidates = [(r["name"], r["bbox"]) for r in candidate_regions(detections, include_review=True)]
    candidates.extend((r["part"], r["bbox"]) for r in detections.get("supplyRegions", []))
    batches = []
    for item in items:
        label = item["label"]
        branch = review["checkPlan"]["branch"]
        scope = review["checkPlan"]["scope"]
        if "subjectBox" in item:
            branch = detections["secondary"]["branch"]
            scope = EXTENDED_TYPES[branch]
        elif "secondary" in detections:
            scope = EXTENDED_TYPES.get(branch, scope)
        strategy = {WIRING: "wire_path", PIN: "pin_hole"}.get(label, "context")
        targets = list(_targets(item, review, detections, candidates))
        context = list(surroundings(label, detections)) if fixture_context and not detections.get("secondary") else []
        views = _new_views(item, context + targets, source.size, review.get("initialWindows", []),
                           grouped_signs=bool(context) and label == SITE_SIGN) if source else []
        # 通行空间和现场标志要看完整场景。没有新裁剪时只追问一次，不重做部件近检。
        scene = label in {"疏散通道被占用堵塞", SITE_SIGN}
        if source and not views and not scene:
            trace["skipped"][label] = "no_new_view"
            continue
        if label in review["conflicts"]:
            if not views:
                trace["skipped"][label] = "locked_conflict"
                continue
            # 争议项单独取证，不把另一个问题的文字或首轮判断交给裁决模型。
            strategy = "conflict"
            item = {**item, "question": item["question"] + "独立确认同一部位是否存在相反事实，不能混用相邻设备。"}
        # 非内联图片不主动下载；仅能对原图发起限定部位的结构化询问。
        if not targets and views and strategy == "context":
            strategy = "localize"
        if source and scene and not views:
            strategy = "scene"
        elif not source:
            strategy = "original_only"
        group = (branch, strategy, label if strategy == "conflict" else None)
        batch = next((b for b in batches if b["group"] == group and _fits(b["views"], views)), None)
        if batch is None:
            batch = {"group": group, "scope": scope, "items": [], "views": []}
            batches.append(batch)
        for view in views:
            previous = next((v for v in batch["views"] if _duplicate(view["window"], [v["window"]])), None)
            if previous:
                view["window"] = previous["window"]
            else:
                batch["views"].append(view)
        batch["items"].append(item)
        trace["requested"].append(label)
        trace["strategy"][label] = strategy
        trace["windows"][label] = [v["window"] for v in views]
    return batches
