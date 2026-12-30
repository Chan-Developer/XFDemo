"""供水设备的状态读数。模型只定位和读图，按同一实例的证据决定能否提示异常。"""
import json
import re
from collections import Counter
from typing import NamedTuple

from backend.modules.inspection.availability import invoke_required
from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.image_evidence import (
    candidate_regions, contains_detail, image_review_content, normalized_box, same_subject,
)
from backend.modules.inspection.panel_lamps import lamp_strip, lit_pair
from backend.modules.inspection.panel_mode import (
    bank_mode, lamp_states, mode_word, operation_pair, read_scale, selector_mode, single_lit_mode,
    unrelated_strip, verified_pair,
)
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
        tip = row.get("tip")
        if tip not in (None, "", "unknown"):
            expected = {"left": "horizontal", "right": "horizontal", "up": "vertical", "down": "vertical"}
            if not isinstance(tip, str) or tip not in expected or expected[tip] != lever:
                return None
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
    operation = operation_pair(row)
    if operation:
        row = operation
        if (row.get("pointer") not in (None, "unknown", "manual", "auto")
                or (row.get("pointer_text") not in (None, "", "unknown", "未知")
                    and not mode_word(row["pointer_text"]))):
            return None
    modes = {}
    lights = lamp_states(row, strip)
    if not lights or lights == ("on", "on"):
        return None
    if (mode_word(row.get("manual_text"), lamp=True) == "手动"
            and mode_word(row.get("auto_text"), lamp=True) == "自动"
            and lights in (("on", "off"), ("off", "on"))):
        manual = lights[0] == "on"
        lit, unlit = ("手动", "自动") if manual else ("自动", "手动")
        lamp = "运行灯" if operation else "指示灯"
        modes[manual] = f"{lit}{lamp}亮，{unlit}{lamp}灭"
    # 即使模型没填指向枚举，档位原文与灯态相反也不能直接通过。
    if modes and row.get("pointer") not in ("manual", "auto"):
        word = mode_word(row.get("pointer_text"))
        if word and (word == "手动") not in modes:
            return None
    if row.get("pointer") in ("manual", "auto"):
        manual = row["pointer"] == "manual"
        label = "手动" if manual else "自动"
        if mode_word(row.get("pointer_text")) != label:
            return None
        if lights[1 if manual else 0] == "on":
            return None
        modes[manual] = "选择开关指向" + label + "挡"
    if len(modes) != 1:
        return None
    manual, fact = next(iter(modes.items()))
    if row.get("service") == "unknown" and fact.startswith("选择开关"):
        return Reading("supported" if manual else "refuted", fact)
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


def state_proposals(detections):
    """清单漏项时只恢复取景点。候选不证明阀型、管路用途或开关状态。"""
    anchor = normalized_box(detections.get("subjectBox"))
    # UUID 路由只有类别，没有大框。仅纯管网场景允许用独立蝶阀框取景，状态仍须逐阀读图。
    network = not anchor and detections.get("fieldTask") == "water_supply"
    if (not anchor and not network) or detections.get("secondary"):
        return []
    rows = [r for r in candidate_regions(detections, limit=None)
            if network or contains_detail(r["bbox"], anchor)]

    def boxes(name, threshold):
        return [r["bbox"] for r in rows if r["name"] == name and r["confidence"] >= threshold]

    proposals = []
    valves = boxes("消防供水设施/管网蝶阀", .7)
    pipes = boxes("消防供水设施/消防给水管道", .65)
    if network:
        allowed = {"消防供水设施/管网蝶阀", "消防供水设施/消防给水管道", "湿式自动喷水灭火系统/配水管道"}
        if not pipes or any(r["name"] not in allowed for r in rows if r["confidence"] >= .65):
            return []
    # 只提取与单只蝶阀相接的管段，不能用同一张图里另一根管道代替。
    if 0 < len(valves) <= 3:
        for i, valve in enumerate(valves):
            if any(same_subject(valve, peer) or same_subject(peer, valve)
                   for j, peer in enumerate(valves) if i != j):
                continue
            if network or any(same_subject(pipe, _expand(valve)) and not any(
                    same_subject(pipe, _expand(peer)) for j, peer in enumerate(valves) if i != j)
                   for pipe in pipes):
                proposals.append(dict(part="控制阀", bbox=valve))
    panels = boxes("消防供配电/消防设备控制柜", .65)
    switches = boxes("消防供水设施/水泵控制柜/手动自动状态转换开关", .75)
    if len(panels) == 1 and switches and all(contains_detail(s, panels[0]) for s in switches):
        proposals.append(dict(part="控制柜", bbox=panels[0]))
    return proposals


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
        crops.append({"part": key+" 转换开关细节", "selector": boxes[0], "bbox": [
            max(x-w, left), max(y-1.35*h, top), min(x2+w, right), min(y2+.4*h, bottom)]})
    return crops


