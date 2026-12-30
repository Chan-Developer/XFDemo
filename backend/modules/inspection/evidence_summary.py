"""报告面向现场人员；原始观察、逐项判定和补核详情只进入审计记录。"""
import re
from backend.modules.inspection.component_catalog import BY_NAME
from backend.modules.inspection.compact_review import COUNT

from backend.modules.inspection.labels import CABINET_LABELS, OUTDOOR_BODY, OUTDOOR_DAMAGE, OUTDOOR_MARK
from backend.modules.inspection.panel_review import panel_summary
from backend.modules.inspection.detail_reads import ALARM
from backend.modules.inspection.facility_checks import PIN, SEQUENCER
from backend.modules.inspection.linkage import CLOSER
from backend.modules.inspection.screening import checked_scope, screening_result
from backend.modules.inspection.valve_context import MAIN, ROLES, describe_group
from backend.modules.inspection.observed_risks import observation_findings
from backend.modules.inspection.visual_claims import (
    ACCESS, BLUR, COVER, CYLINDER, HOSE, MOUNT, PANEL, PRESSURE, SIGN, SITE_SIGN, SPRINKLER, matches_claim,
)
from backend.modules.inspection.water_supply import RULES as SUPPLY_RULES, VALVE, SEAL, MODE, FAULT


# 同一张图有多个证据缺口时，优先给出一条最有帮助的补拍指引，不把疑点写成隐患。
CAPTURE_HINTS = (
    ("保险装置", "压把处保险销是否在位", "拍清压把两侧和保险销孔"),
    ("线路未穿管", "灯具接线的保护情况", "拍清灯具进线口和相连管槽"),
    ("压力指示", "压力表指针所指色区", "正对表盘拍清指针尖端和色带"),
    ("阀门关闭|控制阀关闭", "阀门开关状态", "近拍阀位指示，并保留对应管路"),
    ("栓口方向", "栓口朝向", "从侧前方拍清栓口和箱体背板"),
    ("现场标志", "现场标志内容", "将设备与正面的标志牌一起拍清"),
    ("面板", "报警控制器屏幕上的状态文字", "拍清主屏状态栏及对应指示灯标识"),
    ("手动状态", "选择开关所指挡位", "拍清转换开关的指针和挡位刻字"),
    ("喷管或压把", "喷管和压把是否完好", "拍清压把及整根喷管"),
    ("手轮|消防接口", "栓头组件是否完整", "近拍栓头上方及出水端"),
    ("水带", "消防水带是否在位", "正面拍全水带存放区"),
    ("水枪", "消防水枪是否在位", "拍清水枪支架和周围区域"),
    ("卷盘供水", "卷盘供水管的弯折情况", "拍清卷盘至进水端的整段管路"),
    ("瓶体|本体.*破损|部件明显破损", "设备表面状况", "拍清设备表面及边缘"),
    ("数量不足", "灭火器配置数量", "拍全该处所有灭火器及摆放位置"),
    ("取用|遮挡|占用堵塞", "现场通行和取用空间", "拍全设备所在区域和通行空间"),
    ("喷头", "喷头表面状态", "近拍喷头支架和感温元件"),
    ("防火门", "防火门部件状况", "正面拍全门扇、门框和闭门器"),
)


