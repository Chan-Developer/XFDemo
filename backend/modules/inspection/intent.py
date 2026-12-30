from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import asdict, dataclass
from typing import Any

from backend.modules.inspection import field_route
from backend.modules.inspection.availability import ComponentError, invoke_required
from backend.modules.inspection.ceiling_focus import (
    bind_views, companion_identity, companion_view, focus_messages, is_local_q4, nozzle_retry, select_views,
)
from backend.modules.inspection.ceiling_search import extra_view
from backend.modules.inspection.facility_checks import EXTENDED_TYPES
from backend.modules.inspection.utils import strip_reasoning, trim_output
from backend.modules.inspection.image_evidence import (
    cabinet_hydrant, candidate_regions, conflicting_facility_evidence, image_review_content, owns_region,
    review_box, same_subject,
)
from backend.modules.inspection.parser import extract_json_object


INSPECTION_TYPES = {
    "indoor_hydrant": "室内消火栓",
    "outdoor_hydrant": "室外消火栓",
    "fire_extinguisher": "灭火器",
    "unknown": "无法判断",
}



INTENT_PROMPT = """你是消防设施图片的对象分类器。
只根据当前图片中的主体设备判断检测分支，不要参考任何固定任务文案，不要做合规结论。

可选 inspection_type：
1. indoor_hydrant：室内消火栓箱内部或箱体外观，包括水带、水枪、栓口、箱门、标识等。
2. outdoor_hydrant：室外地上/地下消火栓、道路或室外场景中的消火栓本体。
3. fire_extinguisher：灭火器本体、压力表、喷管、压把、铅封等。
4. unknown：图片不具备判断条件，或不是上述消防设施。

输出严格 JSON，不要输出 Markdown：
{
  "inspection_type": "indoor_hydrant|outdoor_hydrant|fire_extinguisher|unknown",
  "confidence": 0.0,
  "scope_hint": "internal_components|appearance|outdoor|extinguisher|unknown",
  "evidence": "一句话说明你看到的关键对象"
}
"""

IMAGE_INTENT_MIN_CONFIDENCE = 0.65

CABINET_IDENTITY = """看原图和同一位置的局部。先沿每只手轮向下找阀体，数清真正能接水带的大口径自由端。
手轮、管弯头、小支阀不是额外的接入口。箱体内有独立栓阀、顶部手轮和侧向或正面出水口时，
核对是否为室内消火栓；水带、水枪可能缺失，不能据此排除。若为接合器须给出专用标志或独立接入结构。
区分证据不清则unknown。只返回JSON，以原图为准：
{"inspection_type":"indoor_hydrant|water_pump_connector|unknown","identity_status":"confirmed|uncertain",
"scope_hint":"internal_components","confidence":0.0,"evidence":"主体及位置",
"distinguishing_evidence":"箱体、手轮与出水口的连接关系","bbox_format":"norm1000","evidence_bbox":[左,上,右,下]}。
坐标为原图千分制整数，框住完整栓阀。"""

# 只在管网与接合器的证据冲突时使用。裁剪后的弯头容易被误读成带盖接口。
PIPE_IDENTITY = """从原图追踪阀门两侧的管路去向，区分在线控制部件和外接水带的末端。
先看管身是否连续穿过阀体，弯头末端是否通过一圈螺栓贴合在板壁、水箱或管道上。
连接在壁面上的法兰、弯头、穿墙套管不是接入水带的自由端。管网中段带扳柄、齿盘的蝶阀、
连续立管或通往水箱的管路选water_supply。外接水带的独立端口应朝向可接近空间，有独立接口端
或清晰专用标志，选water_pump_connector。不能只凭并排数量推断。证据不足选unknown。
请在区分依据中描述实际看到的连接关系。仅返回JSON：
{"inspection_type":"water_supply|water_pump_connector|unknown","identity_status":"confirmed|uncertain",
"scope_hint":"facility_checks","confidence":0.0,"evidence":"主体","distinguishing_evidence":"管路去向与端部结构",
"bbox_format":"norm1000","evidence_bbox":[左,上,右,下]}，全图千分制整数。"""


@dataclass(frozen=True)
class IntentResult:
    inspection_type: str
    confidence: float
    scope_hint: str
    evidence: str
    source: str
    raw_output: str = ""

    @property
    def display_name(self) -> str:
        return {**INSPECTION_TYPES, **EXTENDED_TYPES}.get(self.inspection_type, self.inspection_type)