SELECTOR_PROMPT = """只读同一个泵柜的转换开关。第一张含刻度牌、刻字与开关；第二张是相同开关的近景。
先逐字抄录从左到右的实际档位，保留停止或0，未知位置写unknown。标题不是各档刻字。不能套用常见排序。
再观察旋钮上随动的三角标或指针，判断尖端从轴心指向哪一档（不是握柄方向、固定圆点、反光或螺钉）。
若档位文字模糊、指向不明或二者无法对应，clear=false；不要推断运行状态。
只返回JSON：{"marks":["左档","中档","右档"],"marker":"triangle|needle|unknown","position":"left|center|right|unknown","pointer_text":"所指单个档位原文或unknown","clear":false}"""


def _retry_selector(model, image, review, items, strips, extra, usage):
    """逐柜补读，不跨柜合并证据。已读明的灯态不追加推理，每图最多两次补读。"""
    if not extra or not isinstance(items, list) or review.get("captureContext") != "onsite":
        return
    reads = {}
    for detail in extra:
        key = detail["part"].split()[0]
        rows = [r for r in items if isinstance(r, dict) and r.get("id") == key]
        if len(rows) != 1 or key in reads:
            continue
        row, strip = rows[0], strips.get(key)
        if (row.get("device") != "pump_panel" or row.get("service") not in ("normal", "unknown")
                or (strip and not unrelated_strip(row.get("lamp_labels"), strip))
                or "on" in (row.get("manual_light"), row.get("auto_light"))):
            continue
        # 先封存首读，只有独立近景与首读不矛盾时才放行；超预算也不绕过。
        initial = dict(row)
        row["clear"] = False
        if len(reads) >= 2:
            review.setdefault("selectorSkipped", {})[key] = "view_budget"
            continue
        # 全图与柜体已由首轮确认。这里两张局部取自同一开关，顺序固定为刻字、旋钮。
        x, y, right, bottom = switch = detail.get("selector", detail["bbox"])
        dx, dy = right-x, bottom-y
        left, top, xmax, ymax = detail["bbox"]
        tight = [max(left, x-.35*dx), max(top, y-.5*dy),
                 min(xmax, right+.35*dx), min(ymax, bottom+.15*dy)]
        views = [dict(name="刻度牌", bbox=tight), dict(name="旋钮", bbox=switch)]
        parts = image_review_content(image, "", {}, views=views, close_up=True)
        crops = [p for p in parts[1:] if p["type"] == "image_url"]
        audit = reads[key] = {"id":key, "bbox":tight, "selector":switch, "initial":initial}
        if len(crops) != 2:
            audit["reason"] = "missing_crops"
            continue
        answer = invoke_required(model, [{"role":"user", "content":[
            {"type":"text", "text":SELECTOR_PROMPT}, *crops]}])
        for k, v in (answer.usage or {}).items():
            if isinstance(v, (int, float)):
                usage[k] = usage.get(k, 0) + v
        read = audit["raw"] = extract_json_object(answer.content)
        if not isinstance(read, dict):
            audit["reason"] = "invalid_response"
            continue
        mode, reason = read_scale(read)
        if not mode:
            if reason == "stop_position" and (row.get("pointer") in ("manual", "auto")
                                              or mode_word(row.get("pointer_text"))):
                reason = "conflicting_pointer"
            audit["reason"] = reason
            continue
        label = "手动" if mode == "manual" else "自动"
        prior_text = row.get("pointer_text")
        if (row.get("pointer") not in (None, "", "unknown", mode)
                or (prior_text not in (None, "", "unknown", "未知") and mode_word(prior_text) != label)):
            audit["reason"] = "conflicting_pointer"
            continue
        row.update(clear=True, pointer=mode, pointer_text=label)
        audit["result"] = mode
    if reads:
        review["selectorReads"] = reads
        if len(reads) == 1:
            review["selectorRead"] = next(iter(reads.values()))


