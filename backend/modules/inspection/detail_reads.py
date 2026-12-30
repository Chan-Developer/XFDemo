"""未决细节的定向复核。只追加可定位的读数，不根据单个局部判定整机合格。"""
import base64
import io
import math

from PIL import Image

from backend.modules.inspection.availability import LOCAL, invoke_required
from backend.modules.inspection.compact_review import parse
from backend.modules.inspection.image_evidence import (
    _open_image, candidate_regions, contains_detail, dial_crops, image_review_content, normalized_box,
)
from backend.modules.inspection.parser import extract_json_object
from backend.modules.inspection.visual_claims import PRESSURE, matches_claim, verifies_dial

ALARM = "报警管路阀门关闭"
PIPE = "湿式自动喷水灭火系统/湿式报警阀组/报警管路"
DIAL_READ = (
    "钟点表示方向而非表盘刻度数值。找中心金属圆盘外缘伸出的细直线，沿细直线到达最外端，"
    "读该处实际覆盖的底色，不要默认读绿区。"
    "只看中心的灭火器压力表，可能旋转过，钟点按当前画面上方为12点。沿细针从轴心看到长端尖端，"
    "忽略短配重和刻度。仅在能辨认尖端、对应刻度及色带且远离边界时clear为true。"
    "先定位针尖相对于表盘中心的钟点，以本图正上为12点、正右为3点、正下为6点、正左为9点。"
    "clock选1至12之间最近的整数，看不清填0。沿该钟点方向向外找针尖对应的色带，不选相邻的色带。"
    "fact按‘指针指向某色区’描述实际落点，红色区对应red、绿色区对应green、黄色区对应yellow。"
    "只返回一个JSON对象，字段identity（extinguisher_dial或unknown）、clock（整数）、"
    "zone（red/yellow/green/unknown）、clear（布尔值）、fact（简短读数）。"
)
ALARM_READ = (
    "从湿式报警阀阀体追踪到延迟器下端的报警支管，核查局部图中心是否为这段支管上的阀。"
    "先核实连接，分清试水、排水、仪表、主阀和相邻手柄。不按附近手轮或挂牌推断。"
    "仅在能确认同一只直连四分之一转阀、清晰看到转轴和自由端时才给clear=true。"
    "isolated表示目标手柄归属唯一；connected表示追踪到报警支管两端。"
    "axis为穿过目标阀体的管轴。找到局部图中心紧固在阀体上的转轴，沿相连细长扁柄"
    "追踪到不连接任何管件的自由端。tip只填从转轴到该自由端的方向，不能把管道延伸方向当手柄。"
    "画面存在多个手柄时只看与中心转轴直接相连的那一个。自由端不完整或透视斜交给unknown。"
    '只返回JSON：{"role":"alarm|main|drain|unknown","device":"quarter_turn|wheel|unknown",'
    '"connected":false,"isolated":false,"clear":false,"axis":"horizontal|vertical|unknown",'
    '"tip":"left|right|up|down|unknown","relation":"parallel|perpendicular|unknown"}'
)

# 有连续轮廓时让模型核对归属和相对关系，手柄方向由原图独立测量。两者必须相符。
ALARM_LINK = (
    "核对目标阀体是否直接接入湿式报警阀至延迟器的报警支管，排除试水、泄水、仪表阀和主阀。"
    "只看最后一张局部图内从金属阀轴连接到自由端的完整扁柄，不读邻阀。"
    "判断其颜色、相连管道在画面中的轴向及手柄与管道的夹角。"
    "connected表示可沿管道核实归属，isolated表示能分清相邻阀柄，clear表示阀轴与末端清楚。"
    "仅直连四分之一转阀且两轴近似平行或垂直才可填写关系；斜交或透视不清填unknown。"
    '只返回JSON：{"role":"alarm|main|drain|unknown","device":"quarter_turn|wheel|unknown",'
    '"connected":false,"isolated":false,"clear":false,"handle_color":"blue|other|unknown",'
    '"axis":"horizontal|vertical|unknown","relation":"parallel|perpendicular|unknown"}'
)

