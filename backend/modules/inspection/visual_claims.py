"""识别复核证据的语义方向。只验证模型引用的事实，不从关键词自行生成结论。"""
import re

from backend.modules.inspection.facility_checks import PIN, SEQUENCER, STATE_CUES, WIRING
from backend.modules.inspection.labels import OUTDOOR_ACCESS, OUTDOOR_BODY, OUTDOOR_BURIED, OUTDOOR_DAMAGE, OUTDOOR_MARK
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
SITE_SIGN = "水泵接合器现场标志缺失"
HOSE = "室内消火栓无消防水带"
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
    # “完整可见”只描述取景范围，不代表没有损伤或锈蚀。
    OUTDOOR_DAMAGE: (DAMAGE[0], "完好|无锈蚀|无破损"),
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
    text = re.sub(r"(?:未见|没有|无)(?:明显)?(?:覆盖物或)?(?:独立|额外|外加)?的?(?:施工)?(?:防尘罩|保护罩|防护罩)", "无防尘罩", text)
    text = re.sub(r"(?:未见|无)(?:明显)?松动或脱离", "未见脱离", text)
    text = re.sub(r"(?:未见|无|没有)(?:明显|任何)?遮挡物?", "无遮挡", text)
    return re.sub(r"(?:未被|未见|没有|未发现|无|未)(?:明显|可见)?(?:涂覆或包裹|包裹或涂覆|覆盖物|涂料附着)", "未涂覆", text)


def cylinder_defects(text):
    return {key for key, pattern in (("rust", "锈蚀|锈迹|锈斑|腐蚀"), ("dent", "变形|凹陷"),
                                     ("fracture", "破洞|裂纹|断裂|裂口"), ("damage", "破损"))
            if re.search(pattern, text)}


def shared_cylinder_detail(first, second):
    """长描述只保留两次同部位、同形态的明确事实，不转述单次附加猜测。"""
    def details(text):
        locations = set(re.findall(r"顶部|上部|中部|下部|底部", text))
        if len(locations) > 1 or re.search(
            r"未|无|没有|不|或|疑似|可能|非|阴影|反光|喷管|压把|软管|支架|贴纸|标签|背景|另一", text
        ):
            return set()
        location = next(iter(locations), "")
        return {(location, term) for term in ("凹陷", "破洞", "裂纹", "裂口", "断裂", "锈斑", "锈蚀")
                if term in text}

    if first["kind"] != "visual" or second["kind"] != "visual":
        return None
    shared = details(first["text"]) & details(second["text"])
    if not shared:
        return None
    location, term = sorted(shared)[0]
    x,y,r,b = first["bbox"]
    u,v,s,t = second["bbox"]
    intersection = max(0, min(r,s)-max(x,u)) * max(0, min(b,t)-max(y,v))
    areas = ((r-x)*(b-y), (s-u)*(t-v))
    # 未指明部位时需两框基本重合。特写嵌入全图时只接受明确对齐的同一端。
    if intersection >= (.55 if location else .8) * max(areas):
        return f"瓶体{location or '表面'}可见{term}"
    if location in ("底部", "顶部") and intersection >= .9 * min(areas) and min(areas) >= .25 * max(areas):
        offset = abs(b-t) if location == "底部" else abs(y-v)
        if offset <= .1 * max(b-y, t-v):
            return f"瓶体{location}可见{term}"
    return None


def missing_sign_fields(observation):
    """已读完整牌面时，缺项不是没挂牌，也不能把“未标明”当“标明”处理。"""
    if (observation.get("kind") != "reading" or observation.get("readable") is not True
            or observation.get("coverage_complete") is not True):
        return ()
    hit = re.fullmatch(r"(?:现场)?标志牌?(?:全幅可读[，,])?(?:未标明|未标注|未注明)"
                       r"((?:供水系统|供水范围|额定压力)(?:[、及和](?:供水系统|供水范围|额定压力)){0,2})[。.]?",
                       observation["text"])
    return tuple(dict.fromkeys(re.split("[、及和]", hit[1]))) if hit else ()


def readable_supply_plate(observation):
    """写有供水信息的挂牌须先核对用途。它能质疑缺失，不能单独证明现场标志合格。"""
    text = observation["text"]
    return (observation["kind"] == "reading" and observation.get("readable") is True
            and re.search(r"挂牌|铭牌|标志|标识牌|标牌", text)
            and re.search(r"供水|喷淋|喷水|消火栓|服务区域", text)
            and not re.search(r"模糊|不清|不可辨|未标注|无法辨认", text))


