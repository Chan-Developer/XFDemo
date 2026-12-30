"""只补核未解决的报警支管、门框五金；原有证据和审计轨迹不覆盖。"""

from PIL import Image, ImageOps

from backend.modules.inspection.bound_details import inspect_bound
from backend.modules.inspection.branch_cues import inspect_cues, retain_branch_clue
from backend.modules.inspection.branch_geometry import aggregate, branches, pose
from backend.modules.inspection.branch_projection import review_projection
from backend.modules.inspection.branch_witness import inspect_witness
from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.closer_conflict import review_pair
from backend.modules.inspection.detail_reads import ALARM, PIPE, ask, record, unresolved
from backend.modules.inspection.edge_review import inspect_edges
from backend.modules.inspection.facility_checks import SEQUENCER
from backend.modules.inspection.header_fixture import inspect_fixture
from backend.modules.inspection.surface_risks import inspect_surfaces
from backend.modules.inspection.image_evidence import (
    _open_image,
    candidate_regions,
    detail_content,
    normalized_box,
    owns_region,
)
from backend.modules.inspection.visual_claims import matches_claim

HANDLE = '关注图像正中央小口径金属管上那只手柄球阀，不能读大管、手轮、钢丝、标牌、墙上投影或箭头标注。\n只辨认实物长条扁柄，在连接阀杆的折弯后，直至悬空端的长直段。方向按当前图像坐标，不要判断阀门开闭。\nbar 仅填扁柄长直段是偏横向 x 或偏竖向 y。若只看见短端面、柄向镜头伸出、遮挡严重或无法定位必须填 unknown。\nattached 仅在能辨认扁柄和阀轴连接时填 true。color 只填扁柄末端颜色。只输出 JSON：\n{"bar":"x|y|unknown","attached":true,"color":"red|green|blue|yellow|black|metal|unknown","shape":"long|short|hidden"}'
HEADER = '这是门框上方的局部。看中央三分之一横梁下表面和两扇门相遇位置。只看该位置实际有无独立凸出的短臂。左右两端接门扇的折杆、墙面标志、背后窗格、碰珠小凸块、门边压条不是中央短臂。\n若中央梁面两侧连续、安装处清楚空白且没有突出物，surface填flat。若有独立伸出的杆体，填arm。视线遮挡、过暗、安装面在背面或位置不明确填unknown。\n只报JSON：{"surface":"flat|arm|unknown","center_visible":true,"mount_visible":true,"separate_arm":false,"bracket":false,"detail":"描述中央表面看到的物体，不超过24字"}'
HARDWARE = '只描述局部五金形态，不命名设备。看图中央有没有一端悬空的独立直金属杆。必须同时核对：一头用螺钉或小底座固定在框上，另一头有滚轮或圆头且不接门扇、不接另一截折杆；区分门框横边和真正的短杆。若固定端或自由端在画外填unknown。只输出 JSON：{"fixed":"plate|unknown","tip":"roller|round|connected|unknown","hinged_link":true或false,"free_bar":true或false}'
PART = "防火门/顺序器"


def mirror_objects(image, detect, name):
    # 沿用当前统一检测器，镜像不参与路由。框反投影后只作原位置复核。
    flip = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    result = detect(detail_content(flip, "")[0]["image_url"]["url"], task="unified")
    objects = candidate_regions(result, include_review=True, limit=100)
    boxes = []
    for r in objects:
        if r["name"] == name and r["confidence"] >= 0.25:
            x, y, a, b = r["bbox"]
            boxes.append([1 - a, y, 1 - x, b])
    return boxes


def agreement(a, b):
    return owns_region(a, b) and owns_region(b, a)


