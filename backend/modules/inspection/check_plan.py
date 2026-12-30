"""由已确认的设施和检查范围检索现场检查项。候选框只用于选取细节图。"""
import re
from itertools import combinations
from backend.modules.inspection.facility_checks import PIN, SEQUENCER, WIRING
from backend.modules.inspection.water_supply import BLOCKED, FLOOD, RULES as SUPPLY_RULES

from backend.modules.inspection.image_evidence import candidate_regions, normalized_box, same_subject
from backend.modules.inspection.labels import APPEARANCE_LABELS, BRANCH_LABELS, INTERNAL_LABELS, OUTDOOR_BURIED
from backend.modules.inspection.visual_claims import BEND, BLUR, COVER, DOUBT, INSTRUCTION, MOUNT, PANEL, PRESSURE, SIGN, SPRINKLER

# 按训练集组件全名区分同名零件，同一系统内的喷头、报警阀和探测器也不能互相代证。
PREFIXES = {
    "emergency_lighting": ("消防应急照明和疏散指示系统/",),
    "indoor_hydrant": ("室内消火栓/",),
    "outdoor_hydrant": ("室外消火栓/",),
    "fire_extinguisher": ("灭火器/",),
    "water_pump_connector": ("消防水泵接合器/",),
    "water_supply": ("消防供水设施/", "消防供配电/"),
    "wet_alarm_valve": ("湿式自动喷水灭火系统/湿式报警阀组",),
    "sprinkler": ("湿式自动喷水灭火系统/洒水喷头/",),
    "fire_detector": ("火灾自动报警系统/点型火灾探测器",),
    "fire_alarm_controller": ("火灾自动报警系统/火灾报警控制器",),
    "evacuation_passage": ("消防应急照明和疏散指示系统/",),
    "fire_door": ("防火门/",),
}

