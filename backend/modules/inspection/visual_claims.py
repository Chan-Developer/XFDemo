"""识别复核证据的语义方向。只验证模型引用的事实，不从关键词自行生成结论。"""
import re

from backend.modules.inspection.facility_checks import PIN, STATE_CUES, WIRING
from backend.modules.inspection.labels import OUTDOOR_ACCESS, OUTDOOR_BODY, OUTDOOR_DAMAGE
from backend.modules.inspection.water_supply import RULES as SUPPLY_RULES, matches_supply

INSTRUCTION = "室内消火栓箱操作说明缺失或不清晰"
PRESSURE = "灭火器压力指示异常"
PANEL = "报警设备面板明确显示停用"
SPRINKLER = "洒水喷头被涂覆或包裹"
COVER = "点型探测器防尘罩未摘除"
MOUNT = "吸顶型探测器脱离安装面"
SIGN = "室内消火栓箱门未清晰标注中文“消火栓”字样"
BLUR = "室内消火栓箱门标识模糊"
ACCESS = "室内消火栓箱体或箱门被物品遮挡"
BEND = "消防软管卷盘供水管道折弯严重"
CYLINDER = "灭火器瓶体明显破损或锈蚀"
PRESENCE_PARTS = {
    "室内消火栓无消防水枪": "水枪", "室内消火栓无消防水带": "水带",
    "室内消火栓消防接口缺失": "接口|栓口|出水口", "室内消火栓手轮缺失": "手轮",
    "室内消火栓无箱体": "箱体|箱壁|箱底", "室内消火栓箱门缺失": "箱门|门体|门板",
}
ABSENT = re.compile(r"缺失|为空|空置|未见|未配备|未放置|未安装|没有|未设置|无(?:消防)?(?:水带|水枪|接口|手轮|箱门|箱体)")
DOUBT = re.compile(r"无法(?:确认|判断|辨认|辨识|看清|确定)|不能确定|不清楚|是否|可能|疑似|难以|不确定|未能确认")
DAMAGE = ("破损|断裂|破洞|变形|锈蚀|锈斑|锈迹|腐蚀", "完整|完好|无锈蚀|无破损")
BLOCKED = ("阻挡|堵塞|遮挡|阻碍|圈占|取用受限", "畅通|无遮挡|无阻挡|无障碍|未被遮挡")
DIRECTIONS = {
    **STATE_CUES,
    "室内消火栓箱锈蚀": ("锈蚀|锈斑|锈迹|腐蚀", "无锈蚀|无锈迹|无锈斑"),
    "消防软管卷盘供水管道折弯严重": ("压扁|锐角折痕|死折|明显折痕|严重折弯|严重弯折|折瘪", "自然弯曲|平滑|圆弧|弧度自然|无折痕"),
    "室内消火栓栓口方向错误": ("朝左|朝右|向左|向右|平行于墙|平行于箱体背板",
                              "垂直于墙|垂直墙|朝正前方|垂直向外|垂直于箱体背板|朝向箱体正前方"),
    OUTDOOR_DAMAGE: DAMAGE,
    "灭火器瓶体明显破损或锈蚀": DAMAGE,
    "灭火器喷管或压把缺失损坏": ("缺失|断裂|破损|折断|脱落", "完整|完好|在位|无破损|无断裂"),
    OUTDOOR_ACCESS: BLOCKED,
    "灭火器被遮挡或取用受限": BLOCKED,
    ACCESS: BLOCKED,
    SIGN: ("缺失|脱落|模糊|未标注|未见", "清晰|可辨|可读|印有|标有|可见"),
    BLUR: ("模糊|脱落|褪色|无法辨认", "清晰|可辨|可读|完整"),
}
# 这三种检查只针对画面内能直接核验的局部，不要求拍全机房或建筑。
DETAIL_SCOPES = ({PANEL}, {SPRINKLER}, {COVER, MOUNT})