def _missing_detail(review, scope):
    if review.get("error") or review.get("followUp", {}).get("error"):
        return "本次未取得完整核验结果。", "请重新检测。"
    conflicts = review.get("conflicts", []) + review.get("followUp", {}).get("conflicts", [])
    # 使用补核后仍未确认的项目，不能把看不清局部细节说成缺少全景。
    gaps = review["uncertain"]
    if PANEL in gaps:
        return "控制器主屏的当前状态文字不清。", "请正面近拍控制器的显示屏、指示灯及按钮或开关。"
    if review.get("plateReference") and gaps == ["水泵接合器现场标志缺失"] and not conflicts:
        return "铭牌可读出系统和供水范围，现场标志的设置位置仍需核对。", "请同框拍摄接合器及周围标志。"
    if PIN in gaps and PRESSURE in gaps:
        return "销孔和表针落点缺少清晰证据，无法确认保险销和压力状态。", "请近拍压把销孔和表盘正面。"
    if PRESSURE in gaps:
        if review.get("dialSkipped") in {"color_band_mismatch", "inconsistent_dial_fact", "inconsistent_rotation", "contrary_reading"}:
            return "指针方向与色带读数不一致，无法确认压力是否异常。", "请正对表盘拍清针尖和色带。"
        return "表针尖端与色带的交点不清，无法确认压力是否异常。", "请正对表盘拍清针尖和色带。"
    if PIN in gaps:
        return "压把销孔细节不足，无法确认保险销是否穿入。", "请从压把侧面拍清销孔。"
    if review.get("compactReview") and gaps == [COUNT]:
        return "配置点应配数与实有数未能同时核实。", "请同框拍清配置牌和全部灭火器。"
    if ALARM in gaps:
        audit = review.get("hardwareReview", {}).get(ALARM, {})
        lines = audit.get("lines", [])
        opened = sum(line["state"] == "open" for line in lines)
        if "进出口控制阀关闭" in gaps and not conflicts and audit.get("reason") != "contrary_reading":
            prefix = f"{opened} 处报警支管手柄呈开启位置，" if opened else ""
            return (prefix + "报警支管与进出口控制阀的开闭状态尚未全部核实。",
                    "请分组拍清支管阀柄及相连管段，另拍进、出口两只控制阀的开度指示。")
        if audit.get("reason") == "contrary_reading":
            return "手柄方向与已有阀位读数冲突。", "请同框拍清阀门两端接头和完整手柄。"
        if audit.get("reason") == "unmatched_valve":
            return "另有阀门未能与报警支管一一对应。", "请分组拍清各支管与阀门连接处。"
        if 0 < opened < len(lines):
            return (f"{opened} 处报警支管手柄呈开启位置，另有 {len(lines)-opened} 处阀位未确认。",
                    "请补拍其余支管与阀柄连接处。")
        if len(lines) > 1:
            return f"可见 {len(lines)} 处报警支管，未能逐一辨清手柄方向。", "请分别近拍各支管的阀体和手柄。"
        valve = lines[0].get("valve") if lines else None
        if valve:
            cx = (valve[0] + valve[2]) / 2
            position = "左侧" if cx < 1/3 else "右侧" if cx > 2/3 else "中部"
            if lines[0].get("reason") == "small_valve":
                return (f"画面{position}报警支管的阀柄过小，无法分辨它连接的管段。",
                        "请从侧面近拍阀轴、手柄末端和相连的两段管道。")
            if lines[0].get("reason") == "unconfirmed_handle":
                return (f"画面{position}报警支管的阀柄方向不清，不能据此确认开闭。",
                        "请从斜上方补拍，避开投影，同框保留手柄全长和两侧接管。")
        if lines and lines[0].get("reason") in ("unconfirmed_handle", "ambiguous_projection"):
            return "已定位报警管路控制阀，手柄与支管的夹角不清。", "请从斜上方拍清手柄全长和两侧接管。"
        if review.get("alarmSkipped") == "branch_not_traced":
            return "未看清阀门与报警支管的连接，无法确认报警阀位。", "请同框拍清延迟器、报警支管和相连阀门。"
        if review.get("alarmSkipped") in {"inconsistent_geometry", "contrary_reading"}:
            return "两次核对的阀位证据冲突，无法确认开闭。", "请同框拍清阀门两端接头和完整手柄。"
        if review.get("alarmSkipped") == "ambiguous_axis":
            return "缺少手柄与两端接头连线夹角的一致证据，无法确认阀门开闭。", "请正对阀门拍全两端接头和手柄。"
        return "缺少同一支管的阀轴和手柄指向证据，无法确认阀门开闭。", "请从侧面拍清支管、阀轴及手柄末端。"
    if "进出口控制阀关闭" in gaps:
        return "进出口控制阀的阀位标识不清，无法确认开闭。", "请拍清进出口控制阀的开度指示。"
    if OUTDOOR_BODY in gaps:
        return "无法确认室外消火栓本体。", "请近拍栓体全貌，保留顶部和两侧出水口。"
    if SEQUENCER in gaps:
        audit = review.get("hardwareReview", {}).get(SEQUENCER, {})
        if audit.get("kind") == "part":
            return "门框上沿可见疑似五金件，未辨清摆臂与固定端。", "请从门框下方向上拍清杆端和底座。"
        if (review.get("headerReview", {}).get("reading") or {}).get("mount") == "present":
            return "门框中央的金属件未能确认为独立顺序器。", "请侧拍门框中央和两侧闭门器连杆。"
        return "未看清双扇门上框中央的顺序器安装位。", "请拍全上框中央及两扇门的搭接处。"
    if "室外消火栓被埋压" in gaps and OUTDOOR_DAMAGE not in gaps:
        return "未看清栓体底座与地面的相对位置。", "请侧拍底座、地面及出水口。"
    if OUTDOOR_DAMAGE in gaps:
        if OUTDOOR_MARK in gaps:
            return "栓体表面状况和现场标识无法确认。", "请近拍栓体表面及现场标识。"
        return "无法确认栓体有无明显破损或锈蚀。", "请近拍栓体表面及连接处。"
    if OUTDOOR_MARK in gaps:
        return "无法辨认现场标识。", "请近拍栓体旁的标识区域。"
    if CYLINDER in conflicts:
        return "瓶体表面状况不清，无法确认有无破损。", "请近拍瓶体表面及可疑部位。"
    missing = conflicts or review["uncertain"]
    if SIGN in missing:
        return "标识上的中文内容尚未核实。", "请正对箱门近拍中文标识。"
    if BLUR in missing:
        return "标识表面的字迹细节未看清。", "请避开反光，近拍标识表面。"
    if ACCESS in missing:
        return "箱门前的开启空间未拍全。", "请拍清箱门前及两侧的空间。"
    if "室内消火栓箱锈蚀" in missing:
        return "箱体边缘是否有锈蚀还需确认。", "请近拍箱壁和门框边缘。"
    if "室内消火栓箱门缺失" in missing:
        return "箱门与边框的连接情况尚未核实。", "请拍清门扇与铰链连接处。"
    if "室内消火栓无箱体" in missing:
        return "箱壁和箱底是否在位还需确认。", "请拍清箱壁和箱底。"
    if "supplyRegions" in review:
        if not review["supplyRegions"]:
            return "未能定位具体供水部件。", "请拍清水泵与相连管路或待检查设备的正面。"
        if MODE in gaps:
            audit = review.get("instrumentReview", {}).get(MODE, {})
            if audit.get("method") == "lamp_switch_conflict":
                return "自动灯初读为亮，旋钮初读为手动，两者不一致。", "请同框拍清模式灯标签、旋钮尖端和刻度。"
            if audit.get("serviceConflict"):
                if audit["pointerPair"].get("position") == "手动":
                    return "两只旋钮均指向手动挡，检修状态未核实。", "请核对检修标识与值守记录。"
                return "同柜有两只转换开关，未能同时核实两处挡位和检修标识。", "请分别拍清两只旋钮的指针、刻度和柜面标识。"
            bank = review.get("bankSelectors", {})
            if bank.get("reason") == "service_not_confirmed" and bank.get("position") in ("manual", "auto"):
                position = "手动" if bank["position"] == "manual" else "自动"
                return f"两只选择开关均指向{position}挡，尚未核实是否在检修。", "请核对检修记录与值守状态。"
            other = "其余泵柜" if MODE in review.get("partialStateIds", {}) else ""
            reason = audit.get("reason") or review.get("selectorRead", {}).get("reason")
            if reason == "unreadable_scale":
                return f"{other}手自动转换开关可见，档位文字无法辨清。", "请正面近拍旋钮上方刻字和指针。"
            if reason == "conflicting_pointer":
                return f"{other}旋钮指向与档位读数不一致。", "请核对指针尖端和对应档位。"
            if reason == "stop_position":
                return f"{other}选择开关指向停止挡，未读到手动或自动挡。", "请现场核对开关位置与值守要求。"
            if reason:
                return f"{other}选择开关指针与挡位刻字无法对应，手动或自动模式未确认。", "请正对旋钮拍清指针尖端和上方刻字。"
            return f"{other}无法看清手动或自动挡位。", "请近拍选择开关及其刻度，或拍清手动、自动指示灯及文字。"
        if VALVE in missing or SEAL in missing:
            if VALVE in missing and review.get("unverifiedPlates"):
                if sum(row.get("part") == "控制阀" for row in review.get("stateReadings", [])) > 1:
                    return "多只控制阀的挂牌要求与实际阀位未能一一对应。", "请逐阀拍清挂牌、手柄与两侧管段。"
                return "无法确认挂牌要求与阀位是否一致。", "请同框拍清阀门、手柄和对应挂牌。"
            gaps = [key for label, key in [(VALVE, "实际阀位"), (SEAL, "固定措施")] if label in missing]
            shot = "拍清阀门固定处的铅封或锁链" if VALVE not in missing else SUPPLY_RULES[VALVE].capture
            if VALVE in review.get("partialStateIds", {}):
                return "其余控制阀的阀位看不清。", "请" + shot + "。"
            return "照片无法确认控制阀的" + "及".join(gaps) + "。", "请" + shot + "。"
        if FAULT in missing:
            return "故障提示区域看不清。", "请正面拍清故障指示区域。"
        if missing:
            rule = SUPPLY_RULES[missing[0]]
            parts = {r["part"] for r in review["supplyRegions"]}
            target = "、".join(p for p in rule.parts if p in parts)
            return f"照片无法确认{target}的细节。", "请" + rule.capture + "。"
        return "照片未覆盖完整检查范围。", "请补拍该供水设备全貌。"
    if review.get("detailLimits", {}).get(SPRINKLER) and SPRINKLER in missing:
        return "可见洒水喷头，但感温元件细节不清，无法确认有无涂覆或包裹。", "请近拍喷头支架、溅水盘和感温元件。"
    if COVER in missing and MOUNT in missing:
        return "缺少进烟孔和底座接缝的清晰细节。", "请侧拍探测器格栅和底座接缝。"
    if MOUNT in missing:
        return "底座是否贴紧顶棚，还缺少接缝处的可靠证据。", "请侧拍底座与顶棚的接缝。"
    if COVER in missing:
        return "进烟孔是否被外罩遮挡尚未核实。", "请侧拍探测器的进烟孔和外壳边沿。"
    for pattern, subject, action in CAPTURE_HINTS:
        if any(re.search(pattern, label) for label in missing):
            return f"照片无法确认{subject}。", f"请{action}。"
    return f"照片未覆盖{scope}的完整检查范围。", "请补拍现场全景。"