def identity_conflict_note(review: dict) -> dict | None:
    """只用受控类别名解释冲突。标记是候选，不能替代主体确认或据此判合格。"""
    if review.get("error") != "unresolved_facility_conflict":
        return None
    conflict = review.get("conflict")
    if not isinstance(conflict, dict):
        return None
    candidate, initial = conflict.get("candidateType"), conflict.get("initialType")
    if candidate == "sprinkler" and initial == "unknown" and conflict.get("reviewedType") == "unknown":
        return {"reason": "疑似洒水喷头，支架和溅水盘未辨清，不能确认表面是否有覆盖物。",
                "advice": "请避开反光，从侧面近拍喷头支架、感温元件和溅水盘。"}
    names = {**INSPECTION_TYPES, **EXTENDED_TYPES, "fire_detector": "点型火灾探测器", "sprinkler": "洒水喷头"}
    if not all(isinstance(key, str) and key in names and key != "unknown" for key in (candidate, initial)):
        return None
    if initial == candidate:
        return {"reason": f"图中有疑似{names[candidate]}，但无法确认对应位置，未判定其状态。",
                "advice": "请将目标置于画面中心，近拍设备及安装位置。"}
    advice = "请近拍设备主体、标识和连接部位。"
    if {candidate, initial} == {"fire_detector", "sprinkler"}:
        advice = "请从斜侧面近拍设备，拍清侧面开孔、底座或喷头支架。"
    return {"reason": f"已定位到疑似{names[candidate]}，但无法与{names[initial]}区分，未判定其状态。",
            "advice": advice}


def explicit_intent(value: str | None) -> IntentResult | None:
    normalized = (value or "").strip().lower()
    aliases = {
        "indoor": "indoor_hydrant",
        "indoor_hydrant": "indoor_hydrant",
        "internal": "indoor_hydrant",
        "internal_components": "indoor_hydrant",
        "室内": "indoor_hydrant",
        "室内消火栓": "indoor_hydrant",
        "outdoor": "outdoor_hydrant",
        "outdoor_hydrant": "outdoor_hydrant",
        "室外": "outdoor_hydrant",
        "室外消火栓": "outdoor_hydrant",
        "fire_extinguisher": "fire_extinguisher",
        "extinguisher": "fire_extinguisher",
        "灭火器": "fire_extinguisher",
    }
    mapped = aliases.get(normalized)
    if not mapped:
        return None
    scope = {
        "indoor_hydrant": "internal_components",
        "outdoor_hydrant": "outdoor",
        "fire_extinguisher": "extinguisher",
    }.get(mapped, "unknown")
    return IntentResult(mapped, 1.0, scope, "用户显式指定检测类型", "explicit")


# 只有这些局部专项的所有检查项都强制绑定主体框；不允许把场景级判断套到第二个区域。
DETAIL_IDENTITIES = {
    "fire_detector": r"进烟孔|进烟口|感烟格栅",
    "sprinkler": r"溅水盘|感温元件|玻璃球|喷头支架",
    "emergency_lighting": r"应急双头灯|双头(?:式)?(?:消防)?应急(?:照明)?灯|出口标志|疏散指示|安全出口|应急照明标识",
}


def _specific_identity(branch, evidence, summary):
    uncertain = r"未见|不确定|疑似|可能|无法|看不清|没有|并非|不能确认|不具备|未发现|未标|未印|未写"
    if re.search(uncertain, evidence):
        return False
    if re.search(DETAIL_IDENTITIES[branch], evidence):
        return True
    if branch != "emergency_lighting":
        return False
    # 同一副设备的名称与结构可能分列两字段。名称只能辅助认灯，不作线路异常证据。
    summary = summary if isinstance(summary, str) else ""
    if re.search(uncertain, summary):
        return False
    detail = re.sub(r"\s+", "", evidence)
    twin = re.search(r"(?:两|2)个(?:独立|可调节?|可旋转)?的?(?:LED)?灯头", detail, re.I)
    marked = re.search(r"(?:标有|印有|写有|标注)\W?应急照明", detail)
    named = re.search(r"应急双头灯|双头(?:式)?(?:消防)?应急(?:照明)?灯", summary)
    # 两段描述必须来自同一个 secondary 对象，不从背景里的另一盏灯补证。
    if re.search(r"旁边|相邻|另一|其他灯|普通照明灯具", summary):
        return False
    controls = re.search(r"测试按钮|试验按钮|独立电源盒|应急电源", detail + "；" + summary)
    return bool(twin and (marked or (named and controls)))