DIAL_PROMPT = (
    "只核对圆形压力表。从中心轴沿细指针到远端尖端，不读短粗配重。先写长端尖端在几点钟方位、相邻色带，"
    "再读尖端所指刻度区。看不清尖端就unknown，不要默认是绿色。red=指向红区，green=绿区，yellow=黄区。"
    '请只核对中心目标，不输出合规结论。只输出JSON：{"fact":"具体可见细节，40字以内","zone":"red|green|yellow|unknown"}'
)


def verifies_dial(detail, observation):
    """局部读数仅能核对已有事实；与整图不一致或处于色带边界则保留疑问。"""
    if not isinstance(detail, dict):
        return False
    fact, zone = detail.get("fact"), detail.get("zone")
    if not isinstance(fact, str) or not isinstance(zone, str):
        return False
    color = {"green": "绿", "red": "红", "yellow": "黄"}.get(zone)
    if not color or DOUBT.search(fact) or re.search(r"交界|边界|模糊|反光|不清|未指向|不在", fact):
        return False
    return bool("指针" in fact and color in fact and re.search(color + "色?(区|带|范围)", observation))


def _normalise_negations(text):
    # 否定的作用域限定在同一分句，不能把“前段无障碍，后段堵塞”判为正常。
    obstacle = r"(?:车辆|箱柜|杂物|固定障碍物|障碍物|物品|其他物品|任何物品)"
    text = re.sub(rf"(?:没有|无|未见|未被){obstacle}(?:[、或及]{obstacle})*(?:遮挡|阻挡)", "无遮挡", text)
    text = re.sub(r"(?:未见|没有|无)(?:明显|可见)?(?:障碍物|杂物)(?:或堆放物)?", "无障碍", text)
    text = re.sub(r"(?:未见|没有|无)(?:明显)?(?:覆盖物或)?(?:防尘罩|保护罩|防护罩)", "无防尘罩", text)
    text = re.sub(r"(?:未见|无)(?:明显)?松动或脱离", "未见脱离", text)
    text = re.sub(r"(?:未见|无|没有)(?:明显|任何)?遮挡物?", "无遮挡", text)
    return re.sub(r"(?:未被|未见|没有|未发现|无|未)(?:明显|可见)?(?:涂覆或包裹|包裹或涂覆|覆盖物|涂料附着)", "未涂覆", text)


def cylinder_defects(text):
    return {key for key, pattern in (("rust", "锈蚀|锈迹|锈斑|腐蚀"), ("dent", "变形|凹陷"),
                                     ("fracture", "破洞|裂纹|断裂|裂口"), ("damage", "破损"))
            if re.search(pattern, text)}


def opposes_claim(label, state, previous, current):
    """否定破损足以反驳同一处破损，但不足以排除该处锈蚀。"""
    opposite = "refuted" if state == "supported" else "supported"
    if matches_claim(label, opposite, previous):
        return True
    if label != CYLINDER or state != "supported":
        return False
    for defect in ("破损|破洞|裂纹|裂口|断裂|变形|凹陷", "锈蚀|锈迹|锈斑|腐蚀"):
        if re.search(defect, current["text"]) and re.search(
            rf"(?:未见|没有|未发现|无)(?:明显|可见|任何)?(?:{defect})", previous["text"]
        ):
            return True
    return False


def _outdoor_body(positive, observation):
    # “栓体周围未见障碍物”和“未见栓体标识”都不表示栓体缺失。
    text = observation["text"]
    body = r"(?:室外消火栓(?:本体|栓体)?|消火栓本体|栓体)"
    absent = re.search(rf"{body}(?:已|明显)?(?:缺失|缺少|不在位|被拆除)"
                       rf"|(?:未见|没有|未安装|未设置)(?:任何)?{body}(?=[，,。；;]|$)", text)
    if positive:
        return bool(observation["kind"] == "absence" and observation["coverage_complete"] and absent)
    if absent or observation["kind"] != "visual":
        return False
    return any(
        not re.search(r"未见|未发现|没有|看不到|不可见|并非|未能|不在位|示意图|图案", part)
        and re.search(rf"{body}(?:清晰|完整|明确)?(?:可见|在位|立于|矗立|位于)"
                      rf"|(?<![不未])可见(?:一[个具座只])?(?:红色)?(?:立柱式|立式)?{body}$", part)
        for part in re.split(r"[，,。；;]", text)
    )


