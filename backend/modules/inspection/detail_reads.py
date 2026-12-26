"""未决细节的定向复核。只追加可定位的异常证据，不根据单个局部判定整机合格。"""
import base64
import io
import math

from PIL import Image

from backend.modules.inspection.availability import LOCAL, invoke_required
from backend.modules.inspection.image_evidence import (
    _open_image, candidate_regions, contains_detail, dial_crops, image_review_content, normalized_box,
)
from backend.modules.inspection.parser import extract_json_object
from backend.modules.inspection.visual_claims import PRESSURE, matches_claim, verifies_dial

ALARM = "报警管路阀门关闭"
PIPE = "湿式自动喷水灭火系统/湿式报警阀组/报警管路"
DIAL_READ = (
    "只看中心的灭火器压力表，可能旋转过，钟点按当前画面上方为12点。沿细针从轴心看到长端尖端，"
    "忽略短配重和刻度。仅在能辨认尖端、对应刻度及色带且远离边界时clear为true。"
    "clock为尖端所指最接近的整数钟点1至12，不清填0。fact只写指针所指色区。"
    '严格输出JSON：{"identity":"extinguisher_dial|unknown","clock":0,"zone":"red|yellow|green|unknown",'
    '"clear":false,"fact":"可见读数"}'
)
ALARM_READ = (
    "从湿式报警阀阀体追踪到延迟器下端的报警支管，核查局部图中心是否为这段支管上的阀。"
    "先核实连接，分清试水、排水、仪表、主阀和相邻手柄。不按附近手轮或挂牌推断。"
    "仅在能确认同一只直连四分之一转阀、清晰看到转轴和自由端时才给clear=true。"
    "isolated表示目标手柄归属唯一；connected表示追踪到报警支管两端。"
    "axis为穿过目标阀体的管轴，tip为支点到悬空手柄自由端的方向。透视斜交给unknown。"
    '只返回JSON：{"role":"alarm|main|drain|unknown","device":"quarter_turn|wheel|unknown",'
    '"connected":false,"isolated":false,"clear":false,"axis":"horizontal|vertical|unknown",'
    '"tip":"left|right|up|down|unknown","relation":"parallel|perpendicular|unknown"}'
)


def ask(model, content, usage):
    response = invoke_required(model, [{"role": "user", "content": content}], LOCAL)
    for key, value in (response.usage or {}).items():
        if isinstance(value, (int, float)):
            usage[key] = usage.get(key, 0) + value
    row = extract_json_object(response.content)
    return row if isinstance(row, dict) else {}


def unresolved(review, label):
    if (review.get("captureContext") == "product" or label in review.get("conflicts", [])
            or label in review.get("followUp", {}).get("conflicts", [])):
        return None
    return next((c for c in review["checks"] if c["label"] == label and c["state"] == "uncertain"), None)


def record(review, check, box, fact):
    ref = "detail_" + str(len(review["observations"]))
    used = {o["id"] for o in review["observations"]}
    while ref in used:
        ref += "_"
    review["observations"].append(dict(id=ref, bbox=box, text=fact, kind="reading",
                                        coverage_complete=False, readable=True))
    check.update(state="supported", evidence_ids=[ref])


def alarm_pose(row):
    if (row.get("role") != "alarm" or row.get("device") != "quarter_turn"
            or not all(row.get(k) is True for k in ("clear", "connected", "isolated"))):
        return None
    tip, axis = row.get("tip"), row.get("axis")
    if tip not in ("left", "right", "up", "down") or axis not in ("horizontal", "vertical"):
        return None
    parallel = (axis == "horizontal") == (tip in ("left", "right"))
    if row.get("relation") != ("parallel" if parallel else "perpendicular"):
        return None
    return "open" if parallel else "closed"