def secondary_subject(primary, grounding, detections):
    extra = grounding.get("secondary")
    if primary not in DETAIL_IDENTITIES or not isinstance(extra, dict):
        return None
    branch = extra.get("inspection_type")
    evidence = extra.get("distinguishing_evidence")
    confidence = extra.get("confidence")
    if (not isinstance(branch, str) or branch not in DETAIL_IDENTITIES or branch == primary
            or extra.get("identity_status") != "confirmed" or type(confidence) not in (float, int)
            or not .8 <= confidence <= 1 or not isinstance(evidence, str)
            or not _specific_identity(branch, evidence, extra.get("evidence"))):
        return None
    box = review_box(extra.get("evidence_bbox"), extra.get("bbox_format", grounding.get("bbox_format")))
    anchor = grounding.get("evidence_bbox")
    if (not box or not anchor or same_subject(box, anchor) or same_subject(anchor, box)
            or conflicting_facility_evidence(branch, box, detections)):
        return None
    if branch == "emergency_lighting" and any(
            r["confidence"] >= .65 and same_subject(r["bbox"], box)
            and ("/洒水喷头/" in r["name"] or "/点型火灾探测器" in r["name"])
            for r in candidate_regions(detections)):
        return None
    return {"branch": branch, "bbox": box, "confidence": confidence, "identity": evidence[:100]}


