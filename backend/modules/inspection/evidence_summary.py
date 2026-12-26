"""报告面向现场人员；原始观察、逐项判定和补核详情只进入审计记录。"""
import re

from backend.modules.inspection.labels import OUTDOOR_BODY, OUTDOOR_DAMAGE, OUTDOOR_MARK
from backend.modules.inspection.screening import checked_scope, screening_result
from backend.modules.inspection.visual_claims import CYLINDER, PRESSURE, SPRINKLER
from backend.modules.inspection.water_supply import RULES as SUPPLY_RULES, VALVE, SEAL, MODE, FAULT


# 同一张图有多个证据缺口时，优先给出一条最有帮助的补拍指引，不把疑点写成隐患。
CAPTURE_HINTS = (
    ("保险装置", "压把处保险销是否在位", "拍清压把两侧和保险销孔"),
    ("线路未穿管", "灯具接线的保护情况", "拍清灯具进线口和相连管槽"),
    ("压力指示", "压力表指针所指色区", "正对表盘拍清指针尖端和色带"),
    ("阀门关闭|控制阀关闭", "阀门开关状态", "近拍阀位指示，并保留对应管路"),
    ("栓口方向", "栓口朝向", "从侧前方拍清栓口和箱体背板"),
    ("现场标志", "现场标志内容", "将设备与正面的标志牌一起拍清"),
    ("面板|手动状态", "设备当前状态", "正面近拍显示屏或模式开关"),
    ("喷管或压把", "喷管和压把是否完好", "拍清压把及整根喷管"),
    ("手轮|消防接口", "栓头组件是否完整", "近拍栓头上方及出水端"),
    ("水带", "消防水带是否在位", "正面拍全水带存放区"),
    ("水枪", "消防水枪是否在位", "拍清水枪支架和周围区域"),
    ("卷盘供水", "卷盘供水管的弯折情况", "拍清卷盘至进水端的整段管路"),
    ("箱锈蚀|瓶体|本体.*破损|部件明显破损", "设备表面状况", "拍清设备表面及边缘"),
    ("箱门|无箱体", "箱门及箱体状况", "正面拍全箱体和门扇"),
    ("数量不足", "灭火器配置数量", "拍全该处所有灭火器及摆放位置"),
    ("取用|遮挡|占用堵塞", "现场通行和取用空间", "拍全设备所在区域和通行空间"),
    ("防尘罩|安装面", "探测器安装状态", "从侧面拍清探测器格栅和底座"),
    ("喷头", "喷头表面状态", "近拍喷头支架和感温元件"),
    ("防火门", "防火门部件状况", "正面拍全门扇、门框和闭门器"),
)


def _missing_detail(review, scope):
    if review.get("error") or review.get("followUp", {}).get("error"):
        return "本次未取得完整核验结果。", "请重新检测。"
    conflicts = review.get("conflicts", []) + review.get("followUp", {}).get("conflicts", [])
    # 使用补核后仍未确认的项目，不能把看不清局部细节说成缺少全景。
    gaps = review["uncertain"]
    if OUTDOOR_BODY in gaps:
        return "无法确认室外消火栓本体。", "请近拍栓体全貌，保留顶部和两侧出水口。"
    if OUTDOOR_DAMAGE in gaps:
        if OUTDOOR_MARK in gaps:
            return "栓体表面状况和现场标识无法确认。", "请近拍栓体表面及现场标识。"
        return "无法确认栓体有无明显破损或锈蚀。", "请近拍栓体表面及连接处。"
    if OUTDOOR_MARK in gaps:
        return "无法辨认现场标识。", "请近拍栓体旁的标识区域。"
    if CYLINDER in conflicts:
        return "瓶体表面状况不清，无法确认有无破损。", "请近拍瓶体表面及可疑部位。"
    if "室内消火栓箱锈蚀" in conflicts:
        return "箱体表面状况不清，无法确认有无锈蚀。", "请近拍箱体表面及边缘。"
    missing = conflicts or review["uncertain"]
    if "supplyRegions" in review:
        if not review["supplyRegions"]:
            return "未能定位具体供水部件。", "请拍清水泵与相连管路或待检查设备的正面。"
        if MODE in missing:
            other = "其余泵柜" if MODE in review.get("partialStateIds", {}) else ""
            return f"{other}无法看清手动或自动挡位。", "请近拍选择开关及其刻度，或拍清手动、自动指示灯及文字。"
        if VALVE in missing or SEAL in missing:
            if VALVE in missing and review.get("unverifiedPlates"):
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


def render_evidence(review: dict, scope: str, observation_only: bool = False) -> tuple[str, str]:
    facts = {o["id"]: _short_fact(o["text"]) for o in review["observations"]}
    if PRESSURE in review["uncertain"]:
        facts = {k: v for k, v in facts.items() if not re.search("指针|针尖|色区", v)}
    screening = screening_result(review, scope, facts)
    findings = screening["findings"]
    verdict = review["verdict"]
    notes = "".join(review.get("suggestions", []))
    if observation_only:
        conclusion = "未开展合规判定"
        body = "；".join([v for v in facts.values() if v][:2]) or "未能辨认具体组件"
        body, action = body + "。", "仅作组件识别。"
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
    elif verdict == "合规":
        conclusion = "未发现明显隐患"
        states = [facts[k] for c in review["checks"] if c["label"] in (VALVE, MODE)
                  and c["state"] == "refuted" for k in c["evidence_ids"] if facts.get(k)]
        body = f"{screening['facility']}：" + ("；".join(states) + "。" if states else "图中可见范围内未识别出消防安全隐患。")
        action = "" if notes else "本次未发现需整改的问题。"
    else:
        conclusion = "无法判断"
        body, action = _missing_detail(review, scope)
        verified = checked_scope(review)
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
        if verified:
            conclusion = "部分可核验"
            body = verified + body
    review["screening"] = {**screening, "result": conclusion}
    structured = (f"检查范围：{scope}\n结论：{verdict}\n可见依据：{body.replace(chr(10), '；')}\n隐患标签："
                  + ("；".join(review["labels"]) or "无") + "\n建议项：" + (notes or "无"))
    advice = "\n".join(s for s in (action, notes) if s)
    public = (f"一、检测结论：{conclusion}\n{body}\n\n二、涉及法律法规\n未引用具体条款。"
              f"\n\n三、整改建议\n{advice}")
    return structured, public