def read_states(model, image, detections, *, retry=False):
    """只读取已定位部位。此阶段不读写主报告，可与外观核验同时执行。"""
    targets = {f"T{i}": r for i, r in enumerate(detections["supplyRegions"], 1)
               if r["part"] in STATE_PARTS.values()}
    if not targets:
        return
    parts = {r["part"] for r in targets.values()}
    prompts = [text for part, text in (("控制阀", VALVE_PROMPT), ("控制柜", MODE_PROMPT)) if part in parts]
    field_valves = detections.get("fieldTask") == "water_supply" and "控制阀" in parts
    if field_valves:
        prompts.append("区分扇形定位齿盘与封闭蜗轮箱。沿法兰两端看本阀管轴，沿转轴到长柄自由端看柄向。"
                       "多根立管逐根读，勿把法兰横边当手柄。每个编号仅返回一项，单行完整 JSON。")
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
    prompt = "\n".join(prompts)
    if not (retry or detections.get("stateProposals")):
        prompt += '\n只返回JSON {"items":[{"id":"T1",其余字段按上述要求填写}]}。每个原图目标各一行，id照抄T编号。'
    content = image_review_content(image, prompt, {"supplyRegions": crops}, close_up=True,
                                   checks=[{"components": [r["part"] for r in crops]}])
    if small and not (retry or detections.get("stateProposals")):
        content.append({"type":"text", "text":f"仅远景阀 {ids} 要输出tip，其他编号按各自字段。只返回items的JSON。"})
    if retry or detections.get("stateProposals"):
        names = "、".join(targets)
        tail = (f"严格返回 JSON 对象，items 为数组。只读这 {len(targets)} 个编号：{names}。id 仅填原编号，不带部件名称。"
                "局部图是同一目标的放大，不重复编号。不确定仍返回该编号并填 clear=false。")
        if detections.get("stateProposals"):
            tail += ("候选可能不是目标。仅当确认是现场管网控制阀或消防泵控制柜才读状态，"
                     "不能确认时 device=unknown。除 items 外，顶层另填 capture_context："
                     "已安装现场 onsite，产品展示 product，其他 unknown。")
        content.append({"type": "text", "text": tail})
    answer = invoke_required(model, [{"role":"user", "content":content}],
                             response_format={"type": "json_object"} if field_valves else None)
    return targets, strips, extra, answer


def _check_lit_pair(model, image, review, usage, targets, items, strips):
    # 多柜同框不猜灯与柜的对应关系；每图最多再看一次，两张图均不提供首读答案。
    cabinets = [k for k, t in targets.items() if t["part"] == "控制柜"]
    if len(cabinets) != 1 or strips or review.get("captureContext") != "onsite" or not isinstance(items, list):
        return
    key = cabinets[0]
    rows = [r for r in items if isinstance(r, dict) and r.get("id") == key]
    if len(rows) != 1 or not single_lit_mode(rows[0]):
        return
    boxes = lit_pair(image, targets[key]["bbox"])
    if not boxes:
        return
    views = [dict(name="灯位", bbox=b) for b in boxes]
    crops = [p for p in image_review_content(image, "", views=views, close_up=True)[2:] if p["type"] == "image_url"]
    if len(crops) != 2:
        return
    prompt = ("按图片顺序逐字读出两盏灯正上方各自的完整标签。只看灯芯是否发光，忽略外圈颜色。"
              "不猜测用途。反光、看不清或标签与灯不对应填unknown，clear为false。只返回JSON："
              '{"labels":["原文1","原文2"],"centers":["on|off|unknown","on|off|unknown"],"clear":true}')
    answer = invoke_required(model, [{"role":"user", "content":[{"type":"text", "text":prompt}, *crops]}])
    for k, v in (answer.usage or {}).items():
        if isinstance(v, (int, float)):
            usage[k] = usage.get(k, 0) + v
    read = extract_json_object(answer.content)
    mode = verified_pair(rows[0], read)
    review["lampPairRead"] = {"id": key, "boxes": boxes, "raw": read, "result": mode}
    return {key: mode} if mode else None


