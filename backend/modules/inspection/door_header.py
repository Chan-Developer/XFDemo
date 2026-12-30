"""防火门补核：门扇打开后，门框和顺序器可能都在最强门扇框外。"""
import re

from backend.modules.inspection.availability import invoke_required
from backend.modules.inspection.check_plan import _paired_door_parts
from backend.modules.inspection.facility_checks import SEQUENCER
from backend.modules.inspection.image_evidence import (
    candidate_regions, image_review_content, normalized_box, owns_region, review_box, same_subject,
)
from backend.modules.inspection.parser import extract_json_object
from backend.modules.inspection.review_tasks import _view

PROMPT = (
    "第一张确认门扇数量与搭接位置，第二张看上框全段，第三张是待查局部。"
    "先检查最后一张实物：横梁平整空白，还是有单独伸出的金属短臂和固定座？"
    "两侧通向门扇的长折杆属于闭门器，不是顺序器。若有独立短臂和安装固定端才填present。"
    "仅在双扇门、搭接处和整个上框清晰且顺序器安装位确实为空时填empty。"
    "看不清、内置、安装位不明均为unknown。text简述双扇或单扇、上框和搭接处是否完整可见、"
    "顺序器安装位是否为空或顺序器摆臂及固定端是否在位，不能以局部代替全段。"
    "bbox圈第一张图中实际安装位，不要照抄候选范围。返回0至1000整数坐标。"
    '只输出JSON：{"bbox_format":"norm1000","leaves":"double|single|unknown","header_complete":true,"joint_visible":true,'
    '"mount":"empty|present|hidden|unknown","arm":"seen|absent|unknown","fixed_end":"seen|absent|unknown",'
    '"text":"实际观察事实","bbox":[x1,y1,x2,y2]}'
)


def header_target(detections):
    """唯一门框与原主体相连，且上部有五金线索或成对门扇。"""
    candidates = candidate_regions(detections)
    regions = [r for r in candidates if r["confidence"] >= .65]
    # 门框只决定取景，仍须有独立的成对门扇或五金线索，不能用框分数确定状态。
    frames = [r["bbox"] for r in candidates if r["name"] == "防火门/门框" and r["confidence"] >= .60]
    anchor = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    if len(frames) != 1 or not anchor:
        return None
    frame = frames[0]
    x, y, right, bottom = frame
    a, b, c, d = anchor
    w, h = right - x, bottom - y
    size = (detections.get("imageWidth"), detections.get("imageHeight"))
    if not all(size) or size[0]*w < 160:
        return None
    # 窄横梁的高度不代表整扇门高；按物理像素比例补足上下文。
    crossbar = h*size[1] < .45*w*size[0]
    span = w*size[0]/size[1] if crossbar else h
    if not same_subject(anchor, frame) and not same_subject(frame, anchor):
        hinged = min(abs(x-c), abs(right-a)) <= .12*w and min(bottom, d)-max(y, b) >= .6*h
        below = crossbar and abs(b-bottom) <= .15*span and min(right,c)-max(x,a) >= .65*(c-a)
        leaf = any(r["name"] == "防火门/门扇" and same_subject(r["bbox"], anchor)
                   and same_subject(anchor, r["bbox"]) for r in regions)
        if not leaf or not (hinged or below):
            return None
    sides = set()
    center = None
    for r in regions:
        left, top, end, base = r["bbox"]
        cx, cy = ((left+end)/2-x)/w, ((top+base)/2-y)/max(w, h)
        if not (-.18 <= cy <= .30 and end-left < .5*w):
            continue
        if r["name"] == "防火门/顺序器" and .20 <= cx <= .80:
            center = r["bbox"]
        if r["name"] in {"防火门/常闭式防火门闭门器", "防火门/常开式防火门闭门器"}:
            if -.12 <= cx <= .35:
                sides.add("left")
            if .65 <= cx <= 1.12:
                sides.add("right")
    if not center and len(sides) != 2 and not _paired_door_parts(regions, frame):
        return None
    upper = [x, max(0., y-.12*h), right, min(bottom, y+.34*h)]
    if crossbar:
        upper = [x, max(0., y-.12*span), right, min(1., bottom+.12*span)]
    view = _view("门框上沿", upper, size, .055)
    if center and not owns_region(center, upper):
        center = None
    focus = center or [x+.24*w, upper[1], right-.24*w, upper[3]]
    detail = _view("待辨连接位置", focus, size, .32 if center else .02)
    if view and detail:
        return [view, detail], upper


