"""只解释同一个控制柜的刻字和灯排，不把按钮、标题、数字档位当作模式。"""
import re


def _compact(value):
    return re.sub(r"\s+", "", value) if isinstance(value, str) else ""


def mode_word(value, *, lamp=False):
    suffix = r"(?:指示灯?|状态|模式|模式指示灯?)?" if lamp else r"(?:档|挡|模式)?"
    match = re.fullmatch(r"(手动|自动)" + suffix, _compact(value))
    return match[1] if match else None


def _operation_word(value):
    # 中英文字样必须相符。“运行”只属于灯位，不能当成旋钮刻度。
    text = _compact(value).lower()
    if re.fullmatch(r"手动运行(?:指示灯?|灯)?(?:manualoperation)?", text):
        return "手动"
    if re.fullmatch(r"自动运行(?:指示灯?|灯)?(?:auto(?:matic)?operation)?", text):
        return "自动"
    return None


def operation_pair(row):
    """仅规范同一面板上分别抄录的两盏运行灯，保留原始读数供审计。"""
    if (_operation_word(row.get("manual_text")) != "手动" or _operation_word(row.get("auto_text")) != "自动"
            or row.get("service") != "normal"
            or (row.get("manual_light"), row.get("auto_light")) not in (("on", "off"), ("off", "on"))):
        return None
    normalized = dict(row, manual_text="手动", auto_text="自动")
    if isinstance(row.get("lamp_labels"), list):
        normalized["lamp_labels"] = [_operation_word(s) or s for s in row["lamp_labels"]]
    return normalized


def single_lit_mode(row):
    """只让首读有一个模式灯明确亮、另一灯未知且没有独立指针读数的柜体进入复读。"""
    if (row.get("device") != "pump_panel" or row.get("service") != "normal"
            or row.get("pointer") != "unknown" or row.get("pointer_text") not in ("unknown", "", None)):
        return None
    lights = (row.get("manual_light"), row.get("auto_light"))
    for pair, key, word in ((("on", "unknown"), "manual_text", "手动"), (("unknown", "on"), "auto_text", "自动")):
        if lights == pair and mode_word(row.get(key), lamp=True) == word:
            return word
    return None


def verified_pair(row, read):
    mode = single_lit_mode(row)
    if (not mode or not isinstance(read, dict) or read.get("clear") is not True
            or read.get("centers") != ["on", "on"]):
        return None
    labels = read.get("labels")
    if not isinstance(labels, list) or len(labels) != 2:
        return None
    a, b = map(_compact, labels)
    power = r"电源(?:指示灯?)?"
    if ((re.fullmatch(power, a) and mode_word(b, lamp=True) == mode)
            or (re.fullmatch(power, b) and mode_word(a, lamp=True) == mode)):
        return mode
    return None


def unrelated_strip(labels, strip):
    """只有每盏灯均确认是其他用途时，才让旋钮独立判定。"""
    return (isinstance(labels, list) and len(labels) == len(strip["centers"]) and bool(labels)
            and all(re.fullmatch(r"(?:电源|运行|备用|主泵|主备|故障|停止|启动|联动|[12]主[12]备)(?:指示灯?)?",
                                 _compact(label)) for label in labels))


def lamp_states(row, strip):
    reported = (row.get("manual_light"), row.get("auto_light"))
    if not strip:
        return reported
    labels = row.get("lamp_labels")
    if unrelated_strip(labels, strip) and row.get("pointer") in ("manual", "auto"):
        return reported
    centers = strip["centers"]
    if not isinstance(labels, list) or len(labels) != len(centers):
        return None
    modes = [mode_word(s, lamp=True) for s in labels]
    if modes.count("手动") != 1 or modes.count("自动") != 1:
        return None
    if (mode_word(row.get("manual_text"), lamp=True) != "手动"
            or mode_word(row.get("auto_text"), lamp=True) != "自动"):
        return None
    measured = (centers[modes.index("手动")], centers[modes.index("自动")])
    if any(a != b and a in ("on", "off") for a, b in zip(reported, measured)):
        return None
    return measured


def read_scale(read):
    """按实读顺序映射。单字“手、自”只在成对出现的旋钮刻度上有效。"""
    raw = read.get("marks")
    if not isinstance(raw, list) or len(raw) not in (2, 3):
        return None, "unreadable_scale"
    marks = [_compact(s) for s in raw]
    short = {"手": "手动", "自": "自动"} if {"手","自"} <= set(marks) else {}
    def label(s):
        return short.get(s) or mode_word(s) or ("停" if s in ("停", "停止", "0", "断开") else None)
    scale = [label(s) for s in marks]
    if None in scale or scale.count("手动") != 1 or scale.count("自动") != 1:
        return None, "unreadable_scale"
    positions = ("left", "center", "right") if len(scale) == 3 else ("left", "right")
    position = read.get("position")
    if (read.get("clear") is not True or read.get("marker") not in ("triangle", "needle")
            or position not in positions):
        return None, "ambiguous_pointer"
    selected = scale[positions.index(position)]
    if selected != label(_compact(read.get("pointer_text"))):
        return None, "conflicting_pointer"
    if selected == "停":
        return None, "stop_position"
    return ("manual" if selected == "手动" else "auto"), None


def selector_mode(read):
    return read_scale(read)[0]


def bank_mode(row):
    """双泵转换开关：左右都是自动，但须保留两个独立泵号，不能套单泵刻度。"""
    marks = row.get("marks") if isinstance(row, dict) else None
    if (not isinstance(marks, list) or len(marks) != 3 or row.get("clear") is not True
            or row.get("marker") not in ("triangle", "needle") or mode_word(marks[1]) != "手动"):
        return None
    ends = [re.fullmatch(r"([1-9]\d?)(?:#|号)泵?自动", _compact(marks[i])) for i in (0, 2)]
    if not all(ends) or ends[0][1] == ends[1][1]:
        return None
    positions = ("left", "center", "right")
    pos = row.get("position")
    if pos not in positions or _compact(row.get("pointer_text")) != _compact(marks[positions.index(pos)]):
        return None
    return ("manual" if pos == "center" else "auto"), (ends[0][1], ends[1][1])
