"""由已确认的设施和检查范围检索现场检查项。候选框只用于选取细节图。"""
import re
from backend.modules.inspection.facility_checks import PIN, WIRING
from backend.modules.inspection.water_supply import RULES as SUPPLY_RULES

from backend.modules.inspection.image_evidence import candidate_regions, normalized_box, same_subject
from backend.modules.inspection.labels import APPEARANCE_LABELS, BRANCH_LABELS, INTERNAL_LABELS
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
    "室内消火栓无消防水带": (("消防水带",), "查折叠或盘卷的织物水带，不要把细软管当水带。"),
    "室内消火栓无消防水枪": (("消防水枪",), "查水枪本体及支架，勿将水带接头当成水枪。"),
    "室内消火栓消防接口缺失": (("消防接口",), "查栓体出水端的消防接口是否在位，勿用水带接头作证。"),
    BEND: (("软管",), "先区分织物水带与软管卷盘。有卷盘才查供水管压扁、死折，正常弧度不算。"),
    "室内消火栓无箱体": (("箱体",), "查箱壁、箱底及边框，局部特写不能证明无箱体。"),
    "室内消火栓箱锈蚀": (("箱体", "箱门"), "查箱体和门框的锈斑；污渍、划痕、红漆本身不能证明锈蚀。"),
    "室内消火栓箱门缺失": (("箱门",), "箱门是否仍连在箱体上？打开的门不是缺失，注意两侧门扇。"),
    SIGN: (("文字标志", "箱门"), "查门面是否有中文消火栓字样，不要求英文。"),
    BLUR: (("文字标志", "箱门"), "区分标识本身脱落模糊和照片失焦、反光。"),
    "室内消火栓箱体或箱门被物品遮挡": (("箱门", "箱体"), "核对实际阻挡箱体或开门的物品和位置。"),
    INSTRUCTION: (("操作说明",), "查看使用说明是否清晰，张贴也认可，仅作建议。"),
    "室外消火栓本体缺失或无法确认": (("栓体",), "核对立式栓体和出水端，不清晰不等于缺失。"),
    "室外消火栓被遮挡或圈占": (("栓体", "接口"), "查看实际进入和接近栓体的路径。"),
    "室外消火栓明显破损或锈蚀": (("栓体", "阀杆", "接口"), "核对具体锈斑、裂口或断裂位置。"),
    "室外消火栓标识缺失或不可辨": (("栓体",), "检查现场标识位置和实际可读文字。"),
    "灭火器缺失或数量不足": (("瓶体",), "必须能核对整个配置点及应配数量，不能根据单台特写判断数量。"),
    PRESSURE: (("压力指示器",), "核对每只表的指针尖端方位及色区。"),
    "灭火器喷管或压把缺失损坏": (("喷管", "提压把", "喷嘴"), "分别核对喷管和压把，两者都清晰完整才能排除。"),
    "灭火器瓶体明显破损或锈蚀": (("瓶体",), "核对筒体破损和锈迹，不把污渍当锈蚀。"),
    "灭火器被遮挡或取用受限": (("瓶体", "车架"), "查前方取用路径和阻挡物。"),
    "水泵接合器操作区域被遮挡": (("本体", "接口", "手轮"), "描述什么物体实际挡住哪个接口、手轮或操作路径；周围有绿植不等于操作受阻。"),
    "水泵接合器现场标志缺失": (("本体", "铭牌"), "回看现场标志及文字，不以铭牌替代现场标志。拍不清文字不等于缺失。"),
    **{label: (rule.parts, rule.question) for label, rule in SUPPLY_RULES.items()},
    "报警管路阀门关闭": (("报警管路",), "沿报警支管定位阀门，读取该阀的开关标记。"),
    "进出口控制阀关闭": (("进水口", "出水口"), "分别核对进口与出口控制阀的阀位，不借用支管读数。"),
    COVER: (("点型火灾探测器",), "看格栅和进烟孔，区分独立防尘罩与外壳。"),
    MOUNT: (("点型火灾探测器",), "从底座侧缘确认与安装面的贴合或间隙。"),
    PANEL: (("报警控制器显示器",), "读取屏幕状态文字，不根据按钮或黑屏判定。"),
    SPRINKLER: (("洒水喷头",), "对照支架、溅水盘和感温元件，核实表面是否裸露，有无附着涂料或包覆物。"),
    "疏散通道被占用堵塞": (("标志灯具", "照明灯具"), "回看整条通行路径，指示灯本身不能证明是否畅通。"),
    "防火门闭门器可见破损": (("闭门器",), "检查闭门器本体、连杆及连接端。"),
    "防火门门扇或门框可见破损": (("门扇", "门框"), "分别检查门扇和门框的破洞、断裂。"),
}


def build_check_plan(branch, scope, detections):
    if branch == "water_supply":
        visible = {r["part"] for r in detections.get("supplyRegions", [])}
        return [{"label": label, "question": rule.question,
                 "components": [part for part in rule.parts if part in visible]}
                for label, rule in SUPPLY_RULES.items() if visible.intersection(rule.parts)]
    labels = BRANCH_LABELS.get(branch, [])
    if branch == "indoor_hydrant":
        labels = APPEARANCE_LABELS if scope == "箱体外观" else INTERNAL_LABELS
    anchor = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    names = list(dict.fromkeys(
        r["name"] for r in candidate_regions(detections, include_review=True)
        if r["name"].startswith(PREFIXES.get(branch, ()))
        and (not anchor or same_subject(r["bbox"], anchor))
    ))
    items = []
    for label in labels:
        if label == "灭火器压力指示器不可辨":
            continue  # 读数不清是证据不足，并非独立异常。
        terms, question = CHECKS[label]
        candidates = [name for name in names if any(term in name for term in terms)]
        items.append({"label": label, "question": question, "components": candidates})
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


def check_questions(items):
    lines = []
    for item in items:
        label = item["label"]
        line = f"{label}：{item['question']}"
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