def _short_fact(text):
    clean = re.sub(r"(?:主体区域|区域|原图坐标)?\s*\[\s*\d[\d.,\s]*\]\s*(?:内)?", "", text).strip(" 。；")
    # 不截半句，防止误删否定词。超长描述由已核实的标签替代。
    if len(clean) > 36 or re.search(r"待核[查验]|待复核|候选|检测框|置信|推理|yolo|qwen|bbox", clean, re.I):
        return ""
    return clean


def _verified_details(review, facts):
    """仅从已经核实且有证据引用的检查项取值，不把候选框或未决观察写成正常状态。"""
    if review.get("error") or review.get("followUp", {}).get("error"):
        return []
    observations = {o["id"]: o for o in review["observations"]}
    details = []
    for check in review["checks"]:
        label = check["label"]
        if (check["state"] == "refuted" and label in (PANEL, MOUNT, SITE_SIGN, "进出口控制阀关闭")
                and check.get("evidenceBasis") not in ("paired_lever_trace", "paired_lever_read")
                and label not in review["uncertain"]):
            for key in check["evidence_ids"]:
                fact = observations.get(key)
                if fact and facts.get(key) and matches_claim(label, "refuted", fact) and facts[key] not in details:
                    details.append(facts[key])
            continue
        if (label == MAIN and check.get("evidenceBasis") in ("paired_lever_trace", "paired_lever_read")
                and check["state"] == "refuted" and label not in review["uncertain"]
                and len(check["evidence_ids"]) == 1):
            ref = check["evidence_ids"][0]
            if observations.get(ref, {}).get("readable") and facts.get(ref):
                details.append(facts[ref])
            continue
        if (label == CLOSER and check["state"] == "refuted"
                and review.get("hardwareReview", {}).get(CLOSER, {}).get("reason", "missing") is None
                and len(check.get("evidence_ids", [])) == 2
                and all(key in observations for key in check["evidence_ids"])):
            details.append("两侧闭门器连杆与肘节相接，未见明显断裂")
            continue
        if (label == SPRINKLER and review.get("pairedCeiling") and check["state"] == "refuted"
                and label not in review["uncertain"] and any(
                    k in observations and matches_claim(label, "refuted", observations[k])
                    for k in check["evidence_ids"])):
            details.append("已核验的喷头未见涂覆或包裹")
            continue
        if (label not in (PIN, PRESSURE, ALARM, SEQUENCER, COVER, "室内消火栓栓口方向错误") or check["state"] != "refuted"
                or label in review["uncertain"]):
            continue
        refs = [key for key in check["evidence_ids"] if key in observations]
        if label in (PRESSURE, PIN, SEQUENCER, COVER, "室内消火栓栓口方向错误"):
            refs = [key for key in refs if matches_claim(label, "refuted", observations[key])]
        if not refs:
            continue
        fact = next((facts[key] for key in refs if facts[key]), "")
        if label == PRESSURE:
            fact = "压力表指针位于绿色区"
        elif label == ALARM and len(refs) > 1:
            lines = review.get("hardwareReview", {}).get(ALARM, {}).get("lines", [])
            if len(lines) == len(set(refs)) and all(line["state"] == "open" for line in lines):
                fact = f"{len(lines)} 处报警支管手柄均呈开启位置"
        elif label == SEQUENCER:
            fact = "顺序器摆臂和固定端可见"
        elif label == COVER:
            exposed = any(re.search(r"进烟孔槽?(?:清晰|完全)?外露", observations[k]["text"])
                          and not re.search(r"未|不|并非|没有|疑似|可能", observations[k]["text"]) for k in refs)
            fact = "探测器进烟孔外露，未见防尘罩遮挡" if exposed else "已核验的探测器未见防尘罩覆盖"
        elif label == PIN:
            inserted = any(re.search("保险(?:销|栓)(?:已)?(?:穿入|穿过|插入|插在)", observations[k]["text"])
                           for k in refs)
            fact = "保险销已穿入" if inserted else "保险销可见"
        if fact and fact not in details:
            details.append(fact)
    return details