ALARM_GEOMETRY = (
    "只看特写中与完整扁柄相连的金属阀体，忽略相邻管道、法兰和残缺的其他手柄。"
    "先找阀体两端的螺纹接头，axis填写两个接头中心连线方向，即流体通过的方向，不是转轴方向，也不是手柄方向。"
    "再从紧固件沿扁柄追踪到悬空自由端，tip填写从紧固件到自由端的主要方向。"
    "relation是扁柄相对两接头连线的方向关系。仅在能区分归属且看清两接头、柄根与自由端时填写clear和isolated为true。"
    '仅返回JSON：{"device":"quarter_turn|wheel|unknown","isolated":false,"clear":false,'
    '"handle_color":"blue|other|unknown","axis":"horizontal|vertical|unknown",'
    '"tip":"left|right|up|down|unknown","relation":"parallel|perpendicular|unknown"}'
)


def ask(model, content, usage, *, item_batch=False):
    response = invoke_required(model, [{"role": "user", "content": content}], LOCAL)
    for key, value in (response.usage or {}).items():
        if isinstance(value, (int, float)):
            usage[key] = usage.get(key, 0) + value
    row = parse(response.content) if item_batch else extract_json_object(response.content)
    if item_batch and isinstance(row, list):
        return {"items": row}
    return row if isinstance(row, dict) else {}


def unresolved(review, label):
    if (review.get("captureContext") == "product" or label in review.get("conflicts", [])
            or label in review.get("followUp", {}).get("conflicts", [])):
        return None
    return next((c for c in review["checks"] if c["label"] == label and c["state"] == "uncertain"), None)


def record(review, check, box, fact, state="supported"):
    ref = "detail_" + str(len(review["observations"]))
    used = {o["id"] for o in review["observations"]}
    while ref in used:
        ref += "_"
    review["observations"].append(dict(id=ref, bbox=box, text=fact, kind="reading",
                                        coverage_complete=False, readable=True))
    check.update(state=state, evidence_ids=[ref])


def alarm_pose(row, *, geometry_only=False):
    if not geometry_only and (row.get("role") != "alarm" or row.get("connected") is not True):
        return None
    if (row.get("device") != "quarter_turn" or row.get("role") not in (None, "alarm")
            or not all(row.get(k) is True for k in ("clear", "isolated"))):
        return None
    tip, axis = row.get("tip"), row.get("axis")
    if tip not in ("left", "right", "up", "down") or axis not in ("horizontal", "vertical"):
        return None
    parallel = (axis == "horizontal") == (tip in ("left", "right"))
    if row.get("relation") != ("parallel" if parallel else "perpendicular"):
        return None
    return "open" if parallel else "closed"


def alarm_target(detections):
    anchor = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    if not anchor:
        return
    regions = [r for r in candidate_regions(detections, include_review=True)
               if contains_detail(r["bbox"], anchor)]
    pipes = [r for r in regions if r["name"] == PIPE and not r.get("reviewOnly") and r["confidence"] >= .55]
    valves = [r for r in regions if r["name"] == PIPE+"控制阀"]
    if not pipes or len(valves) != 1:
        return
    x, y, r, b = box = valves[0]["bbox"]
    # 可有多段管路，但当前阀轴必须仅归属一段；未核验的其他段不能借用该读数。
    owners = [p for p in pipes if p["bbox"][0] <= (x+r)/2 <= p["bbox"][2]
              and p["bbox"][1] <= (y+b)/2 <= p["bbox"][3]]
    if len(owners) != 1:
        return
    if min((r-x)*detections.get("imageWidth", 0), (b-y)*detections.get("imageHeight", 0)) < 32:
        return
    return {**valves[0], "pipe": owners[0]["bbox"], "otherPipes": len(pipes)-1}