# 名称用于选图，问题用于取证；异常是否成立仍由独立的证据校验决定。
CHECKS = {
    PIN: (("保险装置", "提压把"), "在压把销孔找保险销。仅完整无遮挡、明确销孔为空才报缺失，铅封、拉环不可见不等于销缺失。"),
    WIRING: (("灯具",), "从应急灯具进线口追踪同一段接线。明确保护管或线槽中断且有裸露导线才报告，不能借用附近普通线缆。"),
    "室内消火栓手轮缺失": (("手轮",), "检查栓体上方的手轮及连接处，区分阀杆与手轮。"),
    "室内消火栓栓口方向错误": (("消防接口",), "对照箱体背板看栓口轴线，垂直向外还是朝左、朝右？不能只看拍摄方向。"),
    "室内消火栓无消防水带": (("消防水带",), "先找宽扁织物水带，可能为白色叠带、成卷扁带。红色圆盘内的圆形细胶管是软管卷盘，不算织物水带。柜内储带区完整可见且没有织物带才报缺失。"),
    "室内消火栓无消防水枪": (("消防水枪",), "查水枪本体及支架，勿将水带接头当成水枪。"),
    "室内消火栓消防接口缺失": (("消防接口",), "查栓体出水端的消防接口是否在位，勿用水带接头作证。"),
    BEND: (("软管",), "先区分织物水带与软管卷盘。有卷盘才查供水管压扁、死折，正常弧度不算。"),
    "室内消火栓无箱体": (("箱体",), "看箱壁、箱底或边框是否在位，说明可见部位。局部特写不能证明无箱体。"),
    "室内消火栓箱锈蚀": (("箱体", "箱门"), "查箱体和门框的锈斑；污渍、划痕、红漆本身不能证明锈蚀。"),
    "室内消火栓箱门缺失": (("箱门",), "箱门是否仍连在箱体上？打开的门不是缺失，注意两侧门扇。"),
    SIGN: (("文字标志", "箱门"), "读取箱门上实际可辨的中文字，能读时用reading并写出原文，不要求英文。"),
    BLUR: (("文字标志", "箱门"), "看门上标识是否清晰，区分标识本身脱落模糊和照片失焦、反光。"),
    "室内消火栓箱体或箱门被物品遮挡": (("箱门", "箱体"), "核对实际阻挡箱体或开门的物品和位置。"),
    INSTRUCTION: (("操作说明",), "查看使用说明是否清晰，张贴也认可，仅作建议。"),
    "室外消火栓本体缺失或无法确认": (("栓体",), "核对立式栓体和出水端，不清晰不等于缺失。"),
    "室外消火栓被遮挡或圈占": (("栓体", "接口"), "查看实际进入和接近栓体的路径。"),
    OUTDOOR_BURIED: (("栓体", "接口"), "沿栓身从底座看到出水口。地砖、土层或混凝土是否埋住栓身直至出水口？交代地面与接口位置，草木遮挡、低视角不算埋压。"),
    "室外消火栓明显破损或锈蚀": (("栓体", "阀杆", "接口"), "核对具体锈斑、裂口或断裂位置。"),
    "室外消火栓标识缺失或不可辨": (("栓体",), "检查现场标识位置和实际可读文字。"),
    "灭火器缺失或数量不足": (("瓶体",), "只在配置点全景、配置牌应配数与实际数量均清晰时，按“配置点全景，灭火器配置牌应配N具，实有M具”记录。无配置牌不猜数量。"),
    PRESSURE: (("压力指示器",), "核对每只表的指针尖端方位及色区。"),
    "灭火器喷管或压把缺失损坏": (("喷管", "提压把", "喷嘴"), "分别核对喷管和压把，两者都清晰完整才能排除。"),
    "灭火器瓶体明显破损或锈蚀": (("瓶体",), "核对筒体破损和锈迹，不把污渍当锈蚀。"),
    "灭火器被遮挡或取用受限": (("瓶体", "车架"), "查前方取用路径和阻挡物。"),
    "水泵接合器操作区域被遮挡": (("本体", "接口", "手轮"), "描述什么物体实际挡住哪个接口、手轮或操作路径；周围有绿植不等于操作受阻。"),
    "水泵接合器现场标志缺失": (("本体", "铭牌"), "先读挂牌上的系统与服务范围，再看周围标志。仅见铭牌或文字不清不能判缺失；缺失须说明周围安装区域完整可见且为空。"),
    **{label: (rule.parts, rule.question) for label, rule in SUPPLY_RULES.items()},
    "报警管路阀门关闭": (("报警管路",), "沿报警支管定位阀门，读取该阀的开关标记。"),
    "进出口控制阀关闭": (("进水口", "出水口"), "分别核对进口与出口控制阀的阀位，不借用支管读数。"),
    COVER: (("点型火灾探测器",), "找到天花板探测器，核实是额外套住进烟孔的光滑防尘罩（有罩沿、独立外层），还是本体裸露格栅。孔槽清晰外露则无罩；说明罩沿和遮盖关系。不能仅凭颜色或看不到格栅下结论。"),
    MOUNT: (("点型火灾探测器",), "核对吸顶安装、周围有无遮挡及底座侧缘是否贴合。接缝不清仍用uncertain加框记录可见安装方式和遮挡情况，不能推断无间隙。"),
    PANEL: (("报警控制器显示器",), "读取屏幕状态文字，不根据按钮或黑屏判定。"),
    SPRINKLER: (("洒水喷头",), "对照支架、溅水盘和感温元件，核实表面是否裸露，有无附着涂料或包覆物。"),
    "疏散通道被占用堵塞": (("标志灯具", "照明灯具"), "回看整条通行路径，指示灯本身不能证明是否畅通。"),
    "防火门闭门器可见破损": (("闭门器",), "检查闭门器本体、连杆及连接端。"),
    SEQUENCER: (("顺序器", "门框"), "双扇门核对上框中央顺序器摆臂及固定端，不是两侧闭门器。须看清两门扇搭接处、全段上框且安装位明确为空才报缺失。不可见或内置式不推断。"),
    "防火门门扇或门框可见破损": (("门扇", "门框"), "分别检查门扇和门框的破洞、断裂。"),
}