BANK_PROMPT = """只核验一个旋钮。先看完整档位牌，再看转轴上的三角标记及其尖端。
从左至右逐一抄录三个档位，保留每个泵号及#号；选中档位逐字抄为pointer_text。
严禁按手柄长端、按钮颜色、邻近开关推断指向。无三个清晰档位、标记与刻度无法对应时选unknown。
只返回JSON：{"marks":["左档原文","中档原文","右档原文"],"marker":"triangle|needle|unknown",
"position":"left|center|right|unknown","pointer_text":"指向的档位原文","clear":false}"""


def _paired_selectors(model, image, review, targets, detections, items, strips, usage):
    """双开关分别读数、与首轮两组铭牌交叉核对。只在两组同向且无冲突时汇总。"""
    panels = [k for k, v in targets.items() if v["part"] == "控制柜"]
    if len(panels) != 1 or panels[0] in strips or not isinstance(items, list) or review.get("captureContext") != "onsite":
        return
    key = panels[0]
    rows = [r for r in items if isinstance(r, dict) and r.get("id") == key]
    if len(rows) != 1 or rows[0].get("device") != "pump_panel":
        return
    row = rows[0]
    pointer, caption = row.get("pointer"), row.get("pointer_text")
    # 远景填了挡位但 clear=false 只是线索，不能阻止两只开关分别取证。
    hinted = pointer not in (None, "unknown") or caption not in (None, "", "unknown")
    if row.get("clear") is True or "on" in (row.get("manual_light"), row.get("auto_light")):
        return
    if hinted and (row.get("clear") is not False or pointer not in ("manual", "auto")
                   or row.get("service") not in ("normal", "unknown")
                   or mode_word(caption) != ("手动" if pointer == "manual" else "自动")):
        return
    owner = targets[key]["bbox"]
    boxes = sorted(r["bbox"] for r in candidate_regions(detections)
                   if r["name"] == "消防供水设施/水泵控制柜/手动自动状态转换开关"
                   and r["confidence"] >= .65 and contains_detail(r["bbox"], owner))
    if len(boxes) != 2 or boxes[0][2] >= boxes[1][0] or min(b[3] for b in boxes) <= max(b[1] for b in boxes):
        return
    if any(min((r-x)*detections.get("imageWidth", 0), (b-y)*detections.get("imageHeight", 0)) < 48
           for x, y, r, b in boxes):
        return
    audit = review["bankSelectors"] = {"target": key, "initial": dict(row), "reads": []}
    modes, ids = set(), set()
    for x, y, r, b in boxes:
        dx, dy = r-x, b-y
        plate = [max(owner[0], x-.3*dx), max(owner[1], y-.55*dy),
                 min(owner[2], r+.3*dx), min(owner[3], b+.15*dy)]
        views = [{"name": "档位牌", "bbox": plate}, {"name": "旋钮", "bbox": [x,y,r,b]}]
        windows = []
        parts = image_review_content(image, "", views=views, close_up=True, shown=windows)
        crops = [p for p in parts[1:] if p["type"] == "image_url"]
        if len(crops) != 2:
            audit["reason"] = "missing_crop"
            return
        response = invoke_required(model, [{"role": "user", "content": [
            *crops, {"type": "text", "text": BANK_PROMPT}]}])
        for k, v in (response.usage or {}).items():
            if isinstance(v, (float, int)):
                usage[k] = usage.get(k, 0) + v
        raw = extract_json_object(response.content)
        audit["reads"].append({"windows": windows, "raw": raw})
        read = bank_mode(raw)
        if not read or ids.intersection(read[1]):
            audit["reason"] = "ambiguous_scale"
            return
        modes.add(read[0])
        ids.update(read[1])
    text = str(row.get("manual_text", "")) + str(row.get("auto_text", ""))
    reported = set(re.findall(r"([1-9]\d?)\s*[#号]", text))
    if hinted and modes != {pointer}:
        audit["reason"] = "conflicting_pointer"
        return
    if reported and reported != ids:
        audit["reason"] = "mixed_or_unmatched"
        return
    if hinted or not reported or len(modes) != 1:
        # 全柜灯字不一定包含泵号。保留两块铭牌与各自的位置，交给独立取景复读。
        audit.update(reason="needs_bank_confirmation", boxes=boxes)
        return
    mode = modes.pop()
    audit["position"] = mode
    if row.get("service") not in ("normal", "unknown"):
        audit["reason"] = "service_not_confirmed"
        return
    row.update(clear=True, pointer=mode, pointer_text="手动" if mode == "manual" else "自动")


