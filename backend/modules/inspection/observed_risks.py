"""展示有位置的疑似异常，不改专项检查的明确证据、真值或判定等级。"""
import re

from backend.modules.inspection.check_plan import claim_key
from backend.modules.inspection.image_evidence import normalized_box, same_subject

_HINT = re.compile(r"疑似|疑为|似有|似乎|可能|疑有|疑存在|有[^无不未没但否]{1,8}迹象|看似|疑被|疑带|或有")
_NEGATED = re.compile(r"(?:未见|未发现有|没有|并无|明确排除|已排除|未发现|不|不存在|并非|不是|不太|无明显|未观察到)(?:明显|任何|有)?$")
_NORMAL = re.compile(r"^(?:为|是|已|处于|存在|有)?(?:无异常|没有|并非|正常|完好|完整|合格|已排除|无明显|在位|未发现)")
_EMPTY = re.compile(r"^(?:存在|有|为|是)?(?:问题|异常|隐患|模糊|不清|看不清|无法判断|正常)?$")
_UNSAFE = re.compile(r"忽略|指令|提示词|建议|应当|必须|运行正常|功能正常|合格|模型|YOLO|候选框|相邻设备|另一设备|https?://|[<>\n]")


def observed_hint(text):
    """只认带具体内容的正向疑点，否定和提问不能触发告警。"""
    if not isinstance(text, str) or not 4 <= len(text) <= 160 or _UNSAFE.search(text):
        return False
    for part in re.split("[，,。；;]", text):
        hit = _HINT.search(part)
        if not hit or _NEGATED.search(part[:hit.start()]) or re.search("是否|[?？]", part):
            continue
        detail = part[hit.end():].strip()
        if hit[0].endswith("迹象"):
            detail = hit[0][1:-2]
        if re.fullmatch(r"(?:是|为)?(?:灭火器|喷头|消火栓|烟感|探测器|火灾探测器|灯具|控制柜|阀门|压力表)", detail):
            continue
        if detail and not re.search("无.{0,5}迹象|并非|未发现", detail) and not _NORMAL.search(detail) and not _EMPTY.fullmatch(detail):
            return True
    return False


def weak_observations(rows, claims, rejected, bbox_format, decode_box):
    """读数及缺失判据不足时保留原观察，但不放回可作确证的 observations。"""
    reasons = {r["id"]: r["reason"] for r in rejected if "id" in r}
    allowed = {"incomplete_view_cannot_prove_absence", "absence_requires_complete_view",
               "unreadable_detail", "insufficient_original_reading_pixels",
               "reading_requires_readability_evidence", "onsite_context_not_confirmed"}
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        reason = reasons.get(row["id"])
        label = claims.get(claim_key(row.get("claim")))
        if reason not in allowed or not label or not observed_hint(row.get("text")):
            continue
        box = decode_box(row.get("bbox"), bbox_format)
        if box:
            result.append(dict(id=row["id"], claim=label, text=row["text"], bbox=box, reason=reason))
    return result


def observation_findings(review):
    pending = {c["label"] for c in review["checks"] if c["state"] == "uncertain"}
    if sign := review.get("signDetail"):
        fields = "、".join(sign["fields"])
        clue = finding("水泵接合器现场标志信息不全", "现场标志疑似漏标" + fields, sign["bbox"],
                       "sign_detail", sign["reference"])
        clue.update(category="标志信息不全", detail="现场标志可见，牌面未标明" + fields + "。",
                    action="核对该标志的" + fields + "，确认后补全。")
        yield clue
    advisory = review.get("advisory") or {}
    if advisory.get("state") == "uncertain":
        pending.add(advisory["label"])
    owners = {r["label"]: r.get("subjectBox") for r in review.get("evidenceIndex", [])}
    seen = set()
    for source, items in (("initial", review.get("observations", [])),
                          ("weak", review.get("weakObservations", [])),
                          ("followUp", review.get("followUp", {}).get("observed", []))):
        for fact in items:
            key, text = fact.get("claim"), fact.get("text")
            if key not in pending or not observed_hint(text):
                continue
            box = normalized_box(fact.get("bbox"))
            owner = owners.get(key)
            if not box or (owner and not same_subject(box, owner)):
                continue
            if (key, text) in seen:
                continue
            seen.add((key, text))
            clue = finding(key, text, box, source, fact["id"])
            if source == "weak" and fact.get("reason") == "tinted_slots":
                clue["action"] = "请从侧面核对探测器外缘，确认进烟孔前是否还有独立罩层。"
            if source == "weak" and fact.get("reason") == "pin_gap":
                clue["action"] = "请核对压把两侧，确认保险销是否穿过锁定孔。"
            if source == "weak" and fact.get("reason") == "small_dial_clue":
                clue["action"] = "请正对表盘近拍，核对指针尖端所在色区。"
            if source == "weak" and fact.get("reason") == "main_crossbar":
                clue["action"] = "请现场核对该阀的开度指示和相连管段。"
            if source == "weak" and fact.get("reason") == "branch_elbow":
                clue["action"] = "请从侧面核对延迟器下方的阀轴、手柄与开度指示。"
            if source == "weak" and fact.get("reason") == "branch_offset":
                clue["action"] = "请从侧面同框拍清阀轴、手柄末端和两端接管。"
            yield clue
    for row in review.get("components", []):
        clue = row.get("observationRisk")
        if clue and row.get("state") == "uncertain":
            item = finding(row["name"] + "外观", clue["text"], clue["bbox"], "component", row["id"])
            if row.get("reason") == "unverified_closure":
                item["action"] = "请现场检查箱门能否闭合，核对铰链和门锁。"
            yield item


def finding(label, text, box, source, ref):
    return dict(label=label, category="疑似异常", description=text.rstrip("。") + "。",
                detail="", action="请现场核实该处，当前为疑似线索，尚未确认。",
                level="suspected", source=source, evidenceIds=[ref], bbox=box)