def lever_hint(image, box):
    """找靠近阀轴的蓝色细长轮廓，仅用于取景和否决矛盾，不独立判断开闭。"""
    source = _open_image(image)
    if source is None:
        return None
    w, h = source.size
    x, y, r, b = box
    cx, cy = (x+r)*w/2, (y+b)*h/2
    unit = max((r-x)*w, (b-y)*h)
    if unit < 32:
        return None
    crop = (round(cx-2*unit), round(cy-2*unit), round(cx+2*unit), round(cy+2*unit))
    if crop[0] < 0 or crop[1] < 0 or crop[2] > w or crop[3] > h:
        return None
    pixels = source.crop(crop).resize((160, 160)).load()
    points = {(u, v) for u in range(160) for v in range(160)
              if pixels[u, v][2] > max(pixels[u, v][:2])+12}
    candidates = []
    while points:
        group = [points.pop()]
        for u, v in group:
            for p in ((u-1,v), (u+1,v), (u,v-1), (u,v+1)):
                # 手柄可能投影到同色法兰上。只连通亮度相近的像素，避免跨越明显边界。
                if p in points and pixels[p][2] // 96 == pixels[u, v][2] // 96:
                    points.remove(p)
                    group.append(p)
        if len(group) < 50:
            continue
        xs, ys = zip(*group)
        dx, dy = max(xs)-min(xs), max(ys)-min(ys)
        if max(dx, dy) < 26 or max(dx, dy) < 1.65*min(dx, dy):
            continue
        if min(*xs, *ys) == 0 or max(*xs, *ys) == 159:
            continue
        group.sort(key=lambda p: math.dist(p, (80, 80)))
        near, far = group[0], group[-1]
        if math.dist(near, (80, 80)) > 30 or math.dist(far, (80, 80)) < 36:
            continue
        if dx > dy:
            candidates.append("right" if far[0] > near[0] else "left")
        else:
            candidates.append("down" if far[1] > near[1] else "up")
    return candidates[0] if len(candidates) == 1 else None


def branch_views(box, pipe, size, tip=None):
    """沿支管给宽图留出接点，窄图围绕阀轴保留自由端，避免把上下两支管同时放大。"""
    width, height = size
    x, y, r, b = box
    scale = max((r-x)*width, (b-y)*height)
    dx, dy = scale/width, scale/height
    wide = [max(0, min(x, pipe[0])-dx), max(0, min(y, pipe[1])-1.25*dy),
            min(1, max(r, pipe[2])+dx), min(1, max(b, pipe[3])+1.75*dy)]
    tight = [max(0, x-dx), max(0, y-dy), min(1, r+dx), min(1, b+dy)]
    if (pipe[2]-pipe[0])*width >= (pipe[3]-pipe[1])*height:
        tight[1], tight[3] = max(0, y-1.6*dy), min(1, b+1.6*dy)
    else:
        tight[0], tight[2] = max(0, x-1.6*dx), min(1, r+1.6*dx)
    if tip in ("down", "up"):
        tight[1] = y if tip == "down" else max(0, y-1.8*dy)
        tight[3] = b if tip == "up" else min(1, b+1.8*dy)
    if tip in ("left", "right"):
        tight[0] = x if tip == "right" else max(0, x-1.8*dx)
        tight[2] = r if tip == "left" else min(1, r+1.8*dx)
    return wide, tight


