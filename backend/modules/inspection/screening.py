"""将已通过核验的隐患和保养建议分开。建议不改变判定，不凭设施名生成法规。"""
import re
from backend.modules.inspection.component_catalog import BY_NAME
from backend.modules.inspection.facility_checks import PIN, WIRING
from backend.modules.inspection.labels import OUTDOOR_ACCESS, OUTDOOR_BODY
from backend.modules.inspection.labels import OUTDOOR_BURIED
from backend.modules.inspection.facility_checks import SEQUENCER
from backend.modules.inspection.water_supply import RULES as SUPPLY_RULES, VALVE, MODE

from backend.modules.inspection.image_evidence import normalized_box, same_subject
from backend.modules.inspection.visual_claims import (
    BEND, BLUR, COVER, CYLINDER, DOUBT, MOUNT, PANEL, PRESSURE, SIGN, SPRINKLER,
)


CONFIG = "消防设施、器材配置不全"
DAMAGE = "消防设施、器材外观或部件损伤"
ACCESS = "通行或操作受阻"
MARK = "现场标识异常"
STATE = "设备可见状态异常"

# 标签供检索和统计使用；报告只描述本项，避免将同类其他配件一并判为缺失。
DESCRIPTIONS = {
    PIN: "灭火器压把处疑似缺少保险销。",
    WIRING: "应急灯具接线处疑似存在未受保护的线路。",
    VALVE: "供水控制阀疑似关闭或与挂牌要求不符。",
    "报警管路阀门关闭": "报警管路阀门疑似关闭。",
    MODE: "泵柜显示手动模式，需核实是否为检修或试验工况。",
    "室内消火栓无消防水枪": "消火栓箱内疑似缺少消防水枪。",
    "室内消火栓无消防水带": "消火栓箱内疑似缺少消防水带。",
    "室内消火栓手轮缺失": "消火栓栓头疑似缺少手轮。",
    "室内消火栓消防接口缺失": "栓体出水端疑似缺少消防接口。",
    "室内消火栓箱锈蚀": "消火栓箱体有锈蚀迹象。",
    "室内消火栓栓口方向错误": "栓口朝向与箱体背板疑似不垂直。",
    "室外消火栓本体缺失或无法确认": "现场疑似缺少室外消火栓本体。",
    "水泵接合器现场标志缺失": "水泵接合器附近未见相应的现场标志。",
    PRESSURE: "灭火器压力表指针疑似偏离正常色区。",
    CYLINDER: "灭火器瓶体表面有损伤迹象。",
}

# 一项核实的问题对应一条建议，不将同一大类的其他缺陷拼入报告。
GUIDANCE = {
    OUTDOOR_BURIED: (ACCESS, "现场核实栓体与地面高度、出水口周围的连接空间。"),
    SEQUENCER: (CONFIG, "结合门体构造核实顺序器的配置和安装情况。"),
    PIN: (CONFIG, "请维保人员核对该灭火器的保险装置。"),
    WIRING: ("线路保护异常", "请维保人员核实接线处和保护管槽的连续性。"),
    "室内消火栓无消防水枪": (CONFIG, "补齐消防水枪，核对存放位置。"),
    "室内消火栓无消防水带": (CONFIG, "补齐消防水带，核对配套接口。"),
    "室内消火栓手轮缺失": (CONFIG, "补齐手轮并由维保人员核实阀门状态。"),
    "室内消火栓消防接口缺失": (CONFIG, "由维保人员补齐消防接口并复查连接情况。"),
    "室内消火栓无箱体": (CONFIG, "核对现场配置要求，补设缺少的箱体。"),
    "室内消火栓箱门缺失": (CONFIG, "补装箱门，检查开合情况。"),
    "室内消火栓箱锈蚀": (DAMAGE, "检查锈蚀范围，修复或更换受损箱体。"),
    "室内消火栓栓口方向错误": ("设施安装方向异常", "核对箱体背板与栓口朝向，由维保人员调整并复查。"),
    BEND: (DAMAGE, "由维保人员检查卷盘供水管折弯处，修复或更换受损管段。"),
    SIGN: (MARK, "补充清晰的“消火栓”中文标识。"),
    BLUR: (MARK, "更新模糊的箱门标识。"),
    "室内消火栓箱体或箱门被物品遮挡": (ACCESS, "清除箱前遮挡物，留出开门和取用空间。"),
    "室外消火栓本体缺失或无法确认": (CONFIG, "对照点位记录核实栓体配置，补齐缺失设施。"),
    "室外消火栓被遮挡或圈占": (ACCESS, "清除栓体周围的阻挡物，恢复接近路径。"),
    "室外消火栓明显破损或锈蚀": (DAMAGE, "由维保人员检查并修复受损栓体。"),
    "室外消火栓标识缺失或不可辨": (MARK, "核对现场标识，补设或更新标志。"),
    "灭火器缺失或数量不足": (CONFIG, "核对配置清单，补足缺少的灭火器。"),
    PRESSURE: (STATE, "由维保人员核对压力指示，安排检修或更换。"),
    CYLINDER: (DAMAGE, "由维保人员检查瓶体受损部位，评估是否需要更换。"),
    "灭火器喷管或压把缺失损坏": (DAMAGE, "核对喷管和压把，由维保人员修复或更换受损部件。"),
    "灭火器被遮挡或取用受限": (ACCESS, "移除遮挡物，保持灭火器取用路径畅通。"),
    "水泵接合器操作区域被遮挡": (ACCESS, "清除接合器接口及手轮前的障碍物。"),
    "水泵接合器现场标志缺失": (MARK, "核对供水系统和服务范围，补设对应现场标志。"),
    **{label: (rule.category, rule.action) for label, rule in SUPPLY_RULES.items()},
    "报警管路阀门关闭": (STATE, "由维保人员核对报警管路阀位和关闭原因。"),
    "进出口控制阀关闭": (STATE, "由维保人员核对进出口阀位和关闭原因。"),
    COVER: (STATE, "联系维保人员核实防尘罩状态并安排处理。"),
    MOUNT: (DAMAGE, "由维保人员检查并重新固定探测器底座。"),
    PANEL: (STATE, "联系值守人员核实停用原因和影响范围。"),
    SPRINKLER: (STATE, "由维保人员检查喷头附着物并评估是否需要更换。"),
    "疏散通道被占用堵塞": (ACCESS, "清理通道内的占用物，恢复通行。"),
    "防火门闭门器可见破损": (DAMAGE, "安排检修闭门器及连杆，复查闭门情况。"),
    "防火门门扇或门框可见破损": (DAMAGE, "修复受损门扇或门框，复查开合情况。"),
}


