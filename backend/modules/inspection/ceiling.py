"""同场景顶棚器件交叉验证。物体框、裁剪窗口和证据归属分别保存。"""
from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.image_evidence import (
    _open_image, candidate_regions, detail_content, normalized_box, same_subject,
)
from backend.modules.inspection.visual_claims import COVER, SPRINKLER


SURFACE = """只识别图中心的器件。先区分喷头（独立金属支架、溅水盘、感温元件）和探测器（圆形外壳、进烟口）。
喷头逐项确认支架、溅水盘、感温元件是否裸露，区分漆层、金属本色与暗影。探测器需分清额外罩沿和本体的进烟孔。
不能根据红色或看不清孔槽判断罩子。只返回JSON，没看清的项填unknown。clear是布尔值：
喷头的支架、溅水盘、感温元件和表面状态都能分辨，或者探测器罩沿与孔槽的内外关系能分辨时才为true，否则false。
只判断本器件的特征，探测器无需支架，喷头无需罩沿。detail只写本器件的直接证据，不超过50字。
{"device":"sprinkler|detector|other|unknown","clear":true或false,
"frame":"bare|covered|unknown","disc":"bare|covered|unknown","bulb":"bare|covered|unknown",
"coating":"paint|wrap|none|unknown","rim":"separate|housing|unknown","vents":"blocked|exposed|unknown",
"detail":"描述实物和表面可见关系"}"""


def surface(row):
    if row.get("clear") is not True or not isinstance(row.get("detail"), str) or not row["detail"].strip():
        return None
    if any(word in str(row["detail"]) for word in ("不清", "模糊", "疑似", "无法", "可能", "看不到")):
        return None
    if row.get("device") == "sprinkler":
        parts = [row.get(p) for p in ("frame", "disc", "bulb")]
        if parts == ["bare"]*3 and row.get("coating") == "none" and not any(
                term in row["detail"] for term in ("被包裹", "被涂覆", "附着有", "有涂层", "有漆层", "覆盖着")):
            return SPRINKLER, "refuted", "该喷头支架、溅水盘和感温元件裸露，未见涂覆或包裹。"
        if "covered" in parts and row.get("coating") in ("paint", "wrap"):
            part = ("支架", "溅水盘", "感温元件")[parts.index("covered")]
            return SPRINKLER, "supported", f"喷头{part}可见涂层或包覆物。"
    if row.get("device") == "detector":
        if (row.get("rim") == "separate" and row.get("vents") == "blocked"
                and any(t in row["detail"] for t in ("额外", "外加", "罩沿", "独立外罩"))
                and not any(t in row["detail"] for t in ("外露", "未覆盖", "未遮挡", "未见罩", "无遮挡"))):
            return COVER, "supported", "探测器有独立罩沿，外罩遮盖进烟孔。"
        # 仰视的孔槽也可能是透过半透明罩看见的，排除仍需独立侧面依据。
    return None


def read_surface(model, image, box, usage):
    w, h = image.size
    x, y, r, b = [v*s for v, s in zip(box, (w,h,w,h))]
    audit = {"bbox": box, "views": []}
    if min(r-x,b-y) < 32:
        audit["reason"] = "insufficient_original_pixels"
        return audit, None
    # 两个取景都保留安装环境。放大不会增加源像素，限制插值以免制造大片模糊。
    for margin in (1.6, .8):
        edge = max(r-x, b-y)*margin
        win = [max(0, round(x-edge)), max(0, round(y-edge)), min(w, round(r+edge)), min(h, round(b+edge))]
        tile = image.crop(win)
        scale = min(3., 500/max(tile.size))
        if scale > 1:
            tile = tile.resize(tuple(round(s*scale) for s in tile.size), 3)
        row = ask(model, detail_content(tile, SURFACE), usage)
        audit["views"].append({"window": win, "size": list(tile.size), "raw": row})
    a, b = [surface(v["raw"]) for v in audit["views"]]
    if not a or a != b:
        audit["reason"] = "conflict_or_unreadable"
        return audit, None
    return audit, a


def targets(branch, detections):
    boxes = [r["bbox"] for r in candidate_regions(detections)
             if "/洒水喷头/" in r["name"] and r["confidence"] >= .65]
    w, h = detections.get("imageWidth") or 0, detections.get("imageHeight") or 0
    usable = [b for b in boxes if min((b[2]-b[0])*w, (b[3]-b[1])*h) >= 32]
    if len(usable) != 1:
        return None
    if branch == "evacuation_passage":
        return usable[0], None
    primary = normalized_box(detections.get("subjectBox"))
    if (branch == "sprinkler" and primary and max(primary[2]-primary[0], primary[3]-primary[1]) < .45
            and not same_subject(usable[0], primary) and not same_subject(primary, usable[0])):
        return usable[0], primary
    return None


def ceiling_probe(model, image, branch, detections, usage):
    pair = targets(branch, detections)
    if not pair:
        return None
    im = _open_image(image)
    if im is None:
        return None
    box, alternate = pair
    audit, reading = read_surface(model, im, box, usage)
    if reading and reading[0] != SPRINKLER:
        reading = None
    other = None
    if alternate:
        audit["alternate"], other = read_surface(model, im, alternate, usage)
        if other and other[0] != COVER:
            other = None
    return audit, reading, other
