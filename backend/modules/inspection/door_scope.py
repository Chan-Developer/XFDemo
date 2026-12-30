"""门型未确认时，补看同一入口的上框或门边，不能据此认定防火属性。"""
import re

from backend.modules.inspection.check_plan import _paired_door_parts
from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.edge_review import EDGE_PROMPT, crops, door_gap
from backend.modules.inspection.hardware_review import PART, agreement, door_tiles, header_state, mirror_objects, read_mount
from backend.modules.inspection.image_evidence import _open_image, candidate_regions, detail_content, normalized_box, owns_region


def _one_pair(rows, owner):
    strong = [r for r in rows if r["confidence"] >= .65 and not r.get("reviewOnly")]
    if any(not r["name"].startswith("防火门/") for r in strong) or any(r["name"] == PART for r in rows):
        return
    frames = [r["bbox"] for r in strong if r["name"] == "防火门/门框" and r["confidence"] >= .75]
    leaves = sorted(r["bbox"] for r in strong if r["name"] == "防火门/门扇" and r["confidence"] >= .75)
    if len(frames) != 1 or len(leaves) != 2 or not all(owns_region(b, owner) for b in frames + leaves):
        return
    left, right = leaves
    overlap = min(left[3], right[3]) - max(left[1], right[1])
    if left[2] > right[0] + .04 or overlap < .6 * max(b[3] - b[1] for b in leaves):
        return
    frame = frames[0]
    if _paired_door_parts(strong, frame):
        return frame
    # 框只标了一部分时，两只闭门器必须各自跨在一扇门的上沿，不能共用同一只。
    closers = [r["bbox"] for r in strong if r["name"].endswith("闭门器")]
    def at_top(b, leaf):
        x, y, end, base = leaf
        return (x <= (b[0]+b[2])/2 <= end and b[1] <= y + .12 * (base-y)
                and b[3] >= y and b[3] <= y + .25 * (base-y))
    if (left[0] <= frame[0] <= left[2] and right[0] <= frame[2] <= right[2] + .12
            and frame[1] <= min(b[1] for b in leaves)
            and len(closers) == 2 and all(at_top(b, leaf) for b, leaf in zip(sorted(closers), leaves))):
        return frame


def _clear_detail(reading):
    text = reading.get("detail")
    if not isinstance(text, str) or re.search("看不|不清|不明|遮挡|未知|内置|疑|可能|反光|无法|模糊|但|另有", text):
        return False
    # 结构化枚举和说明必须一致；“表面平整，可见短臂”不是空安装位。
    detail = re.sub(r"(?:未见|没有|无|未发现)(?:任何|明显)?(?:独立|伸出|凸出|的|金属|突出)*"
                    r"(?:短臂|摆臂|突出物|凸起|支座|固定座|支架)", "", text)
    return (not re.search("杆|臂|支架|固定|支座|安装有|凸出|凸起|突出|顺序器", detail)
            and bool(re.search("平整|平坦|光滑|连续|空白|未见独立|无独立", text)))


def _exposed_edges(rows, owner, size):
    """横框连接两扇门，位置核对落在横框和待查侧边，不借相邻入口的门。"""
    width, height = size
    strong = [r for r in rows if r["confidence"] >= .65 and not r.get("reviewOnly")]
    if any(not r["name"].startswith("防火门/") for r in strong):
        return []
    leaves = sorted(r["bbox"] for r in strong if r["name"] == "防火门/门扇")
    if len(leaves) != 2:
        return []
    left, right = leaves
    start, end = max(left[1], right[1]), min(left[3], right[3])
    if (right[0] - left[2] < .12 or end - start < .65 * max(b[3] - b[1] for b in leaves)
            or (end - start) * height < 128):
        return []
    frames = (r["bbox"] for r in strong if r["name"] == "防火门/门框" and r["confidence"] >= .75)
    headers = [
        b for b in frames
        if (b[2] - b[0]) * width >= 3 * (b[3] - b[1]) * height
        and abs(b[0] - left[2]) <= .05 and abs(b[2] - right[0]) <= .05
        and start <= (b[1] + b[3]) / 2 <= start + .4 * (end - start) and owns_region(b, owner)
    ]
    if len(headers) != 1:
        return []
    targets = []
    for side, box in zip(("左", "右"), leaves):
        w, h = (box[2] - box[0]) * width, (box[3] - box[1]) * height
        if 48 <= w <= .42 * h and owns_region(box, owner):
            targets.append((side, box))
    return targets


