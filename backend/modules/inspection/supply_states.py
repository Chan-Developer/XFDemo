"""供水设备的状态读数。模型只定位和读图，按同一实例的证据决定能否提示异常。"""
import re
from collections import Counter
from typing import NamedTuple

from backend.modules.inspection.availability import invoke_required
from backend.modules.inspection.image_evidence import candidate_regions, contains_detail, image_review_content
from backend.modules.inspection.panel_lamps import lamp_strip
from backend.modules.inspection.parser import extract_json_object
from backend.modules.inspection.water_supply import MODE, VALVE

STATE_PARTS = {VALVE: "控制阀", MODE: "控制柜"}

VALVE_PROMPT = """逐个检查控制阀。只返回所给目标，不借用旁边的阀或牌。
device: 直接连接阀轴、有定位齿盘和长扁柄的手柄蝶阀为lever_butterfly；手轮wheel、蜗轮gear、其他unknown。
role: 供水干支管控制阀network；测试、泄水或仪表小阀drain；不明unknown。
长柄蝶阀沿阀轴两侧追踪同一段管道，axis是此处管道中心线方向，lever是轴心到长柄末端的方向。
两者分别选horizontal、vertical、unknown。忽略正反方向；管道不是相邻管、吊架或墙面。
relation: 长柄与该段管道平行parallel、垂直perpendicular、斜交oblique、看不清unknown。
clear仅在能同时辨认实际连接、长柄、管道和相对方向且非透视缩短时为true，或有清晰独立指示器。
plate仅逐字读同一阀标牌，常开normally_open、常闭normally_closed，未读出unknown。标牌不能用于推测实际状态。
indicator仅用于独立开度指示窗(window)、刻度指针(pointer)，否则indicator及indicator_source都填unknown。
字段：id,device,role,axis,lever,relation,clear,plate,indicator(open/closed/unknown),indicator_source。"""

MODE_PROMPT = """逐个检查水泵控制柜，不读取相邻柜。不要依据箱体颜色、泵运行灯、电源灯、按钮颜色或印字猜挡位。
device: 明确泵控制面板pump_panel，其他unknown。service: 检修/试验maintenance、明确正常值守normal、不明unknown。
先找写有手动、自动指示的相邻两个灯，抄出各自灯上方的完整文字到manual_text、auto_text。
manual_light及auto_light分别填on/off/unknown。只有灯心发光才是on，绿色塑料圈中心暗为off。
另查模式选择开关，找到指针或三角标识的尖端和对应档位文字，不能凭旋钮握柄方向判断。
pointer填manual/auto/unknown，pointer_text只抄尖端对准的一个档位，组合标题或看不清填unknown。
仅当两盏灯的标签和明暗均可辨，或能读出实际所指档位才给clear=true。
字段：id,device,service,manual_text,auto_text,manual_light,auto_light,pointer,pointer_text,clear。"""

SMALL_VALVE_PROMPT = """远景阀门以对应编号的局部特写为准。每个目标先写tip，再写其他字段。
找出同法兰相连的短阀杆及其顶端的旋转支点，短杆不是手柄。找从支点伸出去悬空的最长薄扁把手，
旁边可能有一根较细的锁紧片。tip 是长把手自由端相对于支点的方向：left/right/up/down/unknown。
自由端在左或右对应横向，向上或向下对应竖向。找不到悬空尖端、透视斜交、反光或被裁掉时填unknown。
只追踪穿过该法兰的那段管道。旁边的立管、挂牌方向和法兰螺栓排列不是手柄方向。逐只独立读图。
只记录图中特征，不判断平行、垂直或开闭，挂牌不用于推断方向。字段严格用下列英文值，不添加中文释义：
id；tip；长把手方向lever和管道方向axis各选horizontal、vertical、unknown；
device：手柄蝶阀选lever_butterfly，手轮选wheel，蜗轮选gear，其他选unknown。
role：供水干支管选network，仪表小阀或泄水阀选drain，否则unknown。
plate：只抄同一阀的常开或常闭挂牌，否则unknown。
clear：能辨清阀型、长把手与管道方向且无透视歧义才为true。"""


class Reading(NamedTuple):
    state: str
    pose: str
    plate: str = ""

    @property
    def text(self):
        return f"{self.pose}，挂牌为{self.plate}" if self.plate else self.pose