def branch_read(model, image, pipe, valve, mirrors, usage):
    trace = {"pipe": pipe, "valve": valve, "state": None}
    if not valve or sum(agreement(valve, b) for b in mirrors) != 1:
        trace["reason"] = "unpaired"
        return trace
    px, py, pr, pb = pipe
    w, h = (pr - px) * image.width, (pb - py) * image.height
    x, y, e, f = [n * s for n, s in zip(valve, image.size * 2)]
    if min(e - x, f - y) < 32 or max(w, h) < 1.75 * min(w, h):
        trace["reason"] = "small_valve" if min(e - x, f - y) < 32 else "unclear_axis"
        return trace
    axis = "x" if w > h else "y"
    d = max(e - x, f - y) * 0.94
    l, t = (x + e) / 2, (y + f) / 2
    window = [round(v) for v in (l - d, t - d, l + d, t + d)]
    if min(window) < 0 or window[2] > image.width or window[3] > image.height:
        trace["reason"] = "clipped"
        return trace
    tile = image.crop(window)
    # 模型只认扁柄和阀轴是否相连、颜色是否相同。倾角由像素计算。
    scaled = tile.resize((512, 512), Image.Resampling.LANCZOS)
    reads = []
    trace.update(window=window, reads=reads, axis=axis)
    for view in (scaled, scaled.transpose(Image.Transpose.ROTATE_270)):
        row = ask(model, detail_content(view, HANDLE), usage)
        reads.append(row)
        if (
            row.get("attached") is not True
            or row.get("shape") != "long"
            or row.get("color") not in ("red", "yellow", "green", "blue")
            or row.get("color") != reads[0].get("color")
        ):
            trace["reason"] = "unconfirmed_handle"
            return trace
    trace.update(pose(tile, row["color"], axis))
    if not trace["state"]:
        trace["reason"] = "ambiguous_projection"
    return trace


def read_branches(model, image, review, regions, owner, check, usage, detect):
    pairs = branches(regions, owner)
    if not 1 <= len(pairs) <= 3 or not any(v for _, v in pairs):
        return
    mirrors = mirror_objects(image, detect, PIPE + "控制阀")
    items = [branch_read(model, image, p["bbox"], v["bbox"] if v else None, mirrors, usage) for p, v in pairs]
    audit = {"mirror": mirrors, "lines": items, "reason": "unverified_branch"}
    review.setdefault("hardwareReview", {})[ALARM] = audit
    decision = aggregate([r["state"] for r in items])
    if decision == "refuted" and any(
        owns_region(b, owner) and sum(agreement(b, r["valve"]) for r in items) != 1 for b in mirrors
    ):
        audit["reason"] = "unmatched_valve"
        return
    if not decision:
        # 新增风险线索要求原框与反投影框双向一一对应，不能复用邻阀的镜像框。
        if (
            all(v and v["confidence"] >= 0.55 for _, v in pairs)
            and len(mirrors) == len(items)
            and all(sum(agreement(b, r["valve"]) for r in items) == 1 for b in mirrors)
        ):
            review_projection(image, review, check, audit)
        inspect_cues(image, review, check, audit, regions)
        inspect_witness(model, image, review, check, audit, usage)
        if is_local_q4(model):
            retain_branch_clue(image, review, check, audit, regions)
        return
    opposite = "refuted" if decision == "supported" else "supported"
    if any(matches_claim(ALARM, opposite, o) for o in review["observations"]):
        audit["reason"] = "contrary_reading"
        return
    selected = [r for r in items if r["state"] == ("closed" if decision == "supported" else "open")]
    # 关闭只需一条确证；要排除关闭则保留每一条支管的证据引用。
    refs = []
    for n, r in enumerate(selected, 1):
        relation = "垂直，外观疑似关闭" if decision == "supported" else "平行，外观呈开启位置"
        prefix = f"第{n}处" if len(selected) > 1 else ""
        record(review, check, r["valve"], prefix + "报警管路阀门手柄与所连支管" + relation, decision)
        refs.extend(check["evidence_ids"])
    check["evidence_ids"] = refs
    audit["reason"] = None