def _distinct_pair(regions, part):
    """主体内的两件五金需左右分离且大致同高，不能把一个部件的重框算两次。"""
    boxes = [r["bbox"] for r in regions if r["name"] == "防火门/" + part]
    for (x, y, end, base), (u, v, right, bottom) in combinations(boxes, 2):
        dx = abs(x + end - u - right) / 2
        if dx < .65 * max(end - x, right - u):
            continue
        if part == "门扇":
            overlap = min(base, bottom) - max(y, v)
            if overlap >= .5 * max(base - y, bottom - v):
                return True
        elif abs(y + base - v - bottom) / 2 <= .3 * dx:
            return True
    return False


def _paired_door_parts(candidates, anchor):
    """开门时门扇位于框外，闭门器也可能略高于框。只触发检查，不扩大证据归属。"""
    reliable = [r for r in candidates if r["confidence"] >= .65 and not r.get("reviewOnly")]
    frames = [r["bbox"] for r in reliable if r["name"] == "防火门/门框"]
    if len(frames) > 1:
        return False
    frame = frames[0] if frames else anchor
    if not frame or (anchor and not same_subject(frame, anchor)):
        return False
    left, top, right, bottom = frame
    width = right - left
    # 部分门框标注只覆盖上横梁，不能按横梁厚度推算门扇高度。
    scale = max(width, bottom - top)
    leaves, closers = set(), set()
    for region in reliable:
        x, y, end, base = region["bbox"]
        cx = ((x + end) / 2 - left) / width
        if region["name"] == "防火门/门扇" and frames:
            if not (y <= top + .25 * scale and base >= top + .45 * scale and end - x <= .85 * width):
                continue
            if cx < .4 and min(abs(x-left), abs(end-left)) <= .14 * width:
                leaves.add("left")
            if cx > .6 and min(abs(x-right), abs(end-right)) <= .14 * width:
                leaves.add("right")
        elif region["name"] in {"防火门/常闭式防火门闭门器", "防火门/常开式防火门闭门器"}:
            cy = ((y + base) / 2 - top) / scale
            if not (-.15 <= cy <= .35 and base >= top and end - x < width * .5):
                continue
            if not frames and not same_subject(region["bbox"], frame):
                continue
            if -.12 <= cx < .4:
                closers.add("left")
            if .6 < cx <= 1.12:
                closers.add("right")
    return len(leaves) == 2 or len(closers) == 2


def build_check_plan(branch, scope, detections):
    if branch == "water_supply":
        visible = {r["part"] for r in detections.get("supplyRegions", [])}
        # 露天稳压设备也有地面，不能据此派发室内泵房环境题。
        excluded = (FLOOD, BLOCKED) if detections.get("supplySite") in ("roof", "outdoor") else ()
        return [{"label": label, "question": rule.question,
                 "components": [part for part in rule.parts if part in visible]}
                for label, rule in SUPPLY_RULES.items() if label not in excluded and visible.intersection(rule.parts)]
    labels = BRANCH_LABELS.get(branch, [])
    if branch == "indoor_hydrant":
        labels = APPEARANCE_LABELS if scope == "箱体外观" else INTERNAL_LABELS
    anchor = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    candidates = candidate_regions(detections, include_review=True)
    regions = [
        r for r in candidates
        if r["name"].startswith(PREFIXES.get(branch, ()))
        and (not anchor or same_subject(r["bbox"], anchor))
    ]
    names = list(dict.fromkeys(r["name"] for r in regions))
    if branch == "fire_door":
        # 单扇门不派发双扇专项。成对五金只触发取证，不能直接证明缺失。
        strong = [r for r in regions if r["confidence"] >= .65 and not r.get("reviewOnly")]
        if not (any(r["name"] == "防火门/顺序器" for r in strong)
                or _distinct_pair(strong, "门扇")
                or _distinct_pair(strong, "常闭式防火门闭门器")
                or _paired_door_parts(candidates, anchor)):
            labels = [label for label in labels if label != SEQUENCER]
    items = []
    for label in labels:
        if label == "灭火器压力指示器不可辨":
            continue  # 读数不清是证据不足，并非独立异常。
        terms, question = CHECKS[label]
        components = [name for name in names if any(term in name for term in terms)]
        items.append({"label": label, "question": question, "components": components})
    # 未定位的部位仍要回看全图，不能跳过缺失项。
    items.sort(key=lambda item: not item["components"])
    return items