def _scene_description(review):
    """说明已定位的可见实物。与合规判定分开，不能由灯亮推定运行正常或自动挡。"""
    plan = review.get("checkPlan", {})
    if (not review.get("compactReview") or plan.get("secondary") or review.get("partialSubject")
            or review.get("error") or review.get("followUp", {}).get("error") or review.get("panelReview")):
        return ""
    branch = plan.get("branch")
    items = {o["id"]: o for o in review["observations"]}
    confirmed = {r["name"].split("/")[-1] for r in review.get("components", [])
                 if r.get("branch") == branch and r["state"] == "intact" and r.get("evidenceId") in items}
    excluded = {c["label"]: [items[k]["text"] for k in c["evidence_ids"] if k in items]
                for c in review["checks"] if c["state"] == "refuted"}
    if branch == "indoor_hydrant":
        hose = "".join(excluded.get(HOSE, []))
        if not hose or re.search("不清|疑似|未见|未拍|并非|没有", hose):
            return ""
        hung = re.search("挂置|挂放|悬挂|垂挂|吊挂|下垂", hose)
        rolled = re.search("盘卷|成卷|卷置|卷放|卷起", hose)
        if bool(hung) == bool(rolled):
            # 已确认的水带观察不要求命中摆放术语；不能反过来指定一种安装方式。
            observed = _short_fact(hose)
            return observed + "。" if observed else ""
        mode = "挂置式" if hung else "卷置式"
        reel = "，配有消防软管卷盘" if "消防软管卷盘" in confirmed else ""
        note = "水带摆放不够规整。" if re.search("水带(?:摆放|放置|堆放)?(?:凌乱|不规整)", hose) else ""
        return f"图中为{mode}室内消火栓箱{reel}。" + note
    if branch == "water_supply":
        site = {"roof": "屋顶", "outdoor": "室外"}.get(review.get("supplySite"))
        prefix = f"图中为{site}消防供水设施。" if site else ""
        if any(r["part"] == "控制柜" for r in review.get("supplyRegions", [])):
            lit = any(o.get("kind") == "visual" and re.fullmatch(
                r"(?:喷淋泵|消防泵|水泵)?(?:控制柜|泵柜)(?:面板)?(?:电源)?指示灯亮(?:起)?[。.]?", o["text"])
                      for o in items.values())
            if lit:
                prefix += "控制柜指示灯亮。"
        return prefix
    if branch == "fire_extinguisher" and any("清洁瓶体表面" in s for s in review.get("suggestions", [])):
        return "灭火器瓶体表面有积尘或污渍。"
    if review.get("visibleCondition") and not review.get("conflicts") and not review.get("followUp", {}).get("conflicts"):
        if branch == "fire_detector" and (MOUNT in review["labels"] or COVER in review["labels"]):
            return ""
        return review["visibleCondition"]
    return ""