def valve_reading(row):
    if row.get("clear") is not True or row.get("role") != "network":
        return None
    device = row.get("device")
    if device not in ("lever_butterfly", "wheel", "gear"):
        return None
    indicator = row.get("indicator", "unknown")
    pose, basis = None, ""
    if indicator in ("open", "closed"):
        if row.get("indicator_source") not in ("window", "pointer"):
            return None
        pose, basis = indicator, "控制阀开度指示"
    if device == "lever_butterfly":
        axis, lever = row.get("axis"), row.get("lever")
        if all(v in ("horizontal", "vertical") for v in (axis, lever)):
            parallel = axis == lever
            if row.get("relation") != ("parallel" if parallel else "perpendicular"):
                return None
            implied = "open" if parallel else "closed"
            if pose and pose != implied:
                return None
            if not pose:
                pose = implied
                basis = "蝶阀手柄与管道" + ("平行" if parallel else "垂直") + "，外观呈"
    if not pose:
        return None
    status = "开启" if pose == "open" else "关闭"
    plate = row.get("plate")
    # 有的返回直接抄录了中文牌面。未识别的非空文本不等同于没有挂牌。
    if isinstance(plate, str):
        plate = plate.strip()
    if plate in ("常开", "常闭"):
        plate = "normally_open" if plate == "常开" else "normally_closed"
    if plate in ("normally_closed", "normally_open"):
        expected = "closed" if plate == "normally_closed" else "open"
        tag = "常闭" if expected == "closed" else "常开"
        return Reading("supported" if pose != expected else "refuted", basis + status, tag)
    if plate not in (None, "", "unknown"):
        return None
    # 无挂牌时只提示核对干管关闭风险，不能声称与设计状态不符。
    return Reading("supported" if pose == "closed" else "refuted", basis + status)


def mode_reading(row, strip=None):
    if row.get("clear") is not True or row.get("device") != "pump_panel":
        return None
    if row.get("service") not in ("normal", "unknown"):
        return None
    modes = {}
    lights = (row.get("manual_light"), row.get("auto_light"))
    if strip and row.get("pointer") in ("manual", "auto"):
        # 只有电源/运行灯的灯排不能否定另一个清晰的机械档位；仍保留亮灯冲突检查。
        labels = row.get("lamp_labels")
        if (isinstance(labels, list) and labels and all(isinstance(s, str) and s not in ("", "unknown")
                and "手动" not in s and "自动" not in s for s in labels)):
            strip = None
    if strip:
        # 文字交给视觉模型识别；亮度取原图灯芯。数量、顺序、标签有歧义则不拼接。
        labels = row.get("lamp_labels")
        manual, auto = row.get("manual_text"), row.get("auto_text")
        centers = strip["centers"]
        if (not isinstance(labels, list) or len(labels) != len(centers) or manual == auto
                or labels.count(manual) != 1 or labels.count(auto) != 1):
            return None
        lights = (centers[labels.index(manual)], centers[labels.index(auto)])
        if any(a != b and a in ("on", "off") for a, b in zip(
                (row.get("manual_light"), row.get("auto_light")), lights)):
            return None
    if lights == ("on", "on"):
        return None
    if (row.get("manual_text") in ("手动", "手动指示", "手动指示灯", "手动状态")
            and row.get("auto_text") in ("自动", "自动指示", "自动指示灯", "自动状态")
            and lights in (("on", "off"), ("off", "on"))):
        manual = lights[0] == "on"
        modes[manual] = ("手动" if manual else "自动") + "指示灯亮，" + ("自动" if manual else "手动") + "指示灯灭"
    if row.get("pointer") in ("manual", "auto"):
        manual = row["pointer"] == "manual"
        label = "手动" if manual else "自动"
        if row.get("pointer_text") not in (label, label+"档", label+"挡", label+"模式"):
            return None
        if lights[1 if manual else 0] == "on":
            return None
        modes[manual] = "选择开关指向" + label + "挡"
    if len(modes) != 1:
        return None
    manual, fact = next(iter(modes.items()))
    return Reading("supported" if manual else "refuted", f"泵柜处于{'手动' if manual else '自动'}模式，{fact}")


def reconcile(readings):
    if any(r and r.state == "supported" for r in readings):
        return "supported"
    if readings and all(r and r.state == "refuted" for r in readings):
        return "refuted"
    return "uncertain"


