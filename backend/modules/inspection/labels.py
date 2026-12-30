from backend.modules.inspection.facility_checks import EXTENDED_LABELS, PIN

CABINET_LABELS = [
    "室内消火栓无箱体",
    "室内消火栓箱锈蚀",
    "室内消火栓箱门缺失",
]

INTERNAL_LABELS = [
    "室内消火栓手轮缺失",
    "室内消火栓栓口方向错误",
    "室内消火栓无消防水带",
    "室内消火栓无消防水枪",
    "室内消火栓消防接口缺失",
    "消防软管卷盘供水管道折弯严重",
    *CABINET_LABELS,
]

APPEARANCE_LABELS = [
    "室内消火栓箱门未清晰标注中文“消火栓”字样",
    "室内消火栓箱门标识模糊",
    "室内消火栓箱体或箱门被物品遮挡",
    "室内消火栓箱操作说明缺失或不清晰",
    *CABINET_LABELS,
]

SUGGESTION_LABELS = [
    "室内消火栓箱体无铭牌",
    "室内消火栓箱体铭牌模糊",
    "室内消火栓箱门英文“FIRE HYDRANT”字样缺失或不清晰",
]


OUTDOOR_BODY = "室外消火栓本体缺失或无法确认"
OUTDOOR_ACCESS = "室外消火栓被遮挡或圈占"
OUTDOOR_DAMAGE = "室外消火栓明显破损或锈蚀"
OUTDOOR_MARK = "室外消火栓标识缺失或不可辨"
OUTDOOR_BURIED = "室外消火栓被埋压"
OUTDOOR_HYDRANT_LABELS = [OUTDOOR_BODY, OUTDOOR_ACCESS, OUTDOOR_DAMAGE, OUTDOOR_MARK, OUTDOOR_BURIED]

FIRE_EXTINGUISHER_LABELS = [
    PIN,
    "灭火器缺失或数量不足",
    "灭火器压力指示异常",
    "灭火器压力指示器不可辨",
    "灭火器喷管或压把缺失损坏",
    "灭火器瓶体明显破损或锈蚀",
    "灭火器被遮挡或取用受限",
]


BRANCH_LABELS = {
    **EXTENDED_LABELS,
    "indoor_hydrant": list(dict.fromkeys(INTERNAL_LABELS + APPEARANCE_LABELS)),
    "outdoor_hydrant": OUTDOOR_HYDRANT_LABELS,
    "fire_extinguisher": FIRE_EXTINGUISHER_LABELS,
}


ALLOWED_LABELS = [label for labels in BRANCH_LABELS.values() for label in labels]

LABEL_ALIASES = {
    "供水管折弯严重": "消防软管卷盘供水管道折弯严重",
    "供水管道折弯严重": "消防软管卷盘供水管道折弯严重",
    "消防软管卷盘供水管折弯严重": "消防软管卷盘供水管道折弯严重",
    "消防软管卷盘供水软管折弯严重": "消防软管卷盘供水管道折弯严重",
    "消防软管卷盘供水软管弯折严重": "消防软管卷盘供水管道折弯严重",
    "软管卷盘供水管折弯严重": "消防软管卷盘供水管道折弯严重",
    "软管卷盘供水软管折弯严重": "消防软管卷盘供水管道折弯严重",
    "软管卷盘供水软管弯折严重": "消防软管卷盘供水管道折弯严重",
    "卷盘软管折弯严重": "消防软管卷盘供水管道折弯严重",
    "卷盘软管弯折严重": "消防软管卷盘供水管道折弯严重",
    "消防软管卷盘软管折弯严重": "消防软管卷盘供水管道折弯严重",
    "消防软管卷盘软管弯折严重": "消防软管卷盘供水管道折弯严重",
    "室内消火栓/消防软管卷盘供水管折弯严重": "消防软管卷盘供水管道折弯严重",
}