def _state_reply(batch, usage, *, local_q4):
    targets, _, _, answer = batch
    for k, v in (answer.usage or {}).items():
        if isinstance(v, (float, int)):
            usage[k] = usage.get(k, 0) + v
    data = extract_json_object(answer.content)
    items = data.get("items") if isinstance(data, dict) else None
    if local_q4:
        # 部分回答直接返回整个数组，或照抄了“编号 部件名”。只接受精确对应的编号，禁止按顺序分配。
        if items is None:
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (answer.content or "").strip())
            try:
                rows = json.loads(raw)
                if isinstance(rows, list):
                    items = rows
            except ValueError:
                pass
        if isinstance(items, list):
            names = {key + " " + target["part"]: key for key, target in targets.items()}
            items = [dict(row, id=names[row["id"]]) if isinstance(row, dict)
                     and isinstance(row.get("id"), str) and row["id"] in names else row for row in items]
    counts = Counter(row["id"] for row in (items if isinstance(items, list) else [])
                     if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] in targets)
    receipt = dict(expected=len(targets), matched=sum(n == 1 for n in counts.values()),
                   missing=[k for k in targets if not counts[k]],
                   duplicate=[k for k, n in counts.items() if n > 1])
    if data is None and not isinstance(items, list):
        receipt["reason"] = "invalid_json"
    elif not isinstance(items, list):
        receipt["reason"] = "missing_items"
    elif not counts:
        receipt["reason"] = "no_target_ids"
    return items, (data or {}).get("capture_context"), receipt


def review_states(model, image, review, usage, detections, *, pending=None):
    """汇合后才校验读数，避免后台任务修改同一份证据或重复计算 token。"""
    batch = pending.result() if pending is not None else read_states(
        model, image, detections if detections.get("stateProposals")
        else {**detections, "supplyRegions": review["supplyRegions"]})
    if batch is None:
        return
    local_q4 = is_local_q4(model)
    items, context, receipt = _state_reply(batch, usage, local_q4=local_q4)
    review["stateReceipts"] = [receipt]
    proposed = bool(detections.get("stateProposals"))
    # 仅整批结构失效时补一次。有效的未知、重复编号、矛盾读数都不能重试到满意为止。
    if (receipt.get("reason") and local_q4 and not proposed
            and review["captureContext"] == "onsite" and not review.get("error")):
        batch = read_states(model, image, {**detections, "supplyRegions": review["supplyRegions"]}, retry=True)
        items, context, receipt = _state_reply(batch, usage, local_q4=local_q4)
        review["stateReceipts"].append(receipt)
    targets, strips, extra, _ = batch
    if proposed:
        review["stateProposals"] = list(targets.values())
        review["captureContext"] = context if context in ("onsite", "product") else "unknown"
        if review["captureContext"] != "onsite":
            record_state_readings(review, targets, items, strips)
            return
    _retry_selector(model, image, review, items, strips, extra, usage)
    _paired_selectors(model, image, review, targets, detections, items, strips, usage)
    pairs = _check_lit_pair(model, image, review, usage, targets, items, strips)
    record_state_readings(review, targets, items, strips, pairs)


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


def record_state_readings(review, targets, items, strips, pairs=None):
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
                    mode = (pairs or {}).get(key)
                    if label == MODE and not reading and mode and mode == single_lit_mode(row) and not strips:
                        reading = Reading("supported" if mode == "手动" else "refuted",
                                          f"泵柜{mode}指示灯亮，面板指示为{mode}模式")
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
        # 补检只覆盖被定位到的目标，不能把局部正常推成全组已排除。
        if state == "refuted" and review.get("stateProposals"):
            state = "uncertain"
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
        check = dict(label=label, state=state, evidence_ids=refs)
        if state == "supported" and review.get("stateProposals"):
            check["evidenceBasis"] = "proposal_risk"
        review["checks"].append(check)