def _split_panel(row):
    detail = row.get("detail")
    return (isinstance(detail, str)
            and not re.search("未|无|不|没有|并非|疑|可能|看似|遮挡|模糊|墙|抹灰|门缝|胶带|划痕|[?？]", detail)
            and re.search("起翘|分离|开裂|裂开|翘起|剥离|破开", detail)
            and re.search("(门芯|填充|填料|芯材).{0,6}(外露|露出|裸露|暴露)|露出.{0,5}(门芯|填充|填料|芯材)", detail))


def probe_entrance(model, source, detections, candidate, usage, detect):
    owner = normalized_box(candidate.get("bbox"))
    text = candidate.get("evidence") or ""
    if (not owner or not source or not detect or re.search(
            "单扇|单开|普通门|防盗门|柜|箱门|卷帘|示意|商品|图纸|"
            "(未见|没有|不是|并非|无|看不清|未发现)[^，。；]{0,8}(入口|门口|门洞|门扇)", text)):
        return
    size = detections.get("imageWidth"), detections.get("imageHeight")
    if not all(isinstance(n, int) and n > 0 for n in size):
        return
    targets = _exposed_edges(candidate_regions(detections, limit=None), owner, size)
    if not targets:
        return
    image = _open_image(source)
    if image is None or image.size != size:
        return
    mirrors = mirror_objects(image, detect, "防火门/门扇")
    audit = dict(kind="edge", mirror=mirrors, windows=[], reason="unpaired_edge")
    for side, box in targets:
        if sum(agreement(box, b) for b in mirrors) != 1:
            continue
        reads = [ask(model, detail_content(tile, EDGE_PROMPT), usage) for tile in crops(image, box)]
        confirmed = door_gap(reads) and all(_split_panel(r) for r in reads)
        audit["windows"].append(dict(side=side, box=box, reads=reads, split=confirmed))
    if audit["windows"]:
        audit["reason"] = None if any(r["split"] for r in audit["windows"]) else "unverified_edge"
    return audit


def probe_mount(model, source, detections, candidate, usage, detect):
    owner = normalized_box(candidate.get("bbox"))
    text = candidate.get("evidence") or ""
    if (not owner or not detect or re.search(
            "普通门|普通.{0,6}门|单扇|单开|防盗|柜|箱门|卷帘|示意|商品|图纸|"
            "(?:未见|没有|不是|无法|不确定|可能|疑似|并非|未发现|看不清)[^，。；]{0,10}(?:双|两)", text)):
        return
    rows = candidate_regions(detections, include_review=True, limit=None)
    frame = _one_pair(rows, owner)
    if not frame or not source:
        return
    image = _open_image(source)
    if (image is None or image.size != (detections.get("imageWidth"), detections.get("imageHeight"))
            or (frame[2]-frame[0]) * image.width < 160):
        return
    target = door_tiles(image, rows)
    if not target or target[0] != "header":
        return
    kind, box, wide, tight = target
    if not owns_region(box, owner):
        return
    mirrors = mirror_objects(image, detect, PART)
    audit = dict(kind=kind, box=box, frame=frame, mirror=mirrors, reason="mirror_conflict")
    if mirrors:
        return audit
    reads = read_mount(model, kind, wide, tight, usage)
    audit.update(reads=reads, reason="ambiguous_header")
    if header_state(kind, reads, mirrors) == "supported" and all(_clear_detail(r) for r in reads):
        audit["reason"] = None
    return audit