def _expand(box):
    x1, y1, x2, y2 = box
    dx, dy = .45 * (x2-x1), .45 * (y2-y1)
    return [max(0, x1-dx), max(0, y1-dy), min(1, x2+dx), min(1, y2+dy)]


def _small_valve(target):
    x, y, right, bottom = target["bbox"]
    return target["part"] == "控制阀" and (right-x)*(bottom-y) < .025


def _distant_reading(row):
    # 放大图只采集方向，比较交给代码。自由端与长柄方向必须互相印证。
    if row.get("clear") is not True or row.get("device") != "lever_butterfly":
        return None
    if row.get("indicator") not in (None, "unknown"):
        return None
    axis, lever, tip = row.get("axis"), row.get("lever"), row.get("tip")
    if axis not in ("horizontal", "vertical"):
        return None
    if not ((lever == "horizontal" and tip in ("left", "right"))
            or (lever == "vertical" and tip in ("up", "down"))):
        return None
    relation = "parallel" if lever == axis else "perpendicular"
    if row.get("relation", relation) != relation:
        return None
    if row.get("role") == "drain":
        return Reading("local", "开启" if lever == axis else "关闭")
    return valve_reading({**row, "relation": relation})


def _detail_box(target):
    box = target["bbox"]
    if not _small_valve(target):
        return _expand(box)
    # 远景检测框可能只框住法兰；在短边为手柄的自由端预留空间。
    x, y, right, bottom = box
    dx, dy = right-x, bottom-y
    pad = .75 * max(dx, dy)
    return [max(0, x-pad), max(0, y-pad), min(1, right+pad), min(1, bottom+pad)]


def selector_crops(targets, detections):
    """仅将同一机柜内唯一的模式开关与档位刻字一起放大，避免借用邻柜读数。"""
    panels = {k: r["bbox"] for k, r in targets.items() if r["part"] == "控制柜"}
    matches = {}
    for r in candidate_regions(detections):
        if r["name"] != "消防供水设施/水泵控制柜/手动自动状态转换开关" or r["confidence"] < .55:
            continue
        owners = [k for k, box in panels.items() if contains_detail(r["bbox"], box)]
        if len(owners) == 1:
            matches.setdefault(owners[0], []).append(r["bbox"])
    crops = []
    for key, boxes in matches.items():
        if len(boxes) != 1:
            continue
        x, y, x2, y2 = boxes[0]
        w, h = x2-x, y2-y
        left, top, right, bottom = panels[key]
        crops.append({"part": key+" 转换开关细节", "bbox": [
            max(x-w, left), max(y-1.35*h, top), min(x2+w, right), min(y2+.4*h, bottom)]})
    return crops


def _retry_selector(model, image, review, items, strips, extra, usage):
    """只补读一处尚未判明的旋钮。档位、指向和模式必须一一对应，不覆盖第一次相反的证据。"""
    if len(extra) != 1 or not isinstance(items, list) or review.get("captureContext") != "onsite":
        return
    detail = extra[0]
    key = detail["part"].split()[0]
    candidates = [item for item in items if isinstance(item, dict) and item.get("id") == key]
    if len(candidates) != 1:
        return
    row = candidates[0]
    if (row.get("device") != "pump_panel" or row.get("service") not in ("normal","unknown")
            or row.get("pointer") not in (None,"unknown") or key in strips
            or "on" in (row.get("manual_light"), row.get("auto_light")) or mode_reading(row)):
        return
    prompt = (
        "只读取转换开关。按左至右抄录开关对应的实际档位文字，保留中间停止位。"
        "只看白色三角尖端或明确指针相对轴心指向的档位，不用握柄、螺钉、固定红点、电源灯或标题代替。"
        "看不清对应关系就填unknown，不能按常见顺序猜测。"
        '只返回JSON：{"marks":["左档文字","中档文字","右档文字"],'
        '"position":"left|center|right|unknown","pointer_text":"指向的档位原文",'
        '"marker":"triangle|needle|unknown","clear":false}'
    )
    content = image_review_content(image, prompt, {"supplyRegions":[detail]}, close_up=True,
                                   checks=[{"components":[detail["part"]]}])
    if len(content) < 4:
        return
    answer = invoke_required(model, [{"role":"user","content":content}])
    for k, v in (answer.usage or {}).items():
        if isinstance(v, (int, float)):
            usage[k] = usage.get(k,0) + v
    read = extract_json_object(answer.content)
    if not isinstance(read, dict):
        return
    review["selectorRead"] = {"id":key, "bbox":detail["bbox"], "initial":dict(row), "raw":read}
    marks, position = read.get("marks"), read.get("position")
    if (read.get("clear") is not True or read.get("marker") not in ("triangle","needle")
            or not isinstance(marks, list) or len(marks) not in (2,3)
            or not all(isinstance(s,str) for s in marks)
            or marks.count("手动") != 1 or marks.count("自动") != 1
            or position not in ("left","right")
            or (len(marks)==3 and marks[1] not in ("停","停止","0","断开"))):
        return
    label = marks[0 if position=="left" else -1]
    if read.get("pointer_text") == label and row.get("pointer_text") in (None, "", "unknown", label):
        row.update(clear=True, pointer="manual" if label=="手动" else "auto", pointer_text=label)