def probe_alarm(model, image, review, detections, usage):
    check = unresolved(review, ALARM)
    valve = alarm_target(detections)
    if not check or not valve or review.get("captureContext") != "onsite":
        return
    box = valve["bbox"]
    # 低分框只用来取景。宽图核实支路，紧图核实同一手柄，两个视角必须一致。
    readings = review["alarmReadings"] = []
    size = detections["imageWidth"], detections["imageHeight"]
    pipe = valve["pipe"]
    hint = lever_hint(image, box)
    wide, tight = branch_views(box, pipe, size, hint)
    for index, crop in enumerate((wide, tight)):
        task = ("宽图先确认管路归属和转轴位置。" if not readings else
                "近图重新从转轴追踪到手柄的悬空末端。不要沿管道或相邻的另一只手柄读数。")
        position = (f"原图目标阀轴区域{box}，待核对的支管范围{pipe}。"
                    "全图用于确认支管连接。局部图找到该轴心处连接的扁柄，忽略边缘残缺部件。"
                    "tip表示柄从轴心出发的主要方向，斜向时比较横纵位移，取位移更大的方向。"
                    "两端都接管件的弯管绝非手柄。")
        views = [{"name": "支路阀与相连管道", "bbox": crop}]
        if crop == wide and hint:
            views.append({"name": "同一阀轴及其相连扁柄", "bbox": tight})
        prompt = (f"原图目标阀轴区域{box}，支管候选范围{pipe}。" + ALARM_LINK
                  if hint else task + position + ALARM_READ)
        # 上一视角已确认支路连接；同一裁剪位置独立复核几何，不用局部反推管网用途。
        geometry_only = bool(hint and index == 1)
        if geometry_only:
            prompt = ALARM_GEOMETRY
        parts = image_review_content(image, prompt, {}, views=views, close_up=True)
        if len(parts) < 4:
            return
        if geometry_only:
            parts = [parts[-1], {"type": "text", "text": ALARM_GEOMETRY}]
        row = ask(model, parts, usage)
        if hint:
            w, h = size
            pw, ph = (pipe[2]-pipe[0])*w, (pipe[3]-pipe[1])*h
            axis = "horizontal" if pw > 2*ph else "vertical" if ph > 2*pw else None
            # 近景必须独立读出手柄方向；不能用轮廓提示填补缺失读数。
            if not geometry_only:
                row.setdefault("tip", hint)
        pose = alarm_pose(row, geometry_only=geometry_only)
        readings.append({"box": box, "axis": row.get("axis"), "tip": row.get("tip"), "pose": pose,
                         "relation": row.get("relation"), "clear": row.get("clear") is True,
                         "connected": row.get("connected"), "isolated": row.get("isolated") is True})
        if hint and (row.get("handle_color") != "blue" or row.get("tip") != hint):
            review["alarmSkipped"] = "ambiguous_handle"
            return
        if hint and (not axis or row.get("axis") != axis):
            review["alarmSkipped"] = "ambiguous_axis"
            return
        if not pose:
            review["alarmSkipped"] = ("branch_not_traced" if not geometry_only and row.get("connected") is not True else
                                      "ambiguous_handle" if row.get("isolated") is not True else "ambiguous_axis")
            return
    if any(readings[0][key] != readings[1][key] for key in ("pose", "axis", "tip")):
        review["alarmSkipped"] = "inconsistent_geometry"
        return
    opposite = "refuted" if pose == "closed" else "supported"
    if any(matches_claim(ALARM, opposite, o) for o in review["observations"]):
        review["alarmSkipped"] = "contrary_reading"
    elif pose == "closed":
        record(review, check, box, "报警管路阀门手柄与所连支管垂直，外观疑似关闭")
    elif valve.get("otherPipes"):
        review["alarmSkipped"] = "other_branch_unverified"
        review["suggestions"].append("已核对的报警支管阀柄与管道平行，另有支管阀位未看清。")
    elif not valve.get("reviewOnly") and valve["confidence"] >= .55:
        record(review, check, box, "报警管路阀门手柄与所连支管平行，外观呈开启位置", "refuted")
    else:
        review["alarmSkipped"] = "weak_location_cannot_exclude"


def band_matches(image, box, hour, zone):
    """按钟点在原始框半径的中外段抽样。仅用于否决不一致读数，绝不单凭颜色推断指针。"""
    original = _open_image(image)
    if original is None:
        return False
    x, y, r, b = box
    w, h = original.size
    hits = 0
    for degree in (-10, -5, 0, 5, 10):
        angle = math.radians(hour * 30 + degree)
        for radius in (.32, .35, .38):
            u = int(w * ((x+r)/2 + (r-x)*radius*math.sin(angle)))
            v = int(h * ((y+b)/2 - (b-y)*radius*math.cos(angle)))
            red, green, blue = original.getpixel((u, v))
            if zone == "red" and red >= max(green, blue)+40:
                hits += 1
            if zone == "yellow" and min(red, green) >= blue+50 and abs(red-green) < 65:
                hits += 1
            if zone == "green" and green > max(red, blue)+18:
                hits += 1
    if hits < 12:
        return False
    # 纯色背景可能被误框为压力表，同一圈还必须能分辨另一种连续色带。
    consecutive = 0
    for degree in range(0, 365, 5):
        angle = math.radians(degree)
        u = int(w * ((x+r)/2 + (r-x)*.35*math.sin(angle)))
        v = int(h * ((y+b)/2 - (b-y)*.35*math.cos(angle)))
        red, green, blue = original.getpixel((u, v))
        other_band = red >= max(green, blue)+40 if zone == "green" else green > max(red, blue)+18
        consecutive = consecutive + 1 if other_band else 0
        if consecutive >= 3:
            return True
    return False


def pressure_target(detections, *, require_size=False):
    anchor = normalized_box(detections.get("subjectBox"))
    if not anchor:
        return
    regions = [r for r in candidate_regions(detections) if r["name"] == "灭火器/压力指示器"
               and contains_detail(r["bbox"], anchor)]
    if len(regions) != 1 or regions[0]["confidence"] < .65:
        return
    if require_size:
        x, y, right, bottom = regions[0]["bbox"]
        w, h = (right-x)*detections.get("imageWidth", 0), (bottom-y)*detections.get("imageHeight", 0)
        if min(w, h) < 64 or not .75 <= w/h <= 1.33:
            return
    return regions[0]