def door_tiles(image, regions):
    hardware = [r["bbox"] for r in regions if r["name"] == "防火门/顺序器" and r["confidence"] >= 0.65]
    frames = [r["bbox"] for r in regions if r["name"] == "防火门/门框" and r["confidence"] >= 0.6]
    leaves = [r["bbox"] for r in regions if r["name"] == "防火门/门扇" and r["confidence"] >= 0.65]
    if not frames or not leaves or len(hardware) > 1:
        return
    if hardware:
        x, y, e, f = box = hardware[0]
        w, h = e - x, f - y
        area = [x - 0.36 * w, y - 0.85 * h, e + 0.36 * w, f + 0.84 * h]
        kind = "part"
    else:
        if (
            len(frames) != 1
            or len(leaves) != 2
            or abs(sum(leaves[0][::2]) - sum(leaves[1][::2])) < 0.46
            or any(r["name"] == PART for r in regions)
        ):
            return
        x, y, e, f = frames[0]
        width = max(e - x, abs(min(t[0] for t in leaves) - max(t[2] for t in leaves)) * 0.8)
        scale = width * image.width / image.height
        a = max(0, min(x, min(t[2] for t in leaves)))
        d = min(1, max(e, max(t[0] for t in leaves)))
        if y < 0.05:
            a, d = min(x, min(t[0] for t in leaves)), max(e, max(t[2] for t in leaves))
        box = [a + 0.27 * (d - a), max(0, y - 0.06 * scale), a + 0.73 * (d - a), min(1, y + 0.17 * scale)]
        area = [a - 0.04 * width, y - 0.12 * scale, d + 0.04 * width, y + 0.25 * scale]
        kind = "header"

    def crop(coords):
        tile = image.crop([round(max(0, min(1, v)) * s) for v, s in zip(coords, image.size * 2)])
        if min(tile.size) < 12:
            return None
        zoom = min(4, 840 / tile.width)
        return tile.resize(tuple(round(k * zoom) for k in tile.size), Image.Resampling.LANCZOS)

    wide, tight = crop(area), crop(box)
    if not wide or not tight:
        return
    return kind, box, wide, tight


def header_state(kind, reads, mirrors):
    if len(reads) != 2:
        return None
    if (
        kind == "part"
        and len(mirrors) == 1
        and all(
            r.get("fixed") == "plate"
            and r.get("tip") in ("round", "roller")
            and r.get("free_bar") is True
            and r.get("hinged_link") is False
            for r in reads
        )
    ):
        return "refuted"
    if (
        kind == "header"
        and not mirrors
        and all(
            r.get("surface") == "flat"
            and r.get("center_visible") is True
            and r.get("mount_visible") is True
            and r.get("bracket") is False
            and r.get("separate_arm") is False
            for r in reads
        )
    ):
        return "supported"


def read_mount(model, kind, wide, tight, usage):
    prompt = HEADER if kind == "header" else HARDWARE
    return [ask(model, detail_content(view, prompt), usage)
            for view in (wide, ImageOps.autocontrast(tight, cutoff=1))]