def maintenance_notes(review, branch, subject_box):
    """只采纳当前主体的直接观察，不将灰尘、贴纸或无法读字升级为违规。"""
    anchor = normalized_box(subject_box)
    notes = {}
    for fact in review["observations"]:
        text = fact["text"]
        if DOUBT.search(text) or (anchor and not same_subject(fact["bbox"], anchor)):
            continue
        if fact["kind"] == "visual" and branch == "fire_extinguisher" and re.search("瓶体|筒体|瓶身|灭火器", text):
            if (re.search(r"积尘|布满灰尘|有灰尘|覆盖.{0,3}灰尘|有污渍|附着灰尘", text)
                    and not re.search(r"(未见|没有|无|未发现).{0,6}(灰尘|积尘|污渍)", text)):
                notes["dust"] = "清洁瓶体表面并检查原有标识是否清晰。"
            if re.search(r"贴有.{0,8}广告|粘有.{0,8}广告", text) and not re.search("未贴|未见|没有|无广告", text):
                notes["sticker"] = "核对广告贴纸是否遮盖原有标识。"
        elif (branch == "indoor_hydrant" and fact["kind"] == "visual"
              and re.search(r"箱内.{0,6}(堆放|堆有|放有).{0,8}(杂物|纸箱|垃圾|塑料瓶)", text)
              and not re.search("未见|没有|未堆|无杂物", text)):
            notes["storage"] = "清理箱内杂物，保持器材取用空间。"
        elif (branch == "water_pump_connector" and not review.get("signDetail") and fact["kind"] == "reading"
              and fact["readable"] and fact["coverage_complete"] and "标志" in text
              and not re.search("模糊|不清|不全|反光|遮挡", text)):
            fields = re.findall(r"(?:未标明|未标注|未注明)(供水系统|供水范围|额定压力)", text)
            if fields:
                notes["sign"] = "核对现场标志上的" + "、".join(dict.fromkeys(fields)) + "信息。"
    return list(notes.values())


PARTS = {
    "室内消火栓无消防水带": "消防水带",
    "室内消火栓无消防水枪": "消防水枪",
    "室内消火栓消防接口缺失": "消防接口",
    "室内消火栓手轮缺失": "手轮",
    "室内消火栓箱门缺失": "箱门",
}