def probe_alarm(model, image, review, detections, usage):
    check = unresolved(review, ALARM)
    anchor = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    if not check or not anchor or review.get("captureContext") != "onsite":
        return
    regions = [r for r in candidate_regions(detections, include_review=True)
               if contains_detail(r["bbox"], anchor)]
    pipes = [r for r in regions if r["name"] == PIPE and not r.get("reviewOnly") and r["confidence"] >= .55]
    valves = [r for r in regions if r["name"] == PIPE+"控制阀"]
    if len(pipes) != 1 or len(valves) != 1:
        return
    x, y, r, b = box = valves[0]["bbox"]
    left, top, right, bottom = pipes[0]["bbox"]
    if not (left <= (x+r)/2 <= right and top <= (y+b)/2 <= bottom):
        return
    if min((r-x)*detections.get("imageWidth", 0), (b-y)*detections.get("imageHeight", 0)) < 32:
        return
    # 低分框只用来取景。宽图核实支路，紧图核实同一手柄，两个视角必须一致。
    readings = review["alarmReadings"] = []
    for pad in (2.4, .85):
        margin = pad * max(r-x, b-y)
        crop = [max(0,x-margin), max(0,y-margin), min(1,r+margin), min(1,b+margin)]
        parts = image_review_content(image, ALARM_READ, {"supplyRegions":[dict(part="支路局部",bbox=crop)]},
                                     checks=[{"components":["支路局部"]}], close_up=True)
        if len(parts) < 4:
            return
        row = ask(model, parts, usage)
        pose = alarm_pose(row)
        readings.append({"box":box, "axis":row.get("axis"), "tip":row.get("tip"), "pose":pose})
        if pose != "closed":
            return
    if readings[0] == readings[1] and not any(matches_claim(ALARM, "refuted", o) for o in review["observations"]):
        record(review, check, box, "报警管路阀门手柄与所连支管垂直，外观疑似关闭")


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
    if hits < 12:
        return False
    # 纯红瓶身或红色背景可能被误框为压力表。还要能在同一圈上分辨连续绿色带。
    consecutive = 0
    for degree in range(0, 365, 5):
        angle = math.radians(degree)
        u = int(w * ((x+r)/2 + (r-x)*.35*math.sin(angle)))
        v = int(h * ((y+b)/2 - (b-y)*.35*math.cos(angle)))
        red, green, blue = original.getpixel((u, v))
        consecutive = consecutive + 1 if green > max(red, blue)+18 else 0
        if consecutive >= 3:
            return True
    return False


def probe_pressure(model, image, review, detections, usage):
    check = unresolved(review, PRESSURE)
    anchor = normalized_box(detections.get("subjectBox"))
    if not check or not anchor:
        return
    # 已有反向读数时，原规则不允许靠旋转图单独翻案。提前返回，保留冲突供人工核查。
    if any(matches_claim(PRESSURE, "refuted", o) for o in review["observations"]):
        review["dialSkipped"] = "contrary_reading"
        return
    regions = [r for r in candidate_regions(detections) if r["name"] == "灭火器/压力指示器"
               and contains_detail(r["bbox"], anchor)]
    if len(regions) != 1 or regions[0]["confidence"] < .65:
        return
    box = regions[0]["bbox"]
    # 不能以放大或旋转替代原始细节。只在单表、近正面、可辨的情况下尝试。
    original = _open_image(image)
    if original is None:
        return
    w, h = original.size
    dx, dy = (box[2]-box[0])*w, (box[3]-box[1])*h
    if min(dx, dy) < 64 or not .75 <= dx/dy <= 1.33:
        return
    del original
    readings = review["dialReadings"] = []
    for _, url in dial_crops(image, regions):
        for turn in (0, 3):
            if turn:
                with Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2]))) as im:
                    buffer = io.BytesIO()
                    im.transpose(Image.Transpose.ROTATE_270).save(buffer,"PNG")
                    url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
            row = ask(model, [{"type":"image_url","image_url":{"url":url}},
                              {"type":"text","text":DIAL_READ}], usage)
            zone, hour = row.get("zone"), row.get("clock")
            readings.append(dict(clock=hour, zone=zone, rotation=turn*30, bbox=box))
            color = "红" if zone == "red" else "黄"
            if (row.get("identity") != "extinguisher_dial" or row.get("clear") is not True
                    or type(hour) is not int or not 1 <= hour <= 12 or zone not in ("red", "yellow")
                    or not verifies_dial(row, color+"色区")
                    or not matches_claim(PRESSURE, "supported", {"text":row.get("fact", "")})):
                return
    if len(readings) != 2:
        return
    first, second = readings
    if first["zone"] != second["zone"] or (second["clock"]-first["clock"]) % 12 != 3:
        return
    if band_matches(image, box, first["clock"], first["zone"]):
        record(review, check, box, f"压力表指针指向{color}色区，约{first['clock']}点钟方向")
