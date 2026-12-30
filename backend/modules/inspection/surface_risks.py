"""局部外观二读：只允许提出有定位依据的疑点，不给出明确状态或排除结论。"""

from PIL import Image, ImageOps

from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.detail_reads import ask, record, unresolved
from backend.modules.inspection.image_evidence import (
    _open_image,
    candidate_regions,
    detail_content,
    normalized_box,
    owns_region,
)
from backend.modules.inspection.labels import OUTDOOR_BURIED
from backend.modules.inspection.visual_claims import COVER, SPRINKLER

LABELS = {"outdoor_hydrant": OUTDOOR_BURIED, "fire_detector": COVER, "sprinkler": SPRINKLER}
PROMPTS = {
    COVER: "只看中央的圆形物体。区分整个红色底座、红色指示灯和覆盖在浅色底座上的独立罩体。不要猜设备型号。仅输出JSON：base（白、红、未知），center（红、白、其他、未知），shell 表示有无覆盖大部分正面的凸起外罩，rim 表示有无与底座分开的罩边，slots 表示有无能看见的进烟格栅或开孔。后三项填布尔值或null。note 描述能分辨的事实。",
    SPRINKLER: "只核对中央吊顶喷头实物局部。区分白色原厂表面与不规则附着层，留意感温元件、框架内孔、溅水盘齿隙能否分别辨清，不依据颜色相同直接判定喷涂。只报JSON：part（喷头、其他、不清），bulb（玻璃可辨、表面被白层遮盖、看不清），gap（通透、附着物填塞、看不清），edge（规则、不规则堆积、看不清），bridge 表示是否看见跨过构件间隙的不规则覆盖层，布尔值或null，note 给依据。",
}
FACTS = {
    COVER: "红色凸面外有一圈边沿，进烟孔未辨清",
    SPRINKLER: "喷头边缘浅色区域不均，附着层与原厂表面难区分",
}


def _pixels(image, box):
    return [round(v * n) for v, n in zip(box, image.size * 2)]


def _fraction(tile, predicate):
    return sum(predicate(*p) for p in tile.getdata()) / (tile.width * tile.height)


def _hydrant(image, regions, anchor):
    """阀杆和两只接口必须同属一个栓体，单纯草地背景不能触发。"""
    stems, ports = [], []
    for r in regions:
        if r["name"] == "室外消火栓/启闭阀杆":
            stems.append(r)
        elif r["name"] == "室外消火栓/消防接口":
            ports.append(r)
    if (
        len(stems) != 1
        or len(ports) != 2
        or any(r["confidence"] < 0.8 or not owns_region(r["bbox"], anchor) for r in stems + ports)
    ):
        return None
    top = stems[0]["bbox"]
    sides = sorted(p["bbox"] for p in ports)
    left, right = [(b[0] + b[2]) / 2 for b in sides]
    if sides[0][2] >= sides[1][0] or not left < (top[0] + top[2]) / 2 < right:
        return None
    for box in sides:
        x, y, u, v = _pixels(image, box)
        if min(u - x, v - y) < 24 or box[1] < top[1]:
            return None
        part = image.crop((x, y, u, v)).resize((40, 40))

        def green(r, g, b):
            return g > r + 6 and g > b + 10

        if (
            _fraction(part.crop((0, 24, 40, 40)), green) < 0.25
            or _fraction(part.crop((0, 0, 40, 20)), green) > 0.2
        ):
            return None
    return [sides[0][0], top[1], sides[1][2], max(b[3] for b in sides)]


def _appearance(image, box, label, *, tiny=False):
    x, y, u, v = _pixels(image, box)
    if min(u - x, v - y) < ((10 if tiny else 16) if label == COVER else 32):
        return False
    tile = image.crop((x, y, u, v)).resize((32, 32))
    if label == COVER:

        def red(r, g, b):
            return r - max(g, b) > 18

        center = _fraction(tile.crop((8, 8, 24, 24)), red)
        return center > 0.3 and center - _fraction(tile, red) > 0.15
    # 白色吊顶本身不构成喷头异常；两侧均须保留浅色区与暗轮廓。
    for left in (0, 16):
        side = tile.crop((left, 0, left + 16, 32))
        if (
            _fraction(side, lambda r, g, b: min(r, g, b) > 175) < 0.15
            or _fraction(side, lambda r, g, b: max(r, g, b) < 130) < 0.05
        ):
            return False
    return True


def _locate(image, review, detections, label):
    observations = [
        r for r in review["observations"] if r.get("claim") == label and r.get("kind") == "visual"
    ]
    if len(observations) != 1:
        return None
    obs = observations[0]
    box = normalized_box(obs.get("bbox"))
    if not box or max(box[2] - box[0], box[3] - box[1]) > 0.55:
        return None
    if label == COVER:
        text = obs["text"]
        if not (
            obs.get("readable")
            and obs.get("coverage_complete")
            and "罩沿" in text
            and any(w in text for w in ("进烟孔被覆盖", "无格栅", "格栅被遮"))
            and not any(
                w in text for w in ("无罩", "没有罩", "无独立", "未见罩", "无遮挡", "未被覆盖", "不清")
            )
        ):
            return None
    else:
        if obs.get("readable") or obs.get("coverage_complete"):
            return None
        regions = candidate_regions(detections, limit=64)
        if label == OUTDOOR_BURIED:
            return _hydrant(image, regions, box) if "草" in obs["text"] else None
        matches = [r for r in regions if r["name"].endswith("/下垂型喷头") and owns_region(r["bbox"], box)]
        if len(matches) != 1 or matches[0]["confidence"] < 0.8 or not owns_region(box, matches[0]["bbox"]):
            return None
        box = matches[0]["bbox"]
    return box if _appearance(image, box, label) else None