def build_intent_messages(query: str, image: str | None, detections: dict | None = None) -> list[dict[str, Any]]:
    _ = query
    prompt = INTENT_PROMPT
    if os.getenv("YOLO_MODE", "legacy") == "unified":
        prompt = (
            "你是消防检查图片分类器。只根据原始图片判断主体设施或通道场景，不做合规判断。\n"
            "合法inspection_type与含义：" + json.dumps({**INSPECTION_TYPES, **EXTENDED_TYPES}, ensure_ascii=False)
            + "\n分类要求：室内消火栓是箱式消火栓及其内部部件，不以拍摄地点在室内外区分；"
            "室外消火栓是地上或地下室外式栓体；灭火器是便携或推车灭火器。"
            "evacuation_passage适用于楼梯、走廊、通道场景，包括被杂物占用的通道，"
            "不要求图中有独立消防设备；不得因只有通道而返回unknown。"
            "water_supply是消防泵、供水管路等设施，wet_alarm_valve是湿式报警阀及其附属仪表阀件。"
            "water_pump_connector是消防水泵接合器，可见并列的消防接口、连接主管及阀件，"
            "地上式外形可能与室外消火栓相似，不能仅凭红色、立柱或室外位置归为outdoor_hydrant。"
            "仔细阅读设备本身清晰可辨的名称标牌；与设备结构一致的‘水泵接合器’、"
            "‘喷淋水泵接合器’标识是water_pump_connector的直接类型证据。"
            "标牌不是合规必要条件，模糊文字不要猜读；无法区分接合器与消火栓时返回unknown。"
            "特别核对：低位并列双接口、汇入同一主管及手轮组合通常是接合器候选，"
            "不可仅因红色立柱套用室外消火栓类型；需结合整体结构确认。"
            "单立柱、侧面双口和顶部手轮也可能是接合器，不能因未见单独汇流主管而排除接合器；"
            "接口被盖帽盖住时不能声称已经看清内部螺纹或断定接口制式。"
            "water_supply还包括消防水泵控制柜和控制面板。清楚可见的‘1号泵/2号泵’、"
            "‘启动/停止’、‘手动/自动’与泵控制结构组合是供水控制候选。"
            "fire_alarm_controller需有报警主机身份依据（例如火警/故障/屏蔽分区与报警显示结构），"
            "仅有红色柜体、按钮、指示灯不能证明它是火灾报警控制器。"
            "探测器与照明灯必须按全图位置分别对应，不得把较大的吸顶灯当成小型探测器。"
            "主体选择：近景清晰拍摄的具体设备优先于背景环境；设备处于走廊、楼梯口或车库入口，"
            "不代表主体就是evacuation_passage。fire_door适用于以门扇、门框、闭门器为拍摄主体，"
            "且有防火门标识或其他清晰防火门证据的图片；门处于开启状态也不改变设备类别。"
            "普通门不能仅凭门扇或安全出口标志认定为防火门。"
            "sprinkler适用于喷头特写或以喷头为明确主体的图片；"
            "区分拍摄地点和检查对象：仰拍顶棚、画面没有可评估的地面通行带时，"
            "走廊只是背景。若原图或局部可辨认溅水盘、喷头支架等特征，"
            "即使很小也可选sprinkler，并仅圈出可辨认的那一个喷头。"
            "若画面明确展示通行路径及其空间，喷头只是背景，则选evacuation_passage；"
            "不能只凭顶棚上的点状物或YOLO标签改判喷头。"
            "透明箱门关闭仍是appearance，打开才是internal_components，不因看见内部组件改变开闭状态。"
            "多种主体无法确定或无关图片返回unknown，不要强行归入消火栓或灭火器。\n"
            '只输出JSON：{"inspection_type":"上述合法值", "confidence":0.0, '
            '"scope_hint":"internal_components|appearance|outdoor|extinguisher|facility_checks|unknown", '
            '"evidence":"一句话说明实际可见主体"}'
        )
        regions = candidate_regions(detections)
        if any(r["name"] == "消防供水设施/管网蝶阀" for r in regions):
            prompt += (
                "特别区分供水管网与接合器：追踪管道两端。穿墙或接水箱且上下连续、"
                "中间夹有法兰、齿盘和长柄蝶阀的直管属于water_supply。两根平行管不等于两只消防接口。"
                "必须看到用于外接水带的接口端、盖帽或清晰设备标识才能认接合器，不能把弯头、"
                "墙上套管或法兰螺栓当作接口。"
            )
        prompt += (
            '\n另外必须输出 identity_status（confirmed或uncertain）、evidence_bbox '
            '（主体在原图中的[x1,y1,x2,y2]千分制整数，0到1000，另给出"bbox_format":"norm1000"），'
            '以及 distinguishing_evidence（实际可见的区分依据）。'
            '接合器/室外消火栓、泵控制柜/报警控制器必须说明为何排除另一类型；'
            '不能区分则identity_status=uncertain并返回unknown。候选框标签只是提示，'
            '请逐一与原图核对，可以否定候选，不以置信度高低直接决定类别。'
            '注意顶棚上的红色件也可能是喷头玻璃球或保护帽。探测器须见感烟格栅、进烟孔等结构；'
            '喷头须见支架、溅水盘或感温元件。颜色和圆形轮廓不足以区分两者。'
            'emergency_lighting须见双头应急灯或清晰的疏散指示、应急照明标识，普通灯不算。'
            '仅当探测器、喷头、应急灯具中有两种明确可辨且位置分离，保留主要设备，'
            '另给secondary对象，包含同格式的inspection_type、identity_status、confidence、'
            'distinguishing_evidence及evidence_bbox（灯具包含进线口），否则省略secondary。'
        )
        if any("/点型火灾探测器" in r["name"] or "/洒水喷头/" in r["name"] for r in regions):
            prompt += (
                "先看第一张全图的顶棚和墙面交界，再核对局部：墙面带独立电源盒和两个可调灯头的"
                "双头应急灯与顶棚点型设备分别定位。只圈各自设备，不把普通吸顶灯或整条管线圈入。"
                "两者确实同框时将次设备写入secondary，否则secondary为null。"
            )
    if image and detections is not None:
        return [{"role": "user", "content": image_review_content(image, prompt, detections)}]
    parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    if image:
        parts.insert(0, {"type": "image_url", "image_url": {"url": image}})
    return [{"role": "user", "content": parts}]


def parse_intent_output(text: str) -> IntentResult | None:
    raw = trim_output(strip_reasoning(text or ""), 8000).strip()
    if not raw:
        return None
    candidate = re.sub(r"^```(?:json)?\s*", "", raw)
    candidate = re.sub(r"\s*```$", "", candidate).strip()
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start >= 0 and end > start:
        candidate = candidate[start : end + 1]
    try:
        data = json.loads(candidate)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    inspection_type = str(data.get("inspection_type") or "unknown").strip()
    allowed = {**INSPECTION_TYPES, **EXTENDED_TYPES} if os.getenv("YOLO_MODE", "legacy") == "unified" else INSPECTION_TYPES
    if inspection_type not in allowed:
        inspection_type = "unknown"
    try:
        confidence = float(data.get("confidence") or 0)
    except Exception:
        confidence = 0.0
    if not math.isfinite(confidence):
        confidence = 0.0
    scope_hint = str(data.get("scope_hint") or "unknown").strip()
    evidence = str(data.get("evidence") or "").strip()
    return IntentResult(inspection_type, max(0.0, min(confidence, 1.0)), scope_hint, evidence, "qwen_vl", raw)