def rotated_consensus(a, b):
    """不同视角归正后须指向同一钟点和同一色带，不能按多数票修补冲突。"""
    if (a.get("zone") not in ("green", "red", "yellow") or a.get("zone") != b.get("zone")
            or a.get("rotation") == b.get("rotation")):
        return None
    if any(type(r.get("clock")) is not int or not 1 <= r["clock"] <= 12
           or r.get("rotation") not in (0, 90, 180, 270) for r in (a, b)):
        return None
    clocks = [(r["clock"] - r["rotation"]//30 - 1) % 12 + 1 for r in (a, b)]
    return clocks[0] if clocks[0] == clocks[1] else None


def _tip_vector(row, turn, dx, dy):
    """把带 15% 留边的局部坐标逆旋转至原始表盘。仅限未裁边的读数。"""
    hub, tip = row.get("hub"), row.get("tip")
    for point in (hub, tip):
        if (not isinstance(point, list) or len(point) != 2
                or not all(type(n) is int and 0 <= n <= 1000 for n in point)):
            return None
    if math.hypot(hub[0]-500, hub[1]-500) > 40:
        return None
    x, y = tip[0]-500, tip[1]-500
    if turn == 3:
        x, y = y, -x
    padding = .3 * max(dx, dy)
    u, v = x*(1 + padding/dx)/1000, y*(1 + padding/dy)/1000
    if not .27 <= math.hypot(u, v) <= .45:
        return None
    hour = (math.degrees(math.atan2(u, -v))/30) % 12
    if abs((hour+turn-row["clock"]+6) % 12-6) > .5:
        return None
    return hour, u, v


def probe_pressure(model, image, review, detections, usage):
    check = unresolved(review, PRESSURE)
    region = pressure_target(detections)
    if not check or not region:
        return
    # 通用外观检查可能在瓶体、压把的描述中顺带猜测表针。只有归属本表的读数能参与冲突判断。
    readings_for_dial = [o for o in review["observations"] if o.get("claim", PRESSURE) == PRESSURE
                         and o.get("kind") == "reading" and o.get("readable") is True]
    if any(matches_claim(PRESSURE, "refuted", o) for o in readings_for_dial):
        review["dialSkipped"] = "contrary_reading"
        return
    box = region["bbox"]
    # 不能以放大或旋转替代原始细节。只在单表、近正面、可辨的情况下尝试。
    original = _open_image(image)
    if original is None:
        return
    w, h = original.size
    dx, dy = (box[2]-box[0])*w, (box[3]-box[1])*h
    # 小表仅用于提示异常，保留原 64 像素明确判定门槛，不用放大图确认正常。
    small = min(dx, dy) < 64
    if (not .75 <= dx/dy <= 1.33 or small and (
            min(dx, dy) < 48 or not review.get("instanceReview") or review.get("multipleExtinguishers")
            or review.get("error") or review.get("followUp", {}).get("error")
            or detections.get("secondary") or region.get("reviewOnly"))):
        review["dialSkipped"] = "insufficient_dial_detail"
        return
    del original
    readings = review["dialReadings"] = []
    retry_angle = False
    prompt = DIAL_READ
    first_tip = None
    margin = .15 * max(dx,dy)
    fine = (review.get("instanceReview") and review.get("captureContext") == "onsite"
            and min(dx,dy) >= 128 and min(box[0]*w,box[1]*h,(1-box[2])*w,(1-box[3])*h) >= margin)
    if fine:
        prompt += ("另给hub轴心和tip长指针尖端，均为当前裁图千分制整数[x,y]，左上角为原点。"
                   "辨不出时两个点均填null，不能按钟点猜坐标。")
    for _, url in dial_crops(image, [region]):
        for turn in (0, 3, 6):
            if turn == 6 and not retry_angle:
                # 整数钟点在半点附近可能取整到相邻刻度。仅同一异常色带、两处均经
                # 原图像素确认时追加第三视角；正常/异常冲突不能靠多数票消解。
                a, b = readings
                if (a["zone"] != b["zone"] or a["zone"] == "green"
                        or (b["clock"] - a["clock"]) % 12 not in (2, 4)
                        or not band_matches(image, box, (b["clock"] - 3) % 12, a["zone"])):
                    break
            if turn:
                with Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2]))) as im:
                    buffer = io.BytesIO()
                    im.transpose(Image.Transpose.ROTATE_270).save(buffer,"PNG")
                    url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
            row = ask(model, [{"type":"image_url","image_url":{"url":url}},
                              {"type":"text","text":prompt}], usage)
            zone, hour = row.get("zone"), row.get("clock")
            readings.append(dict(clock=hour, zone=zone, rotation=turn*30, bbox=box,
                                 clear=row.get("clear") is True, identity=row.get("identity")))
            color = {"red": "红", "yellow": "黄", "green": "绿"}.get(zone) if isinstance(zone, str) else None
            state = "refuted" if zone == "green" else "supported"
            if type(hour) is not int or not 1 <= hour <= 12:
                review["dialSkipped"] = "unclear_pointer"
                return
            if row.get("identity") != "extinguisher_dial" or row.get("clear") is not True or not color:
                review["dialSkipped"] = "unreadable_dial"
                return
            if small and (zone == "green" or not band_matches(image, box, (hour-turn) % 12, zone)):
                review["dialSkipped"] = "insufficient_dial_detail"
                return
            # 整点落在边缘时，用两次独立读出的实际尖端复核，不在邻近色带里搜索想要的颜色。
            if first_tip is not None and turn == 3:
                tip = _tip_vector(row, turn, dx, dy)
                readings[-1]["tipVector"] = tip
                if (not tip or zone != readings[0]["zone"] or not rotated_consensus(*readings)
                        or math.hypot(tip[1]-first_tip[1], tip[2]-first_tip[2]) > .04
                        or not band_matches(image, box, tip[0], zone)):
                    review["dialSkipped"] = "inconsistent_rotation"
                    return
                if not verifies_dial(row, color+"色区") or not matches_claim(PRESSURE, state, {"text": row.get("fact","")}):
                    review["dialSkipped"] = "inconsistent_dial_fact"
                    return
                review.pop("dialSkipped", None)
                review["dialCalibration"] = "tip_pair"
                break
            if turn == 0 and not band_matches(image, box, hour, zone):
                review["dialSkipped"] = "color_band_mismatch"
                if (review.get("captureContext") != "onsite" or not verifies_dial(row, color+"色区")
                        or not matches_claim(PRESSURE, state, {"text": row.get("fact", "")})):
                    return
                if fine:
                    tip = _tip_vector(row, turn, dx, dy)
                    readings[-1]["tipVector"] = tip
                    if tip and band_matches(image, box, tip[0], zone):
                        first_tip = tip
                        continue
                retry_angle = True
                continue
            if retry_angle and (zone != readings[0]["zone"]
                                or not band_matches(image, box, (hour-turn) % 12, zone)):
                return
            if not verifies_dial(row, color+"色区") or not matches_claim(PRESSURE, state, {"text": row.get("fact", "")}):
                review["dialSkipped"] = "inconsistent_dial_fact"
                return
    if len(readings) < 2:
        return
    if retry_angle:
        if len(readings) != 3 or not rotated_consensus(*readings[1:]):
            return
        review.pop("dialSkipped", None)
        review["dialCalibration"] = "first_angle_rejected"
        readings = readings[1:]
    clocks = [(r["clock"] - r["rotation"] // 30 - 1) % 12 + 1 for r in readings]
    if len({r["zone"] for r in readings}) != 1 or clocks[-1] not in clocks[:-1]:
        review["dialSkipped"] = "inconsistent_rotation"
        return
    profile = review.get("instrumentReview", {}).get(PRESSURE, {})
    # 前置寻针没有形成双视角共识时，后续旋转读数不能覆盖清晰但相反的针尖观察。
    conflicts = profile.get("first") and any(
        v.get("object") == "needle" and v.get("boundary") == "clear"
        and v.get("band") in ("red", "green", "yellow") and v["band"] != readings[0]["zone"]
        for v in (profile.get("detail") or {}).get("views", []))
    if conflicts or (state == "refuted" and any(matches_claim(PRESSURE, "supported", o) for o in readings_for_dial)):
        review["dialSkipped"] = "contrary_reading"
    elif small:
        review["dialCalibration"] = "small_dial_clue"
        review.setdefault("weakObservations", []).append(dict(
            id="dial_clue", claim=PRESSURE, bbox=box, reason="small_dial_clue",
            text=f"压力表指针疑似指向{color}色区，约{clocks[-1]}点钟方向。"))
    else:
        record(review, check, box, f"压力表指针指向{color}色区，约{clocks[-1]}点钟方向", state)