def read_states(model, image, detections):
    """只读取已定位部位。此阶段不读写主报告，可与外观核验同时执行。"""
    targets = {f"T{i}": r for i, r in enumerate(detections["supplyRegions"], 1)
               if r["part"] in STATE_PARTS.values()}
    if not targets:
        return
    parts = {r["part"] for r in targets.values()}
    prompts = [text for part, text in (("控制阀", VALVE_PROMPT), ("控制柜", MODE_PROMPT)) if part in parts]
    small = any(_small_valve(t) for t in targets.values())
    if small:
        ids = "、".join(key for key, target in targets.items() if _small_valve(target))
        task = f"仅以下远景编号用远景规则：{ids}。先沿全图管道追踪两侧去向，不能因阀小就定为泄水阀。" + SMALL_VALVE_PROMPT
        if all(_small_valve(t) for t in targets.values() if t["part"] == "控制阀"):
            prompts[0] = task
        else:
            prompts.append(task)
    crops = [{"part": key + " " + r["part"], "bbox": _detail_box(r)} for key, r in targets.items()]
    extra = selector_crops(targets, detections)
    if extra:
        crops.extend(extra)
        prompts.append("同一编号的转换开关特写属于该柜。分别读出档位刻字与尖端朝向，"
                       "区分指针、握柄及固定点。只有尖端明确指向可读的单一档位才填pointer。"
                       "电源、主备、启动、停止灯都不是手自动灯，没有对应模式灯则灯态填unknown。")
    strips = {}
    for key, target in targets.items():
        if target["part"] != "控制柜":
            continue
        strip = lamp_strip(image, target["bbox"])
        if strip:
            strips[key] = strip
            crops.append({"part": key+" 灯排", "bbox": strip["bbox"]})
            prompts.append(f"{key} 另提供一行指示灯特写。增加lamp_labels数组，按从左到右顺序逐一抄录"
                           "该特写每盏灯上方的完整文字，模糊的用unknown占位。区分手动、自动、主备。"
                           "黑色灯芯是off，白亮发光灯芯是on，不要观察外圈。")
    if small:
        # 留出近景之外的管道走向，避免把供水支路的小阀按尺寸归成泄水阀。
        for key, target in targets.items():
            if len(crops) >= 6:
                break
            if _small_valve(target):
                crops.append({"part":key+" 连接走向", "bbox":_expand(_expand(_detail_box(target)))})
        prompts.append("连接走向图与同编号近景为同一个阀。沿管道核对是否连接泵与供水管网，"
                       "有明确测试、泄水、压力表支路证据才填drain，去向不明填unknown。")
    prompt = "\n".join(prompts) + '\n只返回JSON {"items":[{"id":"T1",其余字段按上述要求填写}]}。每个原图目标各一行，id照抄T编号。'
    content = image_review_content(image, prompt, {"supplyRegions": crops}, close_up=True,
                                   checks=[{"components": [r["part"] for r in crops]}])
    if small:
        content.append({"type":"text", "text":f"仅远景阀 {ids} 要输出tip，其他编号按各自字段。只返回items的JSON。"})
    answer = invoke_required(model, [{"role":"user", "content":content}])
    return targets, strips, extra, answer


