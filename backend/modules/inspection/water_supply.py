"""消防供水专项：分离可见部位、核验问题和可采信的图像证据。"""
import re
from typing import NamedTuple

from backend.modules.inspection.image_evidence import review_box, same_subject, unique_owner


DAMAGE = "供水设施可见部件明显破损"
MODE = "消防泵控制柜处于手动状态"
FAULT = "消防泵控制柜显示故障"
VALVE = "消防供水控制阀开闭状态异常"
SEAL = "供水控制阀铅封或锁链异常"
MARK = "控制阀状态标牌缺损"
DIAL = "供水压力表表盘损坏"
MISSING_GAUGE = "消防泵取压口压力表缺失"
LEAK = "泵体或管路渗漏"
RUST = "泵体或管路明显锈蚀"
FLOW = "供水管道流向标识异常"
FLANGE = "法兰螺栓缺损"
SUPPORT = "管道支吊架损坏"
FLOOD = "泵房地面积水"
BLOCKED = "泵房通道受阻"


class Rule(NamedTuple):
    parts: tuple[str, ...]
    terms: tuple[str, ...]
    question: str
    defect: str
    normal: str
    category: str
    action: str
    capture: str


MECHANICAL = ("水泵", "管道", "控制阀", "法兰")
MECHANICAL_NAMES = ("泵", "管", "阀", "法兰")
SURFACE = "供水设施外观异常"
CONTROL = "供水控制阀状态异常"
INSTRUMENT = "压力监测装置异常"
CABINET = "水泵控制柜状态异常"
ROOM = "泵房环境异常"
VALVE_SHOT = "近拍控制阀的状态牌、阀位指示及固定处"
PIPE_SHOT = "拍清泵体、管道和连接处"
GAUGE_SHOT = "正对表盘拍清刻度、指针及下方取压连接"
CABINET_SHOT = "拍清泵柜面板上的开关指向和状态文字"
RULES = {
    VALVE: Rule(("控制阀",), ("阀",), "逐阀读取供水管网阀位，再核对同一阀的状态牌。没有标牌时不推断设计阀位。",
                "", "", CONTROL, "由维保人员核对该阀设计状态、实际阀位及挂牌。", VALVE_SHOT),
    SEAL: Rule(("控制阀",), ("铅封", "锁链", "封签", "锁具"), "查控制阀固定处铅封或锁链。仅完整看清固定处且两者均无，才能报未固定。普通扎带和挂牌不算铅封。",
               "断裂|破损|脱落|断开|损坏", "完好|完整|锁定|固定牢固", CONTROL, "由维保人员核对阀位后恢复固定措施。", VALVE_SHOT),
    MARK: Rule(("控制阀",), ("标牌", "挂牌", "标识", "标志", "常开", "常闭"), "检查阀门状态牌是否破损、脱落。读到常开或常闭仅证明有标识。",
               "破损|脱落|断裂|残缺", "标有|挂有|清晰|完整|可辨|可见", "阀门标识异常", "核对该阀用途和规定状态，修复状态标牌。", VALVE_SHOT),
    DAMAGE: Rule(MECHANICAL + ("控制柜",), MECHANICAL_NAMES + ("柜体",), "可见泵体、管道、阀件或柜体有无裂纹、断裂、破损？只写看清的部位。",
                 "破损|断裂|破洞|裂纹|破裂", "完好|完整", SURFACE, "由维保人员检查破损部位并修复。", PIPE_SHOT),
    RUST: Rule(MECHANICAL, MECHANICAL_NAMES, "查设备本身的明显锈斑、锈蚀，区分红漆、掉漆、污渍。",
               "锈斑|锈蚀|锈迹|腐蚀", "", SURFACE, "核实腐蚀程度并修复受损部位。", PIPE_SHOT),
    LEAK: Rule(MECHANICAL, MECHANICAL_NAMES + ("接头",), "查接头、泵体等处可定位的滴水、水流渗出。旧水印或单纯反光不算。",
               "滴水|渗水|漏水|渗漏|水滴渗出|水流渗出", "干燥", SURFACE, "核实漏点，安排维保并复查密封情况。", PIPE_SHOT),
    DIAL: Rule(("压力表",), ("表盘", "压力表", "表针"), "只查表盘、玻璃、指针明显损坏。反光或读不清不算损坏。没有设计值不判断压力高低。",
               "破裂|破碎|破损|断裂|脱落|碎裂", "完好|完整", INSTRUMENT, "安排检修或更换损坏的压力表并校验。", GAUGE_SHOT),
    MISSING_GAUGE: Rule(("取压口",), ("取压口", "压力表接口"), "仅核对确定为消防泵吸、出水管测压表位的取压口。须看全连接管和安装位，排除远置表、备用支口。",
                        "为空|空置|未装表|未安装压力表", "已装|已接|连接压力表", INSTRUMENT, "对照设计图核实表位并由维保人员补装、校验。", GAUGE_SHOT),
    FLOW: Rule(("管道",), ("箭头", "流向标", "水流方向"), "检查流向标识是否破损或与同一管段另一流向箭头相反，不推测实际流向。",
               "破损|脱落|残缺|相反|矛盾", "清晰|一致|完整|可辨", "管道标识异常", "核对设计流向并修复管道标识。", "拍清同一管段的流向箭头"),
    FLANGE: Rule(("法兰",), ("螺栓", "螺孔"), "查法兰螺栓断裂或贯通空孔，白色保护帽并非缺螺栓。看不全背侧不判整圈。",
                 "断裂|折断|脱落|空孔|螺孔为空", "完好|完整|在位", "管道连接异常", "由维保人员检查法兰连接及密封，修复缺损螺栓。", "近拍法兰两侧的螺栓和连接面"),
    SUPPORT: Rule(("支吊架",), ("支架", "吊架", "吊杆", "管卡"), "核对支吊架及固定点的断裂、脱落或明显变形。",
                  "断裂|脱落|弯曲变形|明显变形", "完好|完整|牢固", "管道支撑异常", "检查支吊架和固定点并安排修复。", "拍清支吊架与固定点"),
    MODE: Rule(("控制柜",), ("选择开关", "转换开关", "模式", "档位"), "读取选择开关实际指向或成对的手自动指示灯，不靠面板文字猜模式。排除检修。",
               "指向手动|处于手动", "指向自动|处于自动", CABINET, "由值守人员核对控制模式和工况，按要求恢复自动启泵。", CABINET_SHOT),
    FAULT: Rule(("控制柜",), ("面板", "屏幕", "控制柜", "泵柜"), "读取当前故障报警文字。面板按钮、历史记录和单个灯色不算。",
                "显示.{0,8}故障|提示.{0,8}故障", "显示正常|无故障", CABINET, "核对当前故障信息，安排维保排查。", CABINET_SHOT),
    FLOOD: Rule(("地面通道",), ("地面", "泵房"), "仅核实室内泵房的积水，写明连续水面边界或水淹部位。湿痕、青苔、阴影或反光不算。", "积水|水淹", "干燥", ROOM,
                "查明积水来源并检查排水设施。", "拍全泵房地面及排水区域"),
    BLOCKED: Rule(("地面通道",), ("通道", "操作空间"), "检查泵房通道或操作空间是否被具体物品占堵。", "占用|堵塞|阻挡|堵住", "畅通|无遮挡", ROOM,
                  "清除占用物，保持操作和通行空间。", "拍全水泵周围的通行区域"),
}