def rule_based_intent(query: str, explicit_task: str | None = None) -> IntentResult:
    _ = query, explicit_task
    return IntentResult(
        "unknown",
        0.0,
        "unknown",
        "图像证据不足，禁止默认进入室内消火栓分支",
        "fallback",
    )


def _passage_is_visible(evidence: str) -> bool:
    """空地、桌椅间隙及顶棚不能单独证明主体是疏散通道。"""
    exit_sign = r"安全出口|疏散指示|出口指示|逃生指示|疏散标志"
    visible = re.sub(rf"(未见|没有|看不到|无)(明确|明显|清晰)?({exit_sign})", "", evidence)
    if re.search(exit_sign, visible) or re.search(r"楼梯间|疏散楼梯|楼梯平台", visible):
        return True
    if re.search(r"用餐区|餐厅|教室|客厅|办公室|会议室|桌椅", visible):
        return False
    if re.search(r"吊顶|顶棚|天花板", visible) and not re.search(r"地面|地板|路径|尽头|过道两侧", visible):
        return False
    return True


def _read_identity(model, messages, requires_grounding):
    response = invoke_required(model, messages)
    parsed = parse_intent_output(response.content)
    data = extract_json_object(response.content) or {}
    box = data.get("evidence_bbox")
    usage = dict(response.usage or {})
    # 不猜测像素框的单位。仅当已有可信分类、疑似漏填千分制声明时再读一次原图。
    retry = (requires_grounding and parsed is not None and parsed.inspection_type != "unknown"
             and parsed.confidence >= IMAGE_INTENT_MIN_CONFIDENCE
             and data.get("identity_status") == "confirmed" and "bbox_format" not in data
             and review_box(box, None) is None and review_box(box, "norm1000") is not None)
    if retry:
        messages[0]["content"].append({"type": "text", "text": (
            '重新从原图独立确认主体。请返回完整分类 JSON，必须明确写出 "bbox_format":"norm1000"，'
            'evidence_bbox 按原图千分制整数填写，不能使用像素。无法定位时返回 unknown。'
        )})
        second = invoke_required(model, messages)
        for key, value in (second.usage or {}).items():
            if isinstance(value, int):
                usage[key] = usage.get(key, 0) + value
        confirmed = parse_intent_output(second.content)
        reread = extract_json_object(second.content) or {}
        if (confirmed and confirmed.inspection_type == parsed.inspection_type
                and reread.get("bbox_format") == "norm1000"):
            response, parsed, data = second, confirmed, reread
    data["evidence_bbox"] = review_box(data.get("evidence_bbox"), data.get("bbox_format"))
    return parsed, data, response.content, usage, retry


def _small_nozzle_retry(detections, box):
    """首轮已圈定、但未认清的小目标。只允许一次同位置近看，不从整图挑别的主体。"""
    if not box or (box[2]-box[0]) * (box[3]-box[1]) > .04:
        return False
    strong = [r for r in candidate_regions(detections) if r["confidence"] >= .65]
    if not strong or any("/洒水喷头/" not in r["name"] for r in strong):
        return False
    hits = [r for r in strong if r["confidence"] >= .8
            and same_subject(box, r["bbox"]) and same_subject(r["bbox"], box)]
    return hits[0] if len(hits) == 1 else None