def _assessment(review, findings):
    """一句话说明原图事实能支持的范围；不由解释反向生成判定。"""
    if "fieldScene" in review:
        if review.get("visiblePanel"):
            # 面板已有定位结果，只补充读屏依据，不把相邻柜体的推测名称当成已识别设备。
            return "", review["fieldBasis"], None
        return review["fieldScene"], review["fieldBasis"], None
    plan = review.get("checkPlan", {})
    if not review.get("error") and not plan.get("secondary"):
        issues = {f["label"] for f in findings}
        if PIN in issues and any(item.get("bbox") and item["raw"].get("hole") == "empty"
                                 for item in review.get("pinReadings", [])):
            return _scene_description(review), "锁定孔内未见贯穿的销杆，不能用压把或铅封线代替保险销。", None
        if VALVE in issues and any("蝶阀手柄" in (r.get("result") or "") for r in review.get("stateReadings", [])):
            return _scene_description(review), "逐阀比对长柄与相连管道的方向，规定阀位另按对应挂牌核对。", None
    if (not review.get("compactReview") or review.get("error") or review.get("followUp", {}).get("error")
            or plan.get("secondary") or review.get("partialSubject")):
        return "", "", None
    branch = plan.get("branch")
    if branch == "wet_alarm_valve":
        return describe_group(review)
    scene = _scene_description(review)
    verified = {c["label"] for c in review["checks"] if c["state"] == "refuted" and c["evidence_ids"]}
    issues = {f["label"] for f in findings}
    basis = ""
    if review.get("signDetail"):
        basis = "标志已经设置，但牌面缺少关键信息，不能据此核对供水要求。"
    elif branch == "water_pump_connector" and SITE_SIGN in review["uncertain"] and review.get("plateReference"):
        basis = "设备铭牌上的信息不能代替现场标志，需分开核实。"
    elif branch == "fire_extinguisher" and PRESSURE in issues:
        basis = "压力看长指针尖端所落的色带，不能根据瓶体外观判断。"
    elif branch == "indoor_hydrant" and scene and HOSE in verified:
        if "挂置式" in scene:
            basis = "悬挂的扁平织物带也是消防水带，并非只有成卷才算在位。"
        elif "卷置式" in scene:
            basis = "水带在位看的是成卷的扁平织物带，不能用卷盘中的软管代替。"
    elif branch == "fire_detector" and scene and (COVER in review["uncertain"] or MOUNT in review["uncertain"]):
        basis = "外部无遮挡与进烟孔是否被罩住、底座是否贴合是不同的检查项。"
    elif branch == "water_supply" and MODE in review["uncertain"] and "指示灯亮" in scene:
        basis = "指示灯亮不代表已切到自动挡，挡位要看选择开关指向或对应模式灯。"
    elif branch == "water_supply" and review.get("supplySite") in ("roof", "outdoor"):
        basis = "设备位于露天平台，地面色差不能当作室内泵房积水。"
    elif review.get("panelReview", {}).get("kind") == "station":
        basis = "壁挂显示盘与报警主机不同，不能用显示盘外观判断主机状态。"
    elif branch == "fire_alarm_controller" and scene and PANEL in review["uncertain"]:
        basis = "屏幕亮起只能说明有显示，当前运行状态还要看主屏提示。"
    return scene, basis, None


def _exclusions(review, facts):
    """只统计已引用原图事实的排除项，不把零件框、非适用项或局部完好当成合规。"""
    if review.get("error") or review.get("followUp", {}).get("error"):
        return {}
    active = [r for r in review["checks"] if r["state"] != "not_applicable"]
    excluded = [r["label"] for r in active if r["state"] == "refuted"
                and r["label"] not in review["uncertain"]
                and r.get("evidence_ids") and all(k in facts for k in r["evidence_ids"])]
    return {"total": len(active), "excluded": excluded}