PARTS = tuple(dict.fromkeys(p for rule in RULES.values() for p in rule.parts))
INVENTORY = (
    "只定位消防供水现场画面实际可见的部位，不做异常判断。part只从以下名称选："
    + "、".join(PARTS) + "。控制阀和压力表各最多三处，其余类别各用一个框概括，禁止重复。控制阀框住阀体、操作端和相连挂牌。"
    "供水管道上的长柄蝶阀属于控制阀，框要包含手柄末端及相连管段。压力表的小旋塞不是主管控制阀；取压口仅指能明确看到的泵进出口测压安装位。"
    "仅看到消防泵电机、仪表或管道时禁止添加控制柜；只有看到带开关或面板的柜体才记控制柜。"
    "地面通道必须能看到可供行走的地面，画面边缘的一条窄缝不算。不要补全画面外或被遮挡部位。"
    "先区分室内泵房与露天设备。设备露天且同一平台可见屋面女儿墙和远处建筑才选roof；"
    "设备露天并与室外道路或绿地连续才选outdoor；窗外景物、光照、地面颜色均不够，不能确定选unknown。"
    '只返回JSON，坐标为原图千分制整数：{"site":"roof|outdoor|pump_room|unknown",'
    '"bbox_format":"norm1000","parts":[{"part":"部位","bbox":[100,200,300,400]}]}'
)