def matches_claim(label, state, observation):
    text = observation["text"]
    positive = state == "supported"
    if DOUBT.search(text):
        return False
    if label == OUTDOOR_BODY:
        return _outdoor_body(positive, observation)
    if label == OUTDOOR_ACCESS:
        # “未见明显障碍物阻挡接近路径”中的“阻挡”也在否定范围内。
        text = re.sub(r"(?:未见|没有|无)(?:明显|可见)?障碍物(?:阻挡|阻碍|堵塞)", "无障碍", text)
        if not positive and not re.search(r"路径|通道|取用|操作|接近|周围|周边|前方|四周", text):
            return False
    if label in SUPPLY_RULES:
        return matches_supply(label, positive, observation)
    if label == PIN:
        if re.search(r"遮挡|模糊|看不清|未拍|不可见|无法辨|未见缺失|无缺失", text.replace("无遮挡", "")):
            return False
        if positive:
            return bool(observation["kind"] == "absence" and observation["coverage_complete"]
                        and re.search(r"(?:销孔|插孔|销位).{0,6}(?:为空|空置|空孔|未插销)", text)
                        and not re.search(r"非空|并非|不是|在位|已插|插有", text))
        return bool(observation["kind"] == "visual"
                    and re.search(r"保险(?:销|栓)(?:清晰|完整|已)?(?:在位|穿过|插入|插在|可见)", text)
                    and not re.search(r"缺失|未插|未见|未装|并非|没有|未穿", text))
    if label == WIRING:
        if observation["kind"] != "visual" or not re.search(r"进线口|出线口|接线处|接线端|连接处", text):
            return False
        if re.search(r"附近|旁边|无关|无法|仅见|疑似|看不清|不清晰", text):
            return False
        if re.search(r"(?:没有|未见|未发现|并非|无|未|不)(?:明显|任何)?(?:导线|电线|线缆)?(?:中断|脱出|裸露|外露|露出|未穿管)", text) and positive:
            return False
        visible = re.sub(r"(?:无|未见|没有|未)(?:明显|任何)?(?:导线|电线)?(?:裸露|外露|露出)", "", text)
        if positive != bool(re.search(r"裸露|外露|露出", visible)):
            return False
    if positive and label == "水泵接合器操作区域被遮挡":
        # 判断物体是否挡住操作面，而非照片中是否同时出现绿植和设备。
        if not re.search(r"(?:手轮|接口|操作面|操作区域|操作区|操作空间|取用路径)[^，。；]{0,12}(?:被.{0,6}挡|受阻|堵塞|无法)"
                         r"|(?:阻挡|挡住|遮挡|堵塞|占用)(?:了|住)?(?:接合器)?(?:操作|接口|手轮|取用)"
                         r"|无法(?:接近|连接|转动|操作)", text):
            return False
    if positive and label == OUTDOOR_DAMAGE and re.search("锈|腐蚀", text):
        if not re.search("锈蚀穿孔|成片|大面积|深度腐蚀|起层|起皮脱落|明显凹坑|断裂|破洞|裂口", text):
            return False
    if label == "疏散通道被占用堵塞" and not positive:
        if re.search(r"闭合|关着|关闭", text) and re.search(r"门后|门前后|门内外|两侧均", text):
            return False
        if re.search(r"通道尽头|局部|仅门前", text) and not re.search(r"沿途|全段|整段|全程", text):
            return False
    if label in ("报警管路阀门关闭", "进出口控制阀关闭"):
        if not re.search(r"开度指示|位置指针|阀位指示|开关指示|位置指示|开关位置标识", text):
            return False
    if label == PRESSURE:
        # 必须实际看清指针所指区间，只列举表盘颜色没有判别力。
        if re.search(r"交界|边界|模糊|反光|跨区|不在|未指向|并非|不清晰|看不清", text):
            return False
        zones = re.findall(r"(?:指针|针尖|尖端)[^。；]{0,20}?(?:指向|指在|位于|处于|落在|在|指示)(?:表盘的?)?([红黄绿])色?(?:区|范围|带)", text)
        return len(set(zones)) == 1 and (zones[0] in "红黄") == positive
    if label == PANEL and re.search(r"(停用|禁用).{0,3}(按键|按钮|菜单|选项)|模糊|不清晰|反光", text):
        return False
    if label == COVER:
        if positive and not re.search(r"进烟孔|进烟口|格栅|施工|独立|塑料罩", text):
            return False
        if not positive and (re.search(r"未见.{0,6}(摘除|拆除)|未取下|未摘除|未拆除|仍覆盖", text)
                             or not re.search(r"格栅|进烟孔|进烟口|通气孔|已拆除|已摘除|裸露|已取下", text)):
            return False
    if label == MOUNT and not positive:
        # 正面仰拍只能看到壳体，不能由“安装在天花板上”直接推出底座无间隙。
        if not re.search(r"侧面|侧边|侧缘|接触面|接触处|边缘|接缝|底边|无间隙|紧密接触", text):
            return False
    if label == SPRINKLER and not positive:
        if re.search(r"部分|仅见|涂层状|轮廓|看不清", text) or not re.search(r"感温元件|玻璃球|热敏元件", text):
            return False
    if label == "水泵接合器现场标志缺失" and not positive:
        return bool(re.search(r"供水|喷淋|喷水|消火栓|系统", text) and re.search(r"标有|写有|字样|标明|标注", text)
                    and not re.search(r"无标牌|未挂|未设|未见|仅有铭牌", text)
                    and observation["kind"] == "reading" and observation["readable"])
    if label == "防火门门扇或门框可见破损" and positive:
        # 纸张、门旁墙体的破损不能借用同一句里的“门扇”作证据。
        return any(re.search(r"(?:门框|门扇)[^，。；]{0,10}(?:破损|破洞|断裂)", part)
                   and not re.search(r"纸张|墙体|墙面|标签|漆层|贴纸|无|未见|没有", part)
                   for part in re.split(r"[，。；]", text))
    if label == ACCESS and positive and re.search(r"贴纸|纸张|胶带|污渍", text) and not re.search(r"无法开启|阻挡开门|阻碍取用", text):
        return False
    if label in (SIGN, BLUR) and not positive and not re.search(r"消火栓|中文", text):
        return False
    if label == "室内消火栓箱锈蚀" and not positive:
        text = re.sub(r"(?:未见|未发现|没有|无)(?:明显|可见|任何)?(?:锈蚀|锈斑|锈迹|腐蚀)", "无锈蚀", text)
    if label == "灭火器被遮挡或取用受限" and not positive:
        # 仅见瓶体或表盘不能说明周围取用空间畅通。
        if not re.search(r"通道|路径|空间|周围|周边|前方|正前|四周|入口", text):
            return False
    if label == BEND:
        text = re.sub(r"(?:无|未见|未发现|没有)(?:明显)?(?:压扁|折瘪)(?:或|及|、)(?:死折|折痕)", "无折痕", text)
    if DIRECTIONS.get(label) == DAMAGE and not positive:
        text = re.sub(r"(?:未见|未发现|没有|无)(?:明显|可见)?破损(?:或|及|、)锈蚀", "无破损无锈蚀", text)
    if label not in DIRECTIONS:
        if "缺失" in label or "无消防" in label or "无箱体" in label:
            if label in PRESENCE_PARTS:
                # “未见杂物，水枪在位”不能由前一分句推导出缺水枪。
                parts = [s for s in re.split(r"[，,。；;]", text) if re.search(PRESENCE_PARTS[label], s)]
                if positive:
                    return observation["kind"] == "absence" and any(
                        ABSENT.search(s) and not re.search(r"(未见|未发现|无|未)(明显)?缺失|未见.*杂物", s)
                        for s in parts)
                if any(re.search(r"未缺失|未见缺失|无缺失", s) for s in parts) and not re.search(
                        r"支架|挂架|卡扣|不可见|看不清|未拍到|存放区", text):
                    return observation["kind"] == "visual" and not ABSENT.search(
                        re.sub(r"(?:未见|未发现|无|未)缺失", "", text))
            if positive:
                return bool(ABSENT.search(text)) and not re.search(r"无缺失|未见缺失|未发现缺失", text)
            if observation["kind"] == "absence" or ABSENT.search(re.sub(r"未见缺失|未缺失|无缺失|未发现缺失", "", text)):
                return False
            if re.search(r"不可见|看不到|未拍到|不在位|仅见支架|未装|未放|无从|不在画面", text):
                return False
            if label in ("室内消火栓无消防水带", "室内消火栓无消防水枪"):
                target = "水带" if label.endswith("水带") else "水枪"
                if not re.search(target + r"(?!的?(?:支架|固定架|挂架|接头|卡扣|存放|安装位|托架|架|接口|收纳))", text):
                    return False
                # 兼容“有…水枪”“盘卷的…水带”的前置描述，不能把支架或接头当本体。
                if (observation["kind"] == "visual" and not re.search(r"仅有|并非|不是|不含|无(?:完整|实际)|字样|图示|图案|尚未|不再|未装", text)
                        and re.search(rf"(?:有|装有|盘卷|悬挂|折叠|挂放|盘绕)(?:的)?(?:[灰白黑银浅深米]+色)?(?:织物)?"
                                      rf"(?:消防)?{target}(?:本体)?(?:[，,。；;]|$)", text)):
                    return True
                if re.search(target + r"(?:为[^，。；]{1,12}，)?(?:呈)?(?:折叠|盘卷|盘绕|成卷|悬挂|垂挂|竖放|挂放|固定于|固定在|位于箱)", text):
                    return True
            if label == "室内消火栓箱门缺失" and re.search(r"(?:箱门|门体|门板)(?:已经|已|呈|处于|部分)?(?:打开|开启|敞开|关闭|闭合)", text):
                return True
            if label == "室内消火栓消防接口缺失":
                if re.search(r"水带接头|水带接口|接口位置|接口安装位|接口支架", text):
                    return False
                if re.search(r"(?:消防接口|栓口)位于(?:箱体|栓体|阀体)", text):
                    return True
            return bool(re.search(r"可见|在位|配有|安装|放置|完好|完整|挂有|存放着|配备|清晰|未见缺失", text))
        return True
    abnormal, normal = DIRECTIONS[label]
    text = _normalise_negations(text)
    # 消去“无破损或裂纹”等已否定的异常，再检查余下文字是否和结论冲突。
    negated = rf"(?:未见|没有|未发现|未被|未发生|无|未)(?:明显|可见|任何)?(?:{abnormal})(?:[或、及](?:{abnormal}))*"
    if positive:
        return bool(re.search(abnormal, text) and not re.search(normal, text)
                    and not re.search(negated, text))
    if re.search(rf"(?:不|未|并非|没有|难以|无法)(?:完全|明显|清晰)?(?:{normal})", text):
        return False
    remainder = re.sub(negated, "", text)
    return bool(re.search(normal, text) and not re.search(abnormal, re.sub(normal, "", remainder)))