def read_header(model, image, review, regions, owner, check, usage, detect):
    owner = review.get("sceneDoor", {}).get("bbox") or owner
    if not any(
        owns_region(r["bbox"], owner) or owns_region(owner, r["bbox"])
        for r in regions
        if r["name"] in ("防火门/门框", "防火门/门扇", PART)
    ):
        return
    target = door_tiles(image, regions)
    if not target:
        return
    kind, box, wide, tight = target
    if not check and (
        kind != "part"
        or not any(
            r["name"].endswith("闭门器") and r["confidence"] >= 0.65 and not owns_region(r["bbox"], box)
            for r in regions
        )
    ):
        return
    # 首次定位在门扇时，上沿可能超出原框，但必须与同一门框相接。
    if not any(
        r["name"] == "防火门/门框"
        and r["confidence"] >= 0.6
        and (
            owns_region(box, r["bbox"])
            or owns_region(r["bbox"], box)
            or (r["bbox"][0] <= (box[0] + box[2]) / 2 <= r["bbox"][2] and abs(r["bbox"][1] - box[1]) < 0.12)
        )
        for r in regions
    ):
        return
    header = review.get("headerReview", {})
    reconsider = kind == "header" and (header.get("reading") or {}).get("mount") == "present"
    if reconsider and (not check or header.get("reason") != "hardware_not_confirmed"):
        return
    mirrors = mirror_objects(image, detect, PART)
    audit = {"mirror": mirrors, "kind": kind, "box": box, "reason": "mirror_conflict"}
    review.setdefault("hardwareReview", {})[SEQUENCER] = audit
    if (kind == "part" and (len(mirrors) != 1 or not agreement(box, mirrors[0]))) or (
        kind == "header" and mirrors
    ):
        return
    disputed = review.get("followUp", {}).get("deferredPresence")
    probe = (kind == "header" and check and disputed and is_local_q4(model)
             and header.get("reason") == "requires_independent_detail")
    # 双矩形件需改问独立支座与悬空端。取景不匹配才走原来的两次读图，不追加第三次。
    fixture = None
    if reconsider or probe:
        fixture = inspect_fixture(model, image, regions, header, usage, disputed=disputed)
    if reconsider or fixture is not None:
        audit["reason"] = "unresolved_fixture"
        if not fixture:
            return
        decision = "supported"
    else:
        reads = read_mount(model, kind, wide, tight, usage)
        decision = header_state(kind, reads, mirrors)
        audit.update(reads=reads, reason="ambiguous_header")
    if not decision:
        return
    if not check:
        check = {"label": SEQUENCER}
        review["checks"].append(check)
        review["checkPlan"]["items"].append(
            {"label": SEQUENCER, "components": [PART], "question": "核对独立短臂与固定座"}
        )
        review["scopeComplete"] = False
    missing = decision == "supported"
    fact = (
        "双扇门上框中央安装位完整可见，搭接处顺序器安装位为空，未见独立摆臂和固定端。"
        if missing
        else "可见顺序器摆臂及固定端，独立杆端在位。"
    )
    if fixture:
        fact = "上框中央为双矩形固定件，安装面可见，未见独立摆臂或支座。"
        if probe:
            fact = "双扇门上框全段可见，搭接处为双矩形固定件，未见独立摆臂或支座，顺序器安装位为空。"
    record(review, check, box, fact, decision)
    review["observations"][-1].update(
        kind="absence" if missing else "visual", coverage_complete=missing, claim=SEQUENCER
    )
    audit["reason"] = None


def review_hardware(model, source, branch, review, detections, usage, detect):
    if review.get("captureContext") != "onsite" or review.get("error"):
        return
    if review.get("followUp", {}).get("error"):
        return
    # 绑定裁图沿用已有组件框，不要求该类别再运行一次镜像检测器。
    inspect_bound(model, source, branch, review, detections, usage)
    inspect_surfaces(model, source, branch, review, detections, usage)
    if branch == "fire_door" and is_local_q4(model):
        review_pair(model, source, review, detections, usage)
    if not detect:
        return
    inspect_edges(model, source, branch, review, detections, usage)
    if branch == "wet_alarm_valve":
        label = ALARM
    elif branch == "fire_door" or review.get("sceneDoor", {}).get("label") == SEQUENCER:
        label = SEQUENCER
    else:
        return
    check = unresolved(review, label)
    if not check and (
        label != SEQUENCER
        or branch != "fire_door"
        or any(r["label"] == label for r in review["checks"])
        or label in review.get("conflicts", [])
        or label in review.get("followUp", {}).get("conflicts", [])
    ):
        return
    owner = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    if not owner:
        return
    image = _open_image(source)
    if image is None or image.size != (detections.get("imageWidth"), detections.get("imageHeight")):
        return
    regions = candidate_regions(detections, limit=64)
    handler = read_header if label == SEQUENCER else read_branches
    handler(model, image, review, regions, owner, check, usage, detect)