def _supports(label, row):
    if label == COVER:
        return (
            row.get("center") == "红"
            and row.get("shell") is True
            and row.get("rim") is True
            and "slots" in row
            and (row["slots"] is None or row["slots"] is False)
        )
    return (
        label == SPRINKLER
        and row.get("part") == "喷头"
        and row.get("bridge") is True
        and row.get("edge") == "不规则堆积"
        and row.get("gap") == "附着物填塞"
        and row.get("bulb") == "表面被白层遮盖"
    )


def _focused_box(image, review, detections, label):
    """只补看同一主体的待定项。像素不足的观察不能作确证或排除。"""
    anchor = normalized_box(detections.get("subjectBox"))
    if not anchor or max(anchor[2]-anchor[0], anchor[3]-anchor[1]) > .35:
        return None
    if label == COVER:
        if not _appearance(image, anchor, label, tiny=True):
            return None
        return anchor
    if label == SPRINKLER:
        matches = [r["bbox"] for r in candidate_regions(detections)
                   if "/洒水喷头/" in r["name"] and r["confidence"] >= .8
                   and owns_region(r["bbox"], anchor) and owns_region(anchor, r["bbox"])]
        if len(matches) == 1 and _appearance(image, matches[0], label):
            return matches[0]
    return None


def _surface_hint(label, views):
    if len(views) != 2:
        return None
    if label == COVER and all(_supports(COVER, row) for row in views):
        return "探测器中央可见红色凸面与浅色边沿，疑似防尘罩未摘除。"
    if label == SPRINKLER and all(
            row.get("part") == "喷头" and row.get("bridge") is True
            and row.get("edge") == "不规则堆积" and row.get("gap") in ("看不清", "附着物填塞")
            for row in views):
        return "喷头边缘可见不规则堆积，疑似有附着物跨过构件间隙。"
    return None


def inspect_surfaces(model, source, branch, review, detections, usage):
    label = LABELS.get(branch)
    if not label or review.get("captureContext") != "onsite" or label in review.get("hardwareReview", {}):
        return
    check = unresolved(review, label)
    if not check:
        return
    image = _open_image(source)
    if image is None or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    box = _locate(image, review, detections, label)
    if box and detections.get("secondary"):
        anchor = normalized_box(detections.get("subjectBox"))
        if not anchor or not (owns_region(box, anchor) and owns_region(anchor, box)):
            box = None
    focused = is_local_q4(model) and label in (COVER, SPRINKLER)
    if focused and label in review.get("detailLimits", {}):
        # 原始像素不足时，即使两次放大都像外罩，也只能保留为疑点。
        box = None
    extra = not box and focused
    if extra:
        box = _focused_box(image, review, detections, label)
    if not box:
        return
    if label == OUTDOOR_BURIED:
        # 俯视下草叶遮住接口并不能证明埋压。只留补拍建议，不升级隐患。
        review.setdefault("hardwareReview", {})[label] = {"box": box, "reason": "ground_obscured"}
        review.setdefault("suggestions", []).append(
            "草叶遮住栓体下部，请从侧面拍清出水口下缘、底座和地面交界。"
        )
        return
    x, y, u, v = [p * s for p, s in zip(box, image.size * 2)]
    cx, cy = (x + u) / 2, (y + v) / 2
    views = []
    for scale in (1.02, 0.76):
        d = max(u - x, v - y) * scale
        if d > min(cx, cy, image.width - cx, image.height - cy):
            return
        tile = image.crop([round(z) for z in (cx - d, cy - d, cx + d, cy + d)]).resize(
            (512, 512), Image.Resampling.LANCZOS
        )
        if scale < 1:
            tile = ImageOps.mirror(ImageOps.autocontrast(tile, cutoff=1))
        prompt = PROMPTS[label]
        if focused and label == SPRINKLER:
            prompt = ("仔细观察顶棚中央凸起物的轮廓：下端是否为带缺口的齿形圆盘、上端是否为镂空支架？"
                      "区分喷头、破损墙面与紧固件。只根据可见外形判断。" + prompt)
        views.append(ask(model, detail_content(tile, prompt), usage))
    risk = not extra and all(_supports(label, row) for row in views)
    hint = _surface_hint(label, views) if focused and not risk else None
    review.setdefault("hardwareReview", {})[label] = {
        "box": box,
        "views": views,
        "reason": "surface_risk" if risk else ("surface_hint" if hint else "insufficient"),
    }
    if hint:
        review.setdefault("weakObservations", []).append(
            dict(id="surface_" + branch, claim=label, text=hint, bbox=box, reason="paired_surface_views"))
    if risk:
        record(review, check, box, FACTS[label])
        review["observations"][-1].update(kind="visual", claim=label)
        check["evidenceBasis"] = "surface_risk"