def _observed_states(review, facts, labels):
    """正文只取最终通过的原图事实，不把异常名称反转为正常描述。"""
    blocked = set(review["uncertain"]) | set(review.get("conflicts", ()))
    blocked.update(review.get("followUp", {}).get("conflicts", ()))
    return list(dict.fromkeys(
        facts[key] for check in review["checks"]
        if check["state"] == "refuted" and check["label"] in labels and check["label"] not in blocked
        for key in check["evidence_ids"] if facts.get(key) and facts[key] != check["label"]
    ))


def _cabinet_description(review, facts):
    """有其它观察时把原文读数放到判断依据，与标识外观分开。"""
    states = _observed_states(review, facts, (*CABINET_LABELS, BLUR, ACCESS))
    readings = _observed_states(review, facts, (SIGN,))
    for row in review.get("components", []):
        if row["state"] == "intact" and row["name"] in ("室内消火栓/消火栓箱体", "室内消火栓/消火栓箱门"):
            detail = facts.get(row.get("evidenceId"))
            if detail and detail not in states:
                states.append(detail)
    if not states:
        states, readings = readings, []
    return "；".join(states), "；".join(r for r in readings if r not in states)


def _body_screen(review, coverage):
    """器身的四项须全部有证据；配置与取用未核实时不更改整机或现场的判定。"""
    if (not review.get("instanceReview") or review.get("checkPlan", {}).get("branch") != "fire_extinguisher"
            or review.get("captureContext") != "onsite" or review.get("partialSubject")
            or review.get("conflicts") or review.get("followUp", {}).get("conflicts")
            or review.get("labels") or review.get("error") or review.get("checkPlan", {}).get("secondary")):
        return None
    site = {COUNT: "配置数量", "灭火器被遮挡或取用受限": "取用路径"}
    core = {PIN, PRESSURE, CYLINDER, "灭火器喷管或压把缺失损坏"}
    pending = set(review["uncertain"])
    verified = set(coverage.get("excluded", []))
    if (not pending or not pending <= site.keys() or not core <= verified
            or verified | pending != core | site.keys()):
        return None
    if any(r["state"] not in ("intact", "skipped") or
           (r["state"] == "skipped" and r.get("reason") not in ("context_only", "duplicate_instance"))
           for r in review.get("components", [])):
        return None
    # 多具同框时，单条瓶体/喷管事实不能证明其余各具状况。
    if review.get("dialGroup") or review.get("multipleExtinguishers"):
        return None
    return [name for label, name in site.items() if label in pending]


def _valve_followup(review, scene):
    """只补充观测中没有说明的缺口，未定位不等于已检查但看不清。"""
    positions = review["valvePositions"]
    targets = review.get("fieldTargets", [])
    readings = review.get("fieldFacts", {})
    groups = sorted({p["group"] for p in targets if "group" in p}) or [None]
    refs = {(p.get("group"), p["name"]): p["id"] for p in targets}
    unlocated, unconfirmed, unread, indicator = [], [], [], []
    for group in groups:
        prefix = f"第{group}组" if group is not None else ""
        for role in ROLES:
            ref = refs.get((group, role))
            if ref in positions:
                continue
            value = readings.get(ref)
            if ref is None:
                unlocated.append(prefix + role)
            elif value == "非目标":
                unconfirmed.append(prefix + role)
            elif value in {"手轮", "齿轮箱"}:
                indicator.append(prefix + role)
            else:
                unread.append(prefix + role)

    body = "、".join(unread) + "的阀位未看清。" if unread else ""
    advice = []
    if unconfirmed:
        body += "、".join(unconfirmed) + "有候选位置，但未能确认对应的阀体。"
    if indicator:
        advice.append("请现场核对" + "、".join(indicator) + "的开度指示。")
    if unread:
        advice.append("请补拍" + "、".join(unread) + "的阀柄、两端接管或开度指示。")
    if unlocated:
        gap = "未能定位" + "、".join(unlocated)
        if scene or body:
            advice.append(gap + "，请补拍阀门与阀组的连接部位。")
        else:
            body = gap + "。"
            advice.append("请补拍阀门与阀组的连接部位。")
    elif unconfirmed:
        advice.append("请补拍阀门与阀组的连接部位。")
    if advice:
        return body, "".join(advice)
    if any(p["source"] != "indicator" for p in positions.values()):
        return "", "请现场核对上述开启迹象与实际开度是否一致。"
    return "", "请另行核对其余阀组。"