# 白名单只允许跳过依赖特定配置的状态检查，禁止把必查件的缺失改为不适用。
CONDITIONAL = {
    BEND: ("卷盘", "箱内", "软管卷盘"),
}


def inapplicable_fact(label, facts, detections, data, prior=()):
    if label not in CONDITIONAL or data.get("scope_complete") is not True or data.get("capture_context") != "onsite":
        return None
    part, area, target = CONDITIONAL[label]
    if any(part in r["name"] for r in candidate_regions(detections, include_review=True)):
        return None
    if any(part in o["text"] and o["kind"] != "absence" for o in prior):
        return None
    for o in facts:
        text = o["text"]
        if (o["kind"] == "absence" and o["coverage_complete"] and not DOUBT.search(text)
                and area in text and re.search(r"全景|全貌|全部可见|完整可见", text)
                and not re.search(r"局部|不完整|遮挡(?!物)|未拍全", text.replace("无遮挡", ""))
                and re.search(rf"(?:未安装|未设置|未配|没有|无){target}", text)):
            return o
    return None


def claim_key(key):
    """只还原本轮的编号写法，绝不推测缺失编号或跨问题映射。"""
    if not isinstance(key, str):
        return None
    key = key.strip()
    match = re.fullmatch(r"\[([Cc][1-9]\d*)\]|([Cc][1-9]\d*)", key)
    return (match[1] or match[2]).upper() if match else key


def decode_checks(rows, labels, rejected):
    """编号仅在本轮问题清单内有效，不能使用回答顺序或上一轮的编号。"""
    aliases = {}
    for i, label in enumerate(labels, 1):
        ref = f"C{i}"
        for key in (ref, f"[{ref}]", f"[{ref}] {label}", label):
            aliases[key] = (label, ref)

    matched, seen = {}, set()
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        key = row.get("label") if isinstance(row, dict) else None
        pair = aliases.get(claim_key(key))
        if not pair:
            rejected.append({"index": index, "reason": "unknown_check"})
            continue
        label, ref = pair
        if label in seen:
            # 同一项同时用编号和全名作答时，也不能选取其中一条有利的结果。
            matched.pop(label, None)
            rejected.append({"label": label, "reason": "duplicate_check"})
        elif claim_key(row.get("claim", ref)) != ref:
            rejected.append({"label": label, "reason": "mismatched_check_id"})
        else:
            matched[label] = {**row, "label": label}
        seen.add(label)
    return list(matched.values())


def check_questions(items):
    lines = []
    for index, item in enumerate(items, 1):
        label = item["label"]
        line = f"[C{index}] {label}：{item['question']}"
        if "subjectBox" in item:
            line += f"本项只查第二设备（原图归一化框{item['subjectBox']}），不能借用主设备的证据。"
        if label in CONDITIONAL:
            _, area, target = CONDITIONAL[label]
            if label == BEND:
                line += "红色栓体有手轮和接口，不是卷盘；卷盘须看到圆盘和缠绕的细软管。"
            line += (f"仅当{area}全景无遮挡，能确认未安装{target}，才可用not_applicable，"
                     "以absence引用完整区域、未安装的部件和原图框，coverage_complete=true。"
                     "局部未拍到、遮挡或看不清仍为uncertain。")
        lines.append(line)
    return "\n".join(lines)