def resolve_intent(model: Any, query: str, image: str | None, explicit_task: str | None = None,
                   detections: dict | None = None) -> tuple[IntentResult, dict[str, Any]]:
    explicit = explicit_intent(explicit_task)
    if explicit:
        return explicit, {"latencyMs": 0, "usage": {}, "error": ""}

    started = time.perf_counter()
    unified = os.getenv("YOLO_MODE", "legacy") == "unified"
    if unified and image and detections is not None and field_route.enabled(model):
        regions = candidate_regions(detections, include_review=True, limit=None)
        task, call = field_route.select(model, image, regions[:64])
        branch = field_route.BRANCHES.get(task, task)
        hint = {"hydrant_case": "appearance", "indoor_hydrant": "internal_components",
                "outdoor_hydrant": "outdoor", "fire_extinguisher": "extinguisher",
                "unknown": "unknown"}.get(task, "facility_checks")
        # 主体位置取自完整候选集，不能因路由提示截断而误认为只有一台设备。
        return IntentResult(branch, 0., hint, field_route.SCOPES[task], "task_registry"), {
            "grounding": field_route.task_grounding(branch, regions) or call.get("grounding", {}),
            "fieldTask": task, "taskId": call["taskId"], "usage": call["usage"],
            "latencyMs": round(call["seconds"] * 1000), "error": ""}
    try:
        requires_grounding = unified
        q4 = requires_grounding and is_local_q4(model)
        supplement = extra_view(image, detections) if q4 else None
        focused = focus_messages(image, detections, supplement) if q4 else None
        parsed, grounding, raw, usage, retried = _read_identity(
            model, focused or build_intent_messages(query, image, detections), requires_grounding)
        if focused:
            if "views" in grounding:
                grounding = select_views(grounding, detections, supplement)
                parsed = parse_intent_output(json.dumps(grounding, ensure_ascii=False))
            else:
                bind_views(grounding, detections, supplement)
            if not grounding.get("evidence_bbox"):
                # 已否定的吊杆或灯具不能继续挤占第二次观察；仅提供全景，仍要求明确结构。
                parsed, grounding, raw, extra, retried = _read_identity(
                    model, build_intent_messages(query, image), requires_grounding)
                usage = {k: usage.get(k, 0) + extra.get(k, 0) for k in usage.keys() | extra.keys()}
                if parsed and parsed.inspection_type in {"fire_detector", "sprinkler"} and not _specific_identity(
                        parsed.inspection_type, str(grounding.get("distinguishing_evidence")), parsed.evidence):
                    grounding["identity_status"] = "uncertain"
        grounded = not requires_grounding or (
            grounding.get("identity_status") == "confirmed"
            and grounding["evidence_bbox"] is not None
            and isinstance(grounding.get("distinguishing_evidence"), str)
            and bool(grounding["distinguishing_evidence"].strip())
            and bool(parsed and parsed.evidence.strip())
            and (parsed.inspection_type != "evacuation_passage"
                 or _passage_is_visible(parsed.evidence + "。" + grounding["distinguishing_evidence"]))
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        retry_nozzle = (requires_grounding and parsed and parsed.inspection_type == "unknown"
                        and not retried and _small_nozzle_retry(detections, grounding.get("evidence_bbox")))
        if retry_nozzle or (parsed and parsed.inspection_type != "unknown"
                            and parsed.confidence >= IMAGE_INTENT_MIN_CONFIDENCE and grounded):
            competitor = "sprinkler" if retry_nozzle else conflicting_facility_evidence(
                parsed.inspection_type, grounding.get("evidence_bbox"), detections)
            if competitor:
                initial = parsed
                messages = build_intent_messages("", image, detections)
                messages[0]["content"].append({"type": "text", "text": (
                    f"存在主体身份冲突：第一次判断为{initial.inspection_type}，但同一区域存在"
                    f"{competitor}的成组组件候选。请重新看原图及局部，逐项核对两种身份。"
                    "不得仅因为候选标签而改判，也不得重复第一次判断作为证据。"
                    "供水管网与接合器冲突时，区分管道中段的蝶阀与向外开放供接水带的接口端。"
                    "单立柱、带盖侧接口、顶部手轮并不能单独排除水泵接合器；"
                    "盖帽遮住接口时不得臆测螺纹形式。不能凭空猜读标牌。"
                    "喷头与探测器冲突时，重新核对溅水盘、支架和格栅，不能把红色保护罩当成玻璃球。"
                    "若冲突类型同为fire_detector，则是位置冲突：第一次圈定的可能是灯具，"
                    "须重新核对较小探测器候选的原图位置，不能仍把大圆灯圈作探测器。"
                    "若确实支持候选类型，请给出可见区分依据及原图区域；否则返回unknown等待人工确认。"
                    "仍使用前述JSON结构。"
                )})
                if {initial.inspection_type, competitor} == {"water_pump_connector", "water_supply"}:
                    messages = [{"role": "user", "content": image_review_content(image, PIPE_IDENTITY)}]
                valve = None
                if competitor == "indoor_hydrant":
                    regions = [r for r in candidate_regions(detections) if r["confidence"] >= .65]
                    valve = cabinet_hydrant(regions, grounding["evidence_bbox"])
                    view = {"name": "阀体及端部", "bbox": valve}
                    messages = [{"role": "user", "content": image_review_content(
                        image, CABINET_IDENTITY, views=[view], close_up=True)}]
                nozzle = None
                if competitor == "sprinkler" and initial.inspection_type in {"water_supply", "unknown"}:
                    nozzle = retry_nozzle or next(
                        r for r in candidate_regions(detections)
                        if r["confidence"] >= .8 and "/洒水喷头/" in r["name"]
                        and (same_subject(r["bbox"], grounding["evidence_bbox"])
                             or same_subject(grounding["evidence_bbox"], r["bbox"])))
                    view = {"name": "末端结构", "bbox": nozzle["bbox"]}
                    prompt = (
                        "只核对局部图在原图中的这个位置。管道末端是洒水喷头，还是普通接头、阀门或其他设施？"
                        "逐项看溅水盘、喷头支架、感温元件，至少描述一项实际可见结构。涂层或包裹本身不能证明是喷头。"
                        "不要把整段管道或相邻目标框进来。无法辨认则unknown。仅返回JSON："
                        '{"inspection_type":"sprinkler|unknown","identity_status":"confirmed|uncertain",'
                        '"scope_hint":"facility_checks","confidence":0.0,"evidence":"实际看到的主体",'
                        '"distinguishing_evidence":"可见区分结构","bbox_format":"norm1000","evidence_bbox":[左,上,右,下]}，原图千分制。')
                    messages = [{"role": "user", "content": image_review_content(image, prompt, views=[view], close_up=True)}]
                    if q4 and retry_nozzle:
                        messages = nozzle_retry(image, nozzle["bbox"]) or messages
                if competitor == "fire_door":
                    messages[0]["content"].append({"type":"text","text":(
                        "只比较画面主体是近拍的门顶五金还是走廊全貌。逐一观察两侧闭门器、上框中央顺序器"
                        "及其与双扇门的连接。安全出口灯不是防火门证据。若画面重点是可确认的门组结构，"
                        "返回fire_door并框住整组门及上框；若明确拍摄通行路径，返回evacuation_passage。"
                        "若只是普通门或看不清则unknown。"
                    )})
                second = invoke_required(model, messages)
                resolved = parse_intent_output(second.content)
                second_grounding = extract_json_object(second.content) or {}
                second_grounding["evidence_bbox"] = review_box(
                    second_grounding.get("evidence_bbox"), second_grounding.get("bbox_format"))
                combined_usage = dict(usage)
                for key, value in (second.usage or {}).items():
                    if isinstance(value, int):
                        combined_usage[key] = combined_usage.get(key, 0) + value
                resolved_ok = (
                    resolved and (resolved.inspection_type == competitor
                                  or (competitor == "fire_door" and resolved.inspection_type == "evacuation_passage"
                                      and re.search("地面|通行路径|通行空间", resolved.evidence)))
                    and resolved.confidence >= IMAGE_INTENT_MIN_CONFIDENCE
                    and resolved.evidence.strip()
                    and second_grounding.get("identity_status") == "confirmed"
                    and second_grounding["evidence_bbox"] is not None
                    and isinstance(second_grounding.get("distinguishing_evidence"), str)
                    and second_grounding["distinguishing_evidence"].strip()
                    and (valve is None or (
                        owns_region(valve, second_grounding["evidence_bbox"])
                        and re.search("手轮|阀杆", second_grounding["distinguishing_evidence"])
                        and re.search("栓口|出水|接口", second_grounding["distinguishing_evidence"])))
                    and (nozzle is None or (
                        _specific_identity("sprinkler", second_grounding["distinguishing_evidence"], resolved.evidence)
                        and same_subject(second_grounding["evidence_bbox"], nozzle["bbox"])
                        and same_subject(nozzle["bbox"], second_grounding["evidence_bbox"])))
                    and (not conflicting_facility_evidence(resolved.inspection_type, second_grounding.get("evidence_bbox"), detections)
                         or (competitor == "fire_door" and resolved.inspection_type == "evacuation_passage"))
                    and (competitor != "fire_door" or resolved.inspection_type != "fire_door"
                         or _confirmed_door(resolved, second_grounding, detections))
                )
                meta = {"latencyMs": int((time.perf_counter() - started) * 1000), "usage": combined_usage,
                        "error": "" if resolved_ok else "unresolved_facility_conflict",
                        "conflict": {"initialType": initial.inspection_type, "candidateType": competitor,
                                     "reviewedType": resolved.inspection_type if resolved else "unknown"},
                        "grounding": {"bbox": second_grounding.get("evidence_bbox"),
                                      "distinguishingEvidence": second_grounding.get("distinguishing_evidence")}}
                if resolved_ok:
                    return resolved, meta
                return IntentResult("unknown", 0.0, "unknown", "设施类型证据相互冲突，需补拍标牌或完整主体后确认", "image_conflict"), meta
            secondary = secondary_subject(parsed.inspection_type, grounding, detections)
            audit = {}
            if focused and not supplement and not secondary:
                # 仅在混合候选漏掉一种时补认一次。使用独立裁片，不重做已确认的主设备。
                view = companion_view(image, detections, parsed.inspection_type, grounding["evidence_bbox"])
                if view:
                    audit, messages = view
                    answer = invoke_required(model, messages)
                    for key, value in (answer.usage or {}).items():
                        if isinstance(value, int):
                            usage[key] = usage.get(key, 0) + value
                    row = companion_identity(extract_json_object(answer.content), audit["bbox"])
                    secondary = secondary_subject(parsed.inspection_type, dict(grounding, secondary=row), detections)
                    audit["status"] = "confirmed" if secondary else "unconfirmed"
                    latency_ms = int((time.perf_counter() - started) * 1000)
            return parsed, {"latencyMs": latency_ms, "usage": usage, "error": "", "formatRetry": retried,
                            "secondary": secondary,
                            "grounding": {"bbox": grounding.get("evidence_bbox"),
                                          **({"companion": audit} if audit else {}),
                                          **({"view": grounding["view"]} if focused and "view" in grounding else {}),
                                          **({"supplementalView": supplement} if supplement and focused else {}),
                                          "distinguishingEvidence": grounding.get("distinguishing_evidence")}}
        unknown = IntentResult(
            "unknown",
            parsed.confidence if parsed else 0.0,
            "unknown",
            (parsed.evidence if parsed else "") or "图像对象分类置信度不足",
            "qwen_vl",
            parsed.raw_output if parsed else "",
        )
        # 门扇形态明确不代表防火属性明确；只传递原图定位，不改变主体分类。
        candidate = {}
        if (q4 and not grounded and parsed and parsed.confidence >= IMAGE_INTENT_MIN_CONFIDENCE
                and grounding.get("inspection_type") in ("unknown", "fire_door")
                and grounding.get("identity_status") == "uncertain" and grounding.get("evidence_bbox")):
            location = dict(bbox=grounding["evidence_bbox"], evidence=parsed.evidence)
            if re.search(r"(双开|双扇|两扇)[^，。；]{0,8}门", parsed.evidence):
                candidate["doorCandidate"] = location
            elif re.search("入口|门口|出入口|门洞", parsed.evidence):
                # 入口不等于双扇防火门，只允许核对门板实物破损。
                candidate["doorCandidate"] = dict(location, edgeOnly=True)
        return unknown, {
            **candidate,
            "latencyMs": latency_ms,
            "usage": usage, "formatRetry": retried,
            "error": "missing_identity_evidence" if not grounded else "low_confidence_or_unknown",
            "rawOutput": trim_output(strip_reasoning(raw), 800),
        }
    except ComponentError:
        raise
    except Exception as exc:
        unknown = IntentResult(
            "unknown",
            0.0,
            "unknown",
            "图像对象分类服务异常，未强行选择检测分支",
            "qwen_vl_error",
        )
        return unknown, {
            "latencyMs": int((time.perf_counter() - started) * 1000),
            "usage": {},
            "error": str(exc),
        }


def _confirmed_door(resolved, grounding, detections):
    evidence = resolved.evidence + "。" + grounding["distinguishing_evidence"]
    if re.search("无法|疑似|可能|未见顺序器|不确定|看不清", evidence):
        return False
    return ("闭门器" in evidence and "顺序器" in evidence
            and conflicting_facility_evidence("evacuation_passage", grounding["evidence_bbox"], detections) == "fire_door")


def intent_trace_payload(intent: IntentResult, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = asdict(intent)
    payload["displayName"] = intent.display_name
    payload.update(meta or {})
    return payload