def checked_scope(review):
    """局部筛查只说已经排除的问题，不能将有局部依据解释为整机合格。"""
    if review.get("error") or review.get("followUp", {}).get("error"):
        return ""
    checked = {c["label"] for c in review["checks"] if c["state"] == "refuted" and c["evidence_ids"]}
    if OUTDOOR_BODY in checked:
        refs = {key for c in review["checks"] if c["label"] == OUTDOOR_BODY for key in c["evidence_ids"]}
        # 只概括本体证据里明确可见的出水口，不从组件定位或否定描述中补写。
        outlet = any(
            re.search(r"两侧(?:均)?有出水口|出水口(?:清晰)?可见", part)
            and not re.search(r"未|没有|看不|不清|并非|并不|无法|不可", part)
            for o in review["observations"] if o["id"] in refs
            for part in re.split(r"[，,。；;]", o["text"])
        )
        body = "室外消火栓栓体和出水口可见" if outlet else "室外消火栓栓体可见"
        return body + ("，接近路径未见明显阻挡。" if OUTDOOR_ACCESS in checked else "。")
    parts = [name for label, name in PARTS.items() if label in checked]
    if parts:
        return "、".join(parts) + "在位。"
    if "水泵接合器操作区域被遮挡" in checked:
        return "水泵接合器操作区域未见遮挡。"
    if "灭火器喷管或压把缺失损坏" in checked:
        return "灭火器喷管和压把可见，未见明显损伤。"
    return ""


SURFACE_GUIDANCE = {
    COVER: ("探测器疑似有防尘罩，尚不能排除原装外壳。", "请侧拍罩沿与进烟孔。"),
    SPRINKLER: ("喷头疑有涂覆，尚未确认附着物。", "请近拍支架、感温元件和溅水盘齿隙。"),
}


def screening_result(review, scope, facts):
    facility = "室内消火栓系统" if scope in {"内部组件", "箱体外观"} else scope
    findings = []
    for check in review["checks"]:
        if check["state"] != "supported":
            continue
        label = check["label"]
        category, action = GUIDANCE[label]
        if "positionIds" in check and "valvePositions" in review:
            # 关联读数中，supported 的 evidence_ids 只含同阀复读一致的关位。
            # positionIds 还包括邻阀和方向线索，不能拿来列明确项。
            targets = {p["id"]: p for p in review["fieldTargets"]}
            readings = {o["id"]: o["text"] for o in review["observations"]}
            for ref in check["evidence_ids"]:
                valve = targets[ref]
                group = f"第{valve['group']}组" if valve.get("group") else ""
                findings.append(dict(
                    label=label, category="明确关位", level="confirmed", source="field",
                    description=readings[ref].rstrip("。") + "。", detail="",
                    action=f"请现场核对{group}{valve['name']}的规定阀位和关闭原因。",
                    evidenceIds=[ref], bbox=valve["bbox"],
                ))
            continue
        # 只引用这条隐患自己的证据，保留部位和状态，不能把未核实的观察混入正文。
        evidence = list(dict.fromkeys(facts[k] for k in check["evidence_ids"] if facts.get(k)))
        detail = "；".join(evidence[:2])
        description = DESCRIPTIONS.get(label, label + "。")
        if check.get("evidenceBasis") == "surface_risk" and label in SURFACE_GUIDANCE:
            description, action = SURFACE_GUIDANCE[label]
        if label == "报警管路阀门关闭" and check.get("evidenceBasis") == "projection_risk":
            description = "报警管路阀门疑似关闭，尚无直接阀位读数。"
            action = "请从侧面核对同一阀门的阀柄、阀轴及两端接管。"
        if label == COVER and check.get("evidenceBasis") == "cover_risk":
            description = "点型探测器疑似仍有防尘罩。"
            action = "请从侧面核对罩沿与进烟孔的内外关系。"
        if label == review.get("sceneDoor", {}).get("label") and "防火门" not in description:
            description = "防火门：" + description
        if label == PIN and not detail and check["evidence_ids"]:
            detail = "压把销孔可见，未见保险销穿入"
        if label == VALVE and detail:
            description = "阀位与挂牌不符。" if "挂牌为" in detail else "供水控制阀疑似关闭，请核对规定阀位。"
        findings.append(dict(label=label, category=category, description=description,
                             detail=detail + "。" if detail else "", action=action,
                             evidenceIds=check["evidence_ids"]))
    for row in review.get("components", []):
        if row["state"] != "defect":
            continue
        spec = BY_NAME[row["name"]]
        findings.append(dict(label=row["label"], category="组件外观异常",
                             description=f"{spec.title}疑似{row['detail']}。",
                             detail=facts[row["evidenceId"]] + "。" if facts.get(row["evidenceId"]) else "",
                             action=f"请现场核对{spec.area}的损伤情况。",
                             evidenceIds=[row["evidenceId"]]))
    return {"facility": facility, "count": len(findings), "findings": findings,
            "notes": list(review.get("suggestions") or [])}