def disputed_presence(observations, presence, detections):
    """同一上框出现相反线索，且没有顺序器实物定位时，交给门框和镜像复核。"""
    target = header_target(detections)
    if not target:
        return False
    upper = target[1]
    if not owns_region(presence["bbox"], upper):
        return False
    if any(r["name"] == "防火门/顺序器" and r["confidence"] >= .65 and owns_region(r["bbox"], upper)
           and same_subject(r["bbox"], presence["bbox"]) for r in candidate_regions(detections, limit=None)):
        return False
    # 同一模糊区域在补查中只换成“在位”不能替代辨认独立五金；更小的细节框或新结构证据另计。
    detail = ("搭接" in presence["text"] and re.search(r"独立(?:伸出的)?(?:黑色|银色)?(?:金属)?(?:短臂|摆臂)",
                                                      presence["text"]))
    for obs in observations:
        if (obs.get("claim") != SEQUENCER or not owns_region(obs["bbox"], upper)
                or not same_subject(presence["bbox"], obs["bbox"])):
            continue
        text = obs["text"]
        if (obs.get("kind") == "absence" and obs.get("coverage_complete") is True
                and re.search(r"未见(?:独立)?顺序器(?:摆臂|短臂)|顺序器安装位(?:置)?为空", text)):
            return True
        if (not detail and obs.get("kind") == "visual" and same_subject(obs["bbox"], presence["bbox"])
                and re.search(r"顺序器|上框|门楣|搭接处", text)
                and re.search(r"模糊|不清|无法(?:辨认|确认|分辨)|不能确定|被遮挡", text)):
            return True
    return False


def header_fact(row, upper):
    """结构化读数与原始文字均须成立。保留原话再交由通用证据门检查。"""
    if not isinstance(row, dict) or row.get("leaves") != "double" or row.get("joint_visible") is not True:
        return None
    text = row.get("text")
    if not isinstance(text, str) or not re.search("双扇|两扇|双开", text):
        return None
    units = row.get("bbox_format", "norm1000")
    box = review_box(row.get("bbox"), units)
    if not box or not owns_region(box, upper):
        return None
    u = ((box[0]+box[2])/2-upper[0])/(upper[2]-upper[0])
    if not .2 <= u <= .8 or box[3]-box[1] > .85*(upper[3]-upper[1]):
        return None
    # 在位必须定位到五金，缺失允许框出整段上沿，但不能用整幅裁剪图替代安装区域。
    width_ratio = (box[2]-box[0])/(upper[2]-upper[0])
    parts = (row.get("arm"), row.get("fixed_end"))
    if row.get("mount") == "empty" and parts == ("absent", "absent") and row.get("header_complete") is True:
        # “安装有两台闭门器”并非顺序器在位。只消去紧跟闭门器的安装词，原始观察不变。
        detail = re.sub(r"(?:安装有|装有)(?:[一二两12][台套个只])?(?:液压式?)?闭门器(?=[，,。；;]|$)", "闭门器", text)
        if width_ratio > 1.1 or re.search(r"可见(?:独立|中央)?(?:顺序器|摆臂)|在位|装有|安装有|另有|另设", detail):
            return None
        state, kind = "supported", "absence"
    elif row.get("mount") == "present" and parts == ("seen", "seen"):
        if width_ratio > .55 or re.search(r"未见|空置|为空|缺失|无(?:独立|中央)?(?:顺序器|摆臂|固定端)|未安装", text):
            return None
        state, kind = "refuted", "visual"
    else:
        return None
    return {"bbox_format": units,
            "observations": [{"id": "header", "claim": "C1", "text": text, "bbox": row["bbox"],
                              "kind": kind, "coverage_complete": row.get("header_complete") is True}],
            "checks": [{"label": SEQUENCER, "state": state, "evidence_ids": ["header"],
                        "coverage_complete": row.get("header_complete") is True}]}


def corroborate(data, detections, upper):
    """补查不能单凭同一模型的重复回答排除缺件，亦不能以检测器漏框推导缺件。"""
    if not data:
        return "incomplete_structure"
    parts = [r["bbox"] for r in candidate_regions(detections)
             if r["name"] == "防火门/顺序器" and r["confidence"] >= .65 and owns_region(r["bbox"], upper)]
    if data["checks"][0]["state"] == "supported":
        return "hardware_conflict" if parts else None
    box = review_box(data["observations"][0]["bbox"], data["bbox_format"])
    if len(parts) != 1 or not same_subject(parts[0], box):
        return "hardware_not_confirmed"
    return None


def probe_header(model, image, detections, views, upper, usage):
    content = image_review_content(image, PROMPT, detections, close_up=True, views=views)
    result = invoke_required(model, [{"role": "user", "content": content}])
    for key, value in (result.usage or {}).items():
        if isinstance(value, (int, float)):
            usage[key] = usage.get(key, 0) + value
    row = extract_json_object(result.content)
    return header_fact(row, upper), row