def supply_regions(data):
    rows = data.get("parts") if isinstance(data, dict) else None
    regions = []
    for row in (rows if isinstance(rows, list) else [])[:32]:
        if not isinstance(row, dict) or row.get("part") not in PARTS:
            continue
        box = review_box(row.get("bbox"), data.get("bbox_format"))
        if row["part"] == "地面通道" and box and (box[2]-box[0]) * (box[3]-box[1]) < .03:
            continue
        peers = [r["bbox"] for r in regions if r["part"] == row["part"]]
        if not box or len(peers) >= 3 or any(same_subject(box, b) and same_subject(b, box) for b in peers):
            continue
        regions.append({"part": row["part"], "bbox": box})
    return regions


def matches_supply(label, positive, fact):
    text = fact["text"]
    if label == FLOOD and positive and re.search("屋顶|屋面|露天|室外|青苔|苔藓|疑似|水渍|湿痕|反光|倒影不明", text):
        return False
    if label == DIAL and re.search("电压表|电流表|电气仪表|电表|电能表|安培表|伏特表", text):
        return False
    if label == BLOCKED:
        # 先规范同义词，再统一检查否定与前后矛盾。
        text = text.replace("通畅", "畅通")
        text = re.sub(r"(?:无|未见)(?:(?:物品|杂物)占堵|遮挡)(?=[，,。；;]|$)", "畅通", text)
        if re.search("不畅|未畅通|并非畅通|占堵|仍有阻碍", text):
            return False
    reading = fact["kind"] == "reading" and fact["readable"]
    absent = fact["kind"] == "absence" and fact["coverage_complete"]
    if positive and label == DAMAGE and re.search("漆皮|掉漆|涂层|油漆|锈蚀", text) and not re.search("裂纹|破洞|断裂|破裂", text):
        return False
    if positive and label == RUST and re.search("吊架|支架|螺栓|污垢|轻微|少量|局部锈迹", text):
        return False
    if (positive and label == RUST and re.search("红褐|红色|红漆|掉漆|褐色|漆面", text)
            and not re.search("起皮|剥落|起层|腐蚀坑|锈坑|锈层|锈片|穿孔|氧化层", text)):
        return False
    if (positive and label == RUST and re.search("多处|各处|多部位|多段|(?:管道|管路)[及和、]阀门", text)
            and not re.search("左|右|上部|下部|接缝|弯头|法兰", text)):
        return False
    if (positive and label == RUST and re.search("局部|部分区域|零星|点状", text)
            and not re.search("严重|明显|大面积|成片|穿孔", text)):
        return False
    if re.search("看不清|不清晰|遮挡|无法|推断|大概|模糊|疑似|不能|不确定|是否|可能|尚不明确", text):
        return False
    if label == VALVE:
        # 同一条定位读数中，挂牌要求与实际位置需同时可读。
        signs = set(re.findall("常[开闭]", text))
        poses = re.findall(r"(?:阀位指示器?|开度指示器?|位置指针|开关位置指示|指示窗|阀位指针|刻度盘指针)"
                           r"(?:显示|为|指向|位于|在|指示)?[：:‘’“”\s]*(全开|全闭|关闭|关位|开位|开启)", text)
        if not reading or len(signs) != 1 or len(set(poses)) != 1 or re.search("未|不|无|或|另一|相邻|分别|反光|手轮|手柄|把手", text):
            return False
        # “常开，阀位全开”可能只是照抄挂牌，须有独立可读的指示件。
        if not re.search("指针|指示窗|指示器|刻度盘", text) or not re.search("牌|标识|标志", text):
            return False
        return (("常开" in signs) != (poses[0] in {"全开", "开位", "开启"})) == positive
    if label in {MODE, FAULT}:
        if not reading or re.search("检修|试验|调试|停用|历史|按钮|菜单|按键|未显示|未指向", text):
            return False
        if label == MODE and positive and ("在用" not in text or "非在用" in text):
            return False
    if label == MISSING_GAUGE:
        if not re.search("进水|出水|吸水", text) or re.search("备用|远置|另接|未见|局部", text):
            return False
        if positive:
            return absent and bool(re.search(RULES[label].defect, text)) and not re.search("已接|已装|并非", text)
    if label == SEAL and absent:
        return positive and bool(re.search(r"(?:无|未设|未安装)铅封(?:及|或|、|和)锁链", text))
    if label == FLANGE and re.search("空孔|螺孔为空", text) and not absent:
        return False
    if label == FLOW and re.search("相反|矛盾", text) and not re.search("同一管段|同段", text):
        return False
    rule = RULES[label]
    # 限定否定范围，避免把“无明显裂纹或断裂”理解成断裂。
    bad = rf"(?:{rule.defect})"
    neg = rf"(?:未见|没有|未发现|未被|未发生|无|未)(?:明显|可见|任何)?{bad}(?:[或、及](?:明显)?{bad})*"
    denied = bool(re.search(neg, text))
    remaining = re.sub(neg, "", text)
    normal = bool(rule.normal and re.search(rule.normal, text) and not re.search(rf"(?:不|未|并非)(?:{rule.normal})", text))
    if label == FAULT and "无故障" in text:
        return (not positive and not re.search("未见无故障|非正常", text)
                and "故障" not in text.replace("无故障", ""))
    defect = bool(re.search(bad, remaining))
    if positive:
        return defect and not denied and not normal and not re.search("未|没有|无", text)
    return (normal or denied) and not defect