def render_evidence(review: dict, scope: str, observation_only: bool = False) -> tuple[str, str]:
    facts = {o["id"]: _short_fact(o["text"]) for o in review["observations"]}
    if PRESSURE in review["uncertain"]:
        facts = {k: v for k, v in facts.items() if not re.search("指针|针尖|色区", v)}
    screening = screening_result(review, scope, facts)
    if review.get("compactReview") and not observation_only:
        screening["coverage"] = _exclusions(review, facts)
    findings = screening["findings"]
    if not observation_only:
        clues = list(observation_findings(review))
        # 报告会给首项附上现场描述，不要污染原始线索和下一次历史回放。
        clues.extend(dict(item) for item in review.get("spatialRisks", []))
        if review.get("spatialRisks") and review["verdict"] == "合规":
            review.update(verdict="无法判断", detailOnly=False)
        if clues:
            findings.extend(clues)
            screening.update(count=len(findings), observationRisks=clues)
            # 线索单列，避免把模型猜测写进明确异常标签。
            screening["suspectedLabels"] = list(dict.fromkeys(item["label"] for item in clues))
    verdict = review["verdict"]
    scene, basis, partial = ("", "", None) if observation_only else _assessment(review, findings)
    cabinet = scope.split("、")[0] == "箱体外观" and not observation_only and not review.get("error")
    if cabinet:
        observed, reading = _cabinet_description(review, facts)
        if observed:
            scene = observed + "。"
        if reading:
            basis = reading + "。"
    notes = "".join(review.get("suggestions", []))
    if observation_only:
        conclusion = "未开展合规判定"
        body = "；".join([v for v in facts.values() if v][:2]) or "未能辨认具体组件"
        body, action = body + "。", "仅作组件识别。"
    elif "valvePositions" in review and findings and all(f.get("source") == "field" for f in findings):
        conclusion = "疑似隐患"
        body = "".join(f["description"] for f in findings)
        action = "\n".join(dict.fromkeys(f["action"] for f in findings))
    elif findings:
        conclusion = "疑似隐患"
        detail, actions = [], []
        for i, item in enumerate(findings, 1):
            detail.append(f"{i:02d}  {item['category']}\n{item['description']}")
            if item["detail"]:
                detail.append(f"图片内容：{item['detail']}")
            actions.append(f"{i:02d}  {item['action']}")
        body = f"{screening['facility']} · 发现 {len(findings)} 项疑似隐患\n" + "\n".join(detail)
        action = "\n".join(actions)
    elif missing := _body_screen(review, screening.get("coverage", {})):
        conclusion = "器身未见明显异常"
        screening["scope"] = "extinguisher_body"
        screening["pendingSite"] = missing
        body = "保险销在位，表针在绿区，瓶体、喷管及压把未见明显异常。" + "、".join(missing) + "未核实。"
        action = ("请补拍配置牌和整处摆放区域。" if COUNT in review["uncertain"] else "请补拍正前方取用通道。")
    elif review.get("closerDetail") and not review["uncertain"]:
        conclusion = "部分可核验"
        body = "两侧闭门器连杆连续，连接处未见明显断裂或脱开。"
        action = "请现场确认门扇能否自行闭合。"
    elif review.get("panelReview"):
        conclusion = "部分可核验"
        body, action = panel_summary(review["panelReview"])
    elif "valvePositions" in review and not review.get("error"):
        if verdict == "合规":
            conclusion, body, action = "未发现明显隐患", "", "本次未发现需整改的问题。"
        else:
            conclusion = "部分可核验" if scene else "无法判断"
            body, action = _valve_followup(review, scene)
    elif verdict == "合规":
        conclusion = "未发现明显隐患"
        states = [facts[k] for c in review["checks"] if c["label"] in (VALVE, MODE)
                  and c["state"] == "refuted" for k in c["evidence_ids"] if facts.get(k)]
        states.extend(_verified_details(review, facts))
        if review.get("compactReview") and review.get("checkPlan", {}).get("branch") in (
                "indoor_hydrant", "water_pump_connector"):
            if present := checked_scope(review):
                states.insert(0, present.rstrip("。"))
        if cabinet and scene:
            body = ""
        else:
            body = f"{screening['facility']}：" + ("；".join(states) + "。" if states else "图中可见范围内未识别出消防安全隐患。")
        action = "" if notes else "本次未发现需整改的问题。"
    else:
        conclusion = "无法判断"
        body, action = _missing_detail(review, scope)
        if partial and MAIN in review["uncertain"]:
            other = "进水口" if partial == "出水口" else "出水口"
            target = other + "控制阀" + ("和报警支管阀" if ALARM in review["uncertain"] else "")
            body, action = target + "的阀位尚未核实。", "请补拍" + target + "的手柄及相连管段。"
        verified = "" if cabinet else checked_scope(review)
        verified_facts = _verified_details(review, facts)
        if verified_facts:
            verified = "；".join(verified_facts) + "。" + verified
            if "防火门闭门器可见破损" in review["uncertain"] and SEQUENCER not in review["uncertain"]:
                body, action = "闭门器的连接状态未看清。", "请近拍闭门器和连杆连接处。"
            elif review["uncertain"] == ["防火门门扇或门框可见破损"]:
                body, action = "门扇或门框是否破损未看清。", "请拍清门扇板面和门框边缘。"
        if review.get("visiblePanel") and not review.get("error") and not review.get("followUp", {}).get("error"):
            verified = "报警控制器显示屏、按键和指示灯可见。"
            body, action = "缺少可辨认的状态文字，无法确认是否停用。", "请近拍主屏状态栏。"
        if "supplyRegions" in review and not review.get("error"):
            visible = {r["part"] for r in review["supplyRegions"]}
            parts = [p for p in ("水泵", "管道", "控制阀", "压力表", "控制柜") if p in visible]
            subject = "图中可见" + "、".join(parts) + "。" if parts else ""
            # 状态优先；一只阀读数清楚时不代表相邻的阀也读清。
            details = []
            for check in sorted(review["checks"], key=lambda c: c["label"] not in (VALVE, MODE)):
                refs = (check["evidence_ids"] if check["state"] == "refuted"
                        else review.get("partialStateIds", {}).get(check["label"], []))
                fact = next((facts[k] for k in refs if facts.get(k)), "")
                if fact and fact not in details:
                    details.append(fact)
            if details:
                verified = "；".join(details[:2]) + "。"
                if not review.get("stateReadings") or not any(r["result"] for r in review["stateReadings"]):
                    verified = subject + verified
            else:
                body = subject + body
        parts = review.get("components", [])
        intact = [BY_NAME[r["name"]].title for r in parts if r["state"] == "intact"]
        pending = [BY_NAME[r["name"]] for r in parts if r["state"] == "uncertain"
                   or r.get("reason") in ("view_budget", "insufficient_original_pixels")]
        if intact and not verified and not scene:
            verified = "、".join(dict.fromkeys(intact[:2])) + "可见部位未见明显损伤。"
        if not review["uncertain"] and not review.get("supplyRegions"):
            if pending:
                # 已核实在位不等于完好。只说明附件外观缺口，不重复否认已确认的部件。
                area = pending[0].area
                if verified_facts and pending[0].title == "顺序器":
                    body, action = "尚未核实连接处有无断裂或脱落。", "请近拍顺序器连接处。"
                elif verified_facts and pending[0].title == "点型火灾探测器":
                    body, action = "外壳是否破裂未看清。", "请近拍探测器外壳。"
                else:
                    body, action = f"{area}缺少清晰的局部证据。", f"请近拍{area}。"
            elif cabinet and scene and not review.get("followUp", {}).get("error"):
                # 逐项已有证据但没拍全时，不反向否定已核验部位。
                body, action = "", ""
            elif (review.get("checkPlan", {}).get("branch") == "wet_alarm_valve"
                  and {MAIN, ALARM}.issubset(screening.get("coverage", {}).get("excluded", []))
                  and any(row.get("cue") == "手轮" for row in review.get("valveScene", {}).values())):
                body, action = "旁侧手轮阀的开度尚未核实。", "请近拍旁侧手轮阀的阀位指示及连接管段。"
            elif intact and not review["checks"] and "supplyRegions" not in review:
                body, action = "", "仅核验附件外观。"
        if review.get("partialSubject"):
            verified = verified or f"本次核验的{scope}未见明显异常。"
            if any(c["label"] == SPRINKLER and c["state"] == "refuted" for c in review["checks"]):
                verified = "已核验的喷头未见涂覆或包裹。"
            body, action = "其余目标未逐一核实。", "请分别近拍其余目标。"
            if review.get("ceilingReview"):
                # 单个附属目标未决时，不得生成整组“未见异常”的占位句。
                if not any(c["label"] == SPRINKLER and c["state"] == "refuted" for c in review["checks"]):
                    verified = ""
                if COVER in review["uncertain"]:
                    body, action = "相邻探测器的罩沿与进烟孔关系不清。", "请从侧面近拍探测器。"
                elif SPRINKLER in review["uncertain"]:
                    body, action = "喷头表面及感温元件未核清。", "请近拍喷头和感温元件。"
        excluded = screening.get("coverage", {}).get("excluded", [])
        if not cabinet and excluded and review["uncertain"] and not verified and not scene:
            details = _observed_states(review, facts, excluded)
            if details:
                verified = "；".join(details[:3]) + "。"
        if review.get("fieldScene") and not review.get("error"):
            branch = review["checkPlan"]["branch"]
            if branch == "fire_detector":
                body = "进烟孔和底座接缝需近拍核实。"
            elif branch == "fire_alarm_controller" and PANEL in review["uncertain"]:
                body = "主屏状态文字未读清，具体工况仍需核实。"
                action = "请正面拍清设备名称、主屏状态栏、指示灯及按钮或开关。"
            elif branch == "water_pump_connector" and review["uncertain"] == [SITE_SIGN]:
                body, action = "", "请近拍供水系统、供水范围及额定压力等牌面文字。"
        if verified:
            conclusion = "部分可核验"
            body = verified + body
    if scene and findings:
        if any("reading" in call for call in review.get("fieldCalls", [])):
            scene += checked_scope(review)
        if "valvePositions" in review:
            # 多阀组的全景说明不属于第一条隐患，单项只引用自己的实例。
            screening["scene"] = scene
        else:
            findings[0]["detail"] = scene + findings[0]["detail"]
        body = scene + body
    elif scene:
        if conclusion == "无法判断":
            conclusion = "部分可核验"
        body = scene + body
    if basis:
        screening["basis"] = basis
        if "valvePositions" not in review:
            body += "\n判断依据：" + basis
    review["screening"] = {**screening, "result": conclusion}
    structured = (f"检查范围：{scope}\n结论：{verdict}\n可见依据：{body.replace(chr(10), '；')}\n隐患标签："
                  + ("；".join(review["labels"]) or "无") + "\n建议项：" + (notes or "无"))
    advice = "\n".join(s for s in (action, notes) if s)
    public = (f"一、检测结论：{conclusion}\n{body}\n\n二、涉及法律法规\n未引用具体条款。"
              f"\n\n三、整改建议\n{advice}")
    return structured, public