def review_states(model, image, review, usage, detections, *, pending=None):
    """汇合后才校验读数，避免后台任务修改同一份证据或重复计算 token。"""
    batch = pending.result() if pending is not None else read_states(
        model, image, {**detections, "supplyRegions": review["supplyRegions"]})
    if batch is None:
        return
    targets, strips, extra, answer = batch
    for k, v in (answer.usage or {}).items():
        if isinstance(v, (float, int)):
            usage[k] = usage.get(k, 0) + v
    data = extract_json_object(answer.content)
    items = data.get("items") if isinstance(data, dict) else None
    _retry_selector(model, image, review, items, strips, extra, usage)
    record_state_readings(review, targets, items, strips)


def _confirmed_plate(review, targets, key, text):
    """远景的相反挂牌需有第二次、同一阀门的可读文字，不能借用邻阀标牌。"""
    signs = set()
    for fact in review["observations"]:
        if fact.get("kind") != "reading" or not fact.get("readable"):
            continue
        owners = [k for k, t in targets.items() if t["part"] == "控制阀"
                  and contains_detail(fact["bbox"], _expand(t["bbox"]))]
        # 整阀框不能重复作为牌面特写。须能独立定位文字且只对应这一只阀。
        if owners != [key] or contains_detail(targets[key]["bbox"], fact["bbox"]):
            continue
        if re.search("牌|标识", fact["text"]) and not re.search("模糊|不清|无法|并非|未见|相邻|别处", fact["text"]):
            signs.update(re.findall("常[开闭]", fact["text"]))
    return signs == {text}


def record_state_readings(review, targets, items, strips):
    """用已定位的目标及独立读数判定；相同来源可重放，不重复调用模型。"""
    rows = [r for r in (items if isinstance(items, list) else [])
            if isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"] in targets]
    counts = Counter(r["id"] for r in rows)
    by_id = {r["id"]: r for r in rows if counts[r["id"]] == 1}
    review["stateReadings"] = []
    used = {o["id"] for o in review["observations"]}
    for label, part in STATE_PARTS.items():
        readings = {}
        for key, target in targets.items():
            if target["part"] != part:
                continue
            row = by_id.get(key, {})
            reading = None
            local_pose = None
            if review["captureContext"] == "onsite":
                if _small_valve(target):
                    reading = _distant_reading(row)
                    if reading and reading.state == "local":
                        # 仪表、泄水小阀不能代替主管阀位，也不能用它们的关闭判定异常。
                        local_pose, reading = reading.text, None
                else:
                    reading = valve_reading(row) if label == VALVE else mode_reading(row, strips.get(key))
            if (reading and reading.state == "supported" and _small_valve(target) and reading.plate
                    and not _confirmed_plate(review, targets, key, reading.plate)):
                # 保留读到的姿态，不能将未证实的冲突反过来当作正常。
                reading = Reading("uncertain", reading.pose)
                review.setdefault("unverifiedPlates", []).append(key)
            readings[key] = reading
            review["stateReadings"].append({"id":key, **target, "raw":row,
                                            "localPose": local_pose,
                                            "lampStrip":strips.get(key),
                                            "result":reading.text if reading else None})
        if not readings:
            continue
        state = reconcile(readings.values())
        refs = []
        for key, reading in readings.items():
            if not reading or (state == "supported" and reading.state != state):
                continue
            box = targets[key]["bbox"]
            prefix = ""
            if len(readings) > 1:
                center = (box[0]+box[2])/2
                prefix = "左侧" if center < .4 else ("右侧" if center > .6 else "中部")
            ref = "state_" + key
            while ref in used:
                ref += "_"
            used.add(ref)
            refs.append(ref)
            review["observations"].append(dict(id=ref, text=prefix+reading.text, bbox=box,
                                               kind="reading", readable=True, coverage_complete=False))
        # 有阀位可读不等于整组状态已核清，保留局部事实供展示，不转成通过依据。
        if state == "uncertain" and refs:
            review.setdefault("partialStateIds", {})[label] = refs
            refs = []
        if label == VALVE and state == "uncertain":
            counts = Counter(r["localPose"] for r in review["stateReadings"] if r["localPose"])
            if counts:
                detail = "、".join(f"{n} 处小阀外观呈{pose}" for pose, n in counts.items())
                review.setdefault("suggestions", []).append(detail + "，请另行核对主管阀位。")
        review["checks"].append(dict(label=label, state=state, evidence_ids=refs))