def grounded_supply(label, state, facts, regions):
    boxes = [r["bbox"] for r in regions if r["part"] in RULES[label].parts]
    if not boxes:
        return []
    hits = [o for o in facts if any(same_subject(o["bbox"], b) for b in boxes)]
    if label == DAMAGE:
        # 只有同一部件上的外观事实才能证明该部件破损；不能借相邻管道给柜体作证。
        def aligned(fact):
            parts = [part for part, pattern in (
                ("控制柜", "柜体|柜门|面板|控制柜"), ("管道", "管道|管路|管壁|管身"),
                ("水泵", "泵体|泵壳"), ("法兰", "法兰"), ("控制阀", "蝶阀|阀体|控制阀"))
                     if re.search(pattern, fact["text"])]
            return all(any(r["part"] == part and same_subject(fact["bbox"], r["bbox"])
                           for r in regions) for part in parts)
        hits = [o for o in hits if aligned(o)]
    if label in {VALVE, SEAL, MARK, DIAL, MODE, FAULT, MISSING_GAUGE}:
        linked = [(o, unique_owner(o["bbox"], boxes)) for o in hits]
        hits = [o for o, idx in linked if idx is not None]
        if state == "refuted" and len({idx for _, idx in linked if idx is not None}) != len(boxes):
            return []
    return hits