def opposes_claim(label, state, previous, current):
    """否定破损足以反驳同一处破损，但不足以排除该处锈蚀。"""
    if label == CYLINDER:
        # “喷管连接于瓶体，压把完整”的完整性不能归到瓶体。独立的反证仍须保留。
        text = re.sub(r"(?:连接|固定|安装)(?:于|在|至)(?:灭火器)?(?:瓶体|筒体)(?:上)?(?=[，,。；;]|$)", "", previous["text"])
        if not re.search("瓶体|筒体", text):
            return False
    opposite = "refuted" if state == "supported" else "supported"
    if matches_claim(label, opposite, previous):
        return True
    if label not in (CYLINDER, OUTDOOR_DAMAGE) or state != "supported":
        return False
    extent = "明显|可见|任何"
    if label == OUTDOOR_DAMAGE and "大面积" in current["text"]:
        extent += "|大面积"
    for defect in ("破损|破洞|裂纹|裂口|断裂|变形|凹陷", "锈蚀|锈迹|锈斑|腐蚀"):
        if re.search(defect, current["text"]) and re.search(
            rf"(?:未见|没有|未发现|无)(?:{extent})?(?:{defect})", previous["text"]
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
    # 允许栓体与接口并列作宾语，不能把“可见栓体标牌/安装位”截成“可见栓体”。
    visible = (rf"(?<![不未])可见(?:一[个具座只])?(?:完整的?)?(?:红色)?(?:立柱式|立式)?{body}"
               r"(?:(?:及|和|与|、)(?:两侧)?(?:消防接口|接口|出水口|出水端)(?:结构)?)?$")
    if re.search(r"示意图|图案|海报|标牌上|标识牌上|图示|广告|图标|图纸|印有|应当可见", text):
        return False
    return any(
        not re.search(r"未见|未发现|没有|看不到|不可见|并非|未能|不在位|不是|未必|仅当|应可见", part)
        and re.search(rf"{body}(?:主体)?(?:清晰|完整|明确)?(?:可见|在位|立于|矗立|位于)"
                      rf"|{visible}", part)
        for part in re.split(r"[，,。；;]", text)
    )


def _extinguisher_count(positive, observation):
    """单具特写不能排除配置点缺量，按同一配置点的实读数字核对。"""
    text = observation["text"]
    if not (re.search(r"配置点全景|配置点完整可见|配置区域全部可见", text)
            and re.search(r"配置牌|配置清单|配置标牌", text)):
        return False
    if re.search(r"仅见|局部|遮挡|未拍全|不清|看不|估计|至少|另一", text.replace("无遮挡", "")):
        return False
    required = re.findall(r"应配(?:置)?[：: ]*([1-9]\d?)具", text)
    actual = re.findall(r"(?:实有|实配|实际可见|实际放置)[：: ]*(\d{1,2})具", text)
    if len(required) != 1 or len(actual) != 1:
        return False
    shortage = int(required[0]) - int(actual[0])
    if positive:
        return (shortage > 0 and observation["kind"] == "absence" and observation.get("coverage_complete")
                and not re.search("无缺失|未见缺失|未缺|不少于", text))
    return (shortage <= 0 and observation["kind"] == "reading" and observation.get("readable")
            and not re.search("缺失|少于|不足", text))


def empty_hose_area(observation):
    """整句描述储带空间的空置，不把空挂钩、支架或接口等同于没有水带。"""
    return (observation.get("kind") == "absence" and observation.get("coverage_complete") is True
            and re.fullmatch(r"(?:箱内|柜内|箱体内)?(?:储带区|(?:消防)?水带(?:存放|储存)区)(?:域)?"
                             r"(?:完整|全部)可见[，,]?(?:且)?(?:内部|区内|其中)?"
                             r"(?:为空|空置|(?:无|未见|没有)(?:宽扁)?织物(?:消防)?水带)[。.]?",
                             observation["text"]) is not None)


def sign_reading(fact):
    """有原文、可读标记和位置的读数不依赖“印有/标有”等动词。"""
    text = re.sub(r"(?:未见|没有|无)(?:明显)?(?:模糊|脱落|褪色|遮挡)", "", fact["text"])
    return (fact.get("kind") == "reading" and fact.get("readable") is True
            and re.search(r"消火栓(?!箱|门|系统)", text) is not None
            and not DOUBT.search(text)
            and not re.search(r"未|不|并非|仅|无|没|缺|模糊|难辨|反光|遮挡|褪色|脱落|示例|应写|相邻|旁边|墙上|铭牌|说明书", text))


def matches_claim(label, state, observation, *, identified_sign=False):
    text = observation["text"]
    positive = state == "supported"
    if DOUBT.search(text):
        return False
    if label == HOSE and empty_hose_area(observation):
        return positive
    if label == OUTDOOR_BODY:
        return _outdoor_body(positive, observation)
    if label == OUTDOOR_BURIED:
        if observation["kind"] != "visual" or re.search("遮挡|仅见|未拍|看不|模糊|部分可见", text):
            return False
        buried = re.search(r"埋住|被埋|埋至|埋没|掩埋|埋压|埋入", text)
        if positive:
            return bool(buried and re.search("铺砖|铺装|混凝土|泥土|土层|地砖|路面|水泥", text)
                        and re.search("出水口|接口|仅露出栓帽", text)
                        and not re.search("未|没有|并非|无埋|草木|杂草|绿植|完整露出", text))
        return bool(re.search("底座|底部|基座", text) and re.search("地面|路面|铺装", text)
                    and re.search("完整露出|全部露出|完整可见|高于地面", text)
                    and not buried and not re.search("不完整|未完整|不可见", text))
    if label == SEQUENCER:
        if re.search("单扇|未拍|遮挡|不完整|不可见|看不清|内置|暗装|并非|无法", text.replace("无遮挡", "")):
            return False
        if positive:
            return bool(observation["kind"] == "absence" and observation["coverage_complete"]
                        and re.search("上框|门楣|顶部横框", text) and "搭接" in text
                        and (re.search("完整(?:清晰)?可见|全部可见|全段可见", text)
                             or (re.search("上框全段平整|上框全段清晰", text)
                                 and re.search("搭接处清晰可见|搭接处可见", text)))
                        and re.search("顺序器安装位(?:置)?(?:确实)?(?:为空|空置)|顺序器缺失", text)
                        and not re.search("未见缺失|无缺失|在位|未缺失|未见顺序器缺失", text))
        arm = ("摆臂" in text and re.search("在位|完整|安装牢固|可见顺序器摆臂及固定端", text))
        # 独立短臂需明确属于顺序器，不能把任意闭门器连杆认成顺序器。
        short_arm = ("顺序器" in text and "上框全段可见" in text and "搭接" in text
                     and re.search(r"独立伸出的(?:黑色|银色)?金属短臂及固定座", text))
        return (observation["kind"] == "visual" and bool(arm or short_arm) and bool(re.search("固定端|固定座", text))
                and not re.search(r"缺失|不在位|未见|未安装|脱落|断裂|损坏|不可见|不牢固|为空|空置"
                                  r"|无(?:独立)?(?:顺序器|摆臂|固定座|固定端)", text))
    if label == OUTDOOR_MARK:
        if positive:
            return bool(observation["kind"] == "absence" and observation.get("coverage_complete")
                        and re.search("标识安装位|标识区域|安装区域|周边|四周|全景", text)
                        and re.search("未见|未设置|缺失|空置", text)
                        and not re.search("局部|未拍|不全|不完整|不可见|未见缺失|无缺失|无异常|清晰可读", text))
        return bool(observation["kind"] == "reading" and observation.get("readable")
                    and re.search("清晰|可辨|可读|标有|写有", text)
                    and not re.search("不清晰|不可|未见|缺失|模糊|未拍", text))
    if label == "灭火器缺失或数量不足":
        return _extinguisher_count(positive, observation)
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
                        and re.search(r"(?:销孔|插孔|销位).{0,6}(?:为空|空置|空孔|未插销)"
                                      r"|销孔.{0,24}(?:孔内为空|无保险销穿入|确认为空孔)", text)
                        and not re.search(r"非空|并非|不是|在位|已插|插有|铆钉|减重孔|装饰孔", text))
        return bool(observation["kind"] == "visual"
                    and re.search(r"保险(?:销|栓)(?:清晰|完整|已)?(?:在位|穿过|穿入|插入|插在|可见)", text)
                    and not re.search(r"缺失|未插|未见|未装|并非|没有|未穿|无保险|未发现|未能|空孔|孔内为空|未到位|不明|不清", text))
    if label == WIRING:
        if observation["kind"] != "visual" or not re.search(r"进线口|出线口|接线处|接线端|连接处", text):
            return False
        # 兼容“导线暴露、未见保护管覆盖”的现场表述，仍要求接线归属与两项独立事实。
        text = text.replace("暴露", "外露")
        text = re.sub(r"(?:未见|没有)保护管(?:或线槽)?(?:覆盖|包覆)", "无保护管", text)
        # 省略“覆盖”时，只接受独立分句和明确外露的导线，不能截断“未见保护管中断”。
        if re.search(r"(?:导线|电线|线缆)(?:直接|明显|部分)?(?:裸露|外露|露出)", text):
            text = re.sub(r"(?:未见|没有)保护管(?:或线槽)?(?=[，,。；;]|$)", "无保护管", text)
        # “管口至进线口的一段导线未被管槽保护”和“未穿管”是同一事实。
        # 仍须在本条观察中核对导线外露、接线位置和否定范围。
        text = re.sub(r"未(?:被|受)(?:管槽|线管|线槽|保护管)(?:的)?(?:保护|包覆)", "未穿管", text)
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
    if label == OUTDOOR_DAMAGE:
        if positive and re.search(r"(?:未见|没有|未发现|无)大面积(?:锈蚀|锈斑|腐蚀)", text):
            return False
        if (positive and re.search("锈|腐蚀", text)
                and not re.search("锈蚀穿孔|成片|大面积|深度腐蚀|起层|起皮脱落|明显凹坑|断裂|破洞|裂口", text)):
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
        # 进烟孔和格栅本身属于机壳。不能以复述隐患名称代替外加罩体的证据。
        if positive:
            if not re.search(r"(?:独立|额外|外加|施工|塑料|透明|[红黄蓝橙]色)的?(?:塑料)?(?:防尘|防护|保护)?罩|罩体边缘|罩沿", text):
                return False
            if re.search(r"(?:格栅|进烟孔|进烟口|通气孔)(?:完整|清晰)?(?:外露|暴露|敞开|无遮挡)|未被(?:遮挡|覆盖)", text):
                return False
        if not positive and (re.search(r"未见.{0,6}(摘除|拆除)|未取下|未摘除|未拆除|仍覆盖", text)
                             or not re.search(r"格栅|进烟孔|进烟口|通气孔|已拆除|已摘除|裸露|已取下", text)):
            return False
    if label == MOUNT:
        # 正面仰拍只能看到壳体，不能由“安装在天花板上”直接推出底座无间隙。
        if not positive and not re.search(r"侧面|侧边|侧缘|接触面|接触处|边缘|接缝|底边|无间隙|紧密接触", text):
            return False
        # “无间隙或悬挂”的否定覆盖并列项，不延伸到下一分句。
        text = re.sub(r"(?:无|未见|没有|未发现)(?:可见|明显)?间隙(?:或|及|、)(?:悬挂|悬空|悬垂|脱离)"
                      r"(?=[，,。；;]|$)", "无间隙", text)
    if label == SPRINKLER:
        # “无涂料或包覆物”中的包覆物也是否定，不能误作异常或抹掉后续相反事实。
        text = re.sub(r"(?:未见|无|未发现|没有)(?:明显)?(?:附着的?)?涂料[或、及]包覆物(?=[，,。；;]|$)", "未涂覆", text)
        if not positive and (re.search(r"部分|仅见|涂层状|轮廓|看不清|未拍到|不可见|看不到|不清晰|被遮挡", text)
                             or not re.search(r"感温元件|玻璃球|热敏元件", text)):
            return False
    if label == SITE_SIGN:
        if positive:
            # 只消去标志的安装方式，不能把“未见悬挂标志但地面有立牌”归为缺失。
            if (re.search(r"(?:安装|设置)区域(?:完整|全部)可见且为空", text)
                    and not re.search("但|另有|仍有|可见.{0,5}(?:标牌|标志|立牌)",text)):
                text = re.sub(r"未见(?:悬挂式?或固定式?|固定式?或悬挂式?)(?=现场标志牌)", "未见", text)
            # 仅看到设备局部或没读出文字，不能据此推断未设置标志。
            return bool(observation["kind"] == "absence" and observation.get("coverage_complete")
                        and re.search(r"周围|周边|附近|四周|全景|设置区域|安装区域", text)
                        and not re.search(r"仅见|仅有|模糊|不清|遮挡严重|被遮挡|不可辨|未拍全|局部"
                                          r"|(?:未见|没有|无).{0,10}(?:缺失|异常|未设)|(?:标志|标识|标牌)牌?(?:清晰)?可见", text)
                        and re.search(r"(?:未见|未设(?:置)?|没有|无)(?:任何|相应的?)?(?:现场|供水|消防)?(?:标志|标识|标牌)"
                                      r"|(?:标志牌?|标识牌?|标牌)(?:设置区域|安装区域)?(?:为空|缺失|未设)", text))
        return bool(re.search(r"供水|喷淋|喷水|消火栓|系统", text) and re.search(r"标有|写有|字样|标明|标注", text)
                    and not re.search(r"无标牌|未挂|未设|未见|仅有铭牌|[未无不](?:标明|标有|注明|标注|写有)|不清|模糊|不可辨", text)
                    and observation["kind"] == "reading" and observation["readable"])
    if label == "防火门闭门器可见破损" and not positive:
        # 本体完整不能排除连杆悬空。连杆自身必须被明确核验。
        if (observation.get("kind") != "visual" or not re.search(r"连杆|折臂|连接臂", text)
                or re.search(r"仅见本体|只见本体|端点未|末端未|未见连杆|无法确认|一端不明", text)
                or not (observation.get("coverage_complete") is True or re.search(
                    r"连接端|两端|固定端|(?:连杆|折臂|连接臂)(?:均|连接)?(?:完好|完整|牢固)", text))
                or re.search(r"悬空|垂下|脱开|未接|不可见|出画|被遮挡|不完整|连接不明", text)):
            return False
    if label == "防火门门扇或门框可见破损" and positive:
        # 纸张、门旁墙体的破损不能借用同一句里的“门扇”作证据。
        return any(re.search(r"(?:门框|门扇)[^，。；]{0,10}(?:破损|破洞|断裂)", part)
                   and not re.search(r"纸张|墙体|墙面|标签|漆层|贴纸|漆面|痕迹|迹象|无|未见|没有", part)
                   for part in re.split(r"[，。；]", text))
    if label == ACCESS and positive and re.search(r"贴纸|纸张|胶带|污渍", text) and not re.search(r"无法开启|阻挡开门|阻碍取用", text):
        return False
    if label == SIGN and not positive:
        return sign_reading(observation)
    if label == BLUR and not positive and not identified_sign and not re.search(r"消火栓|中文", text):
        return False
    if label == "室内消火栓箱锈蚀" and not positive:
        text = re.sub(r"(?:未见|未发现|没有|无)(?:明显|可见|任何)?(?:锈蚀|锈斑|锈迹|腐蚀)", "无锈蚀", text)
    if label == "灭火器被遮挡或取用受限" and not positive:
        # 仅见瓶体或表盘不能说明周围取用空间畅通。
        if not re.search(r"通道|路径|空间|周围|周边|前方|正前|四周|入口", text):
            return False
    if label == BEND:
        text = re.sub(r"(?:无|未见|未发现|没有)(?:明显)?(?:压扁|折瘪)(?:或|及|、)(?:死折|折痕)", "无折痕", text)
    if label in (CYLINDER, OUTDOOR_DAMAGE) and not positive:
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
    if label == "室内消火栓栓口方向错误":
        # 轴线朝右与栓口位于箱体右侧不同。保留同句中其它矛盾方向。
        if re.fullmatch(r"(?:[左右]侧)?(?:消火栓)?栓口轴线垂直(?:于背板)?向外(?:突出)?"
                        r"(?:[，,](?:方向正确|(?:非|未)朝左(?:或朝)?右))?[。.]?", text) and (
                "于背板" in text or "非朝左" in text):
            return (not positive and observation.get("kind") == "visual"
                    and observation.get("readable") is True and observation.get("coverage_complete") is True)
        side = re.fullmatch(r"(?:栓体|消火栓)?(?:栓口|出水口|接口)的?轴线朝向箱体([左右])侧[，,]非垂直向外[。.]?", text)
        if side:
            return positive and observation.get("kind") == "visual"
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
