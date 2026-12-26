"""Review the image independently and render only linked, validated observations.

Coordinates are audit anchors, not proof that a VLM observation is correct.
Malformed/incomplete reviews cannot silently restore the draft's verdict.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import BoundedSemaphore
from time import perf_counter
from typing import Any

from backend.modules.inspection.availability import LOCAL, ComponentError, invoke_required
from backend.modules.inspection.check_plan import build_check_plan, check_questions, inapplicable_fact
from backend.modules.inspection.detail_reads import probe_alarm, probe_pressure
from backend.modules.inspection.evidence_summary import render_evidence
from backend.modules.inspection.facility_checks import EXTENDED_TERMS, EXTENDED_TYPES, PIN, REVIEW_FOCUS, WIRING
from backend.modules.inspection.focused_review import review_gaps
from backend.modules.inspection.labels import OUTDOOR_ACCESS, OUTDOOR_BODY, OUTDOOR_DAMAGE, OUTDOOR_MARK
from backend.modules.inspection.visual_claims import (
    COVER, CYLINDER, DETAIL_SCOPES, DIAL_PROMPT, INSTRUCTION, MOUNT, PANEL, PRESSURE, SPRINKLER,
    cylinder_defects, matches_claim, opposes_claim, verifies_dial,
)
from backend.modules.inspection.image_evidence import (
    candidate_regions, conflicting_facility_evidence, dial_crops, image_review_content, inspection_focus,
    normalized_box, review_box, same_subject,
)
from backend.modules.inspection.parser import extract_json_object, labels_from_report
from backend.modules.inspection.screening import maintenance_notes
from backend.modules.inspection.supply_states import STATE_PARTS, read_states, review_states
from backend.modules.inspection.water_supply import (
    INVENTORY, RULES as SUPPLY_RULES, RUST, grounded_supply, supply_regions,
)


# Require the cited observation to actually concern the checked component.
# In particular, a hose reel's soft tube is not evidence of a fire hose.
TARGET_TERMS = {
    PIN: (("保险销", "保险栓", "销孔", "保险装置"),),
    **EXTENDED_TERMS,
    "室内消火栓手轮缺失": (("手轮",),),
    "室内消火栓栓口方向错误": (("栓口", "接口", "出水口"),),
    "室内消火栓无消防水带": (("水带",),),
    "室内消火栓无消防水枪": (("水枪",),),
    "室内消火栓消防接口缺失": (("接口", "栓口", "出水口"),),
    "消防软管卷盘供水管道折弯严重": (("软管", "供水管"),),
    "室内消火栓无箱体": (("箱体", "箱壁", "箱底"),),
    "室内消火栓箱锈蚀": (("箱",), ("锈", "腐蚀")),
    "室内消火栓箱门缺失": (("箱门", "门体", "门板"),),
    "室内消火栓箱门未清晰标注中文“消火栓”字样": (("箱门", "门面"), ("标识", "字样", "文字")),
    "室内消火栓箱门标识模糊": (("箱门", "门面"), ("标识", "字样", "文字")),
    "室内消火栓箱体或箱门被物品遮挡": (("箱",), ("遮挡", "挡住", "阻挡")),
    INSTRUCTION: (("操作说明", "使用说明", "说明图", "操作步骤", "使用方法"),),
    OUTDOOR_BODY: (("栓体", "消火栓"),),
    OUTDOOR_ACCESS: (("消火栓", "栓体"), ("遮挡", "圈占", "通道", "阻挡", "路径", "障碍物")),
    OUTDOOR_DAMAGE: (("栓体", "消火栓"),),
    OUTDOOR_MARK: (("标识", "铭牌", "字样"),),
    "灭火器缺失或数量不足": (("灭火器",),),
    "灭火器压力指示异常": (("表盘", "指针", "压力"),),
    "灭火器压力指示器不可辨": (("表盘", "指针", "压力"),),
    "灭火器喷管或压把缺失损坏": (("喷管", "压把"),),
    "灭火器瓶体明显破损或锈蚀": (("瓶体", "筒体"),),
    "灭火器被遮挡或取用受限": (("灭火器",), ("遮挡", "取用", "通道", "阻挡")),
}


def _small_detail_limit(allowed, detections, anchor):
    """只有已确认主体且原图尺寸已知时，才用主体像素限制小目标细节判定。"""
    width, height = detections.get("imageWidth"), detections.get("imageHeight")
    if not anchor or not width or not height or not {SPRINKLER, COVER, MOUNT}.intersection(allowed):
        return None
    marker = "/洒水喷头/" if SPRINKLER in allowed else "/点型火灾探测器"
    # 同一部位双向重合，避免拿相邻的小目标限制当前主体。定位只能限制读数，不能直接判定异常。
    boxes = [anchor] + [r["bbox"] for r in candidate_regions(detections) if marker in r["name"]
                        and same_subject(r["bbox"], anchor) and same_subject(anchor, r["bbox"])]
    for x, y, right, bottom in boxes:
        w, h = (right - x) * width, (bottom - y) * height
        if min(w, h) < 32:
            return {"reason": "insufficient_original_detail_pixels", "width": round(w), "height": round(h)}
    return None


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", value).strip()[:300] if isinstance(value, str) else ""


PRESENCE_TARGETS = {
    OUTDOOR_BODY: "室外消火栓/消火栓栓体",
    PIN: "灭火器/保险装置",
    "室内消火栓无消防水带": "室内消火栓/消防水带",
    "室内消火栓无消防水枪": "室内消火栓/消防水枪",
    "室内消火栓手轮缺失": "室内消火栓/消火栓手轮",
    "室内消火栓消防接口缺失": "室内消火栓/消防接口",
    "室内消火栓箱门缺失": "室内消火栓/消火栓箱门",
    "室内消火栓无箱体": "室内消火栓/消火栓箱体",
}


def _linked_details(label, state, facts, regions, detections):
    """同一位置的强定位只用来排查矛盾，不单独据此宣布正常或缺失。"""
    if state == "supported" and label in PRESENCE_TARGETS:
        return [o for o in facts if not any(
            r["name"] == PRESENCE_TARGETS[label] and same_subject(r["bbox"], o["bbox"])
            for r in regions
        )]
    marker = {PRESSURE: "灭火器/压力指示器", PANEL: "/报警控制器显示器",
              MOUNT: "/点型火灾探测器", COVER: "/点型火灾探测器", SPRINKLER: "/洒水喷头/"}.get(label)
    if not marker:
        return facts
    width, height = detections.get("imageWidth", 0), detections.get("imageHeight", 0)
    boxes = [r["bbox"] for r in regions if marker in r["name"]]
    if label == PRESSURE:
        # 近拍大表盘可直接辨色；小表盘不接受只说“指针在绿色”的笼统读数。
        facts = [o for o in facts if o["kind"] == "reading" and (
            re.search(r"(?:[0-9一二三四五六七八九十两]+点(?:钟)?|[0-9]+时方向)", o["text"])
            or (o["bbox"][2] - o["bbox"][0] >= .25 and o["bbox"][3] - o["bbox"][1] >= .25))]
    if not boxes:
        return facts

    def matches(o, box):
        if width and height:
            w, h = (box[2] - box[0]) * width, (box[3] - box[1]) * height
            if min(w, h) < 32 or (label == PANEL and w < 96):
                return False
        return same_subject(o["bbox"], box)

    grounded = [o for o in facts if any(matches(o, box) for box in boxes)]
    if state == "refuted" and label == PRESSURE:
        # 一张图多个表盘时，不能让同一读数替第二个表盘作证。
        if len(grounded) < len(boxes) or not all(any(matches(o, b) for o in grounded) for b in boxes):
            return []
    return grounded


def _conflicts(label, state, fact, others):
    for other in others:
        if other is fact or not (same_subject(other["bbox"], fact["bbox"]) or same_subject(fact["bbox"], other["bbox"])):
            continue
        if all(any(t in other["text"] for t in group) for group in TARGET_TERMS[label]):
            if opposes_claim(label, state, other, fact):
                return True
    return False


def _presence_reference(label, observations, regions):
    """仅修复在位观察的错引。类别一致、双方定位相符、文字明确，三项缺一不可。"""
    for fact in observations:
        if fact["kind"] != "visual" or not any(t in fact["text"] for t in TARGET_TERMS[label][0]):
            continue
        if not matches_claim(label, "refuted", fact):
            continue
        if any(r["name"] == PRESENCE_TARGETS[label]
               and same_subject(fact["bbox"], r["bbox"]) and same_subject(r["bbox"], fact["bbox"])
               for r in regions):
            return fact
    return None


ONSITE_ONLY = {
    WIRING, "疏散通道被占用堵塞", "水泵接合器操作区域被遮挡", "水泵接合器现场标志缺失",
    "灭火器被遮挡或取用受限", "室外消火栓被遮挡或圈占", "室内消火栓箱体或箱门被物品遮挡",
    *SUPPLY_RULES,
}


def validate_evidence(data: Any, allowed: list[str], detections: dict, *, prior=()) -> dict:
    data = data if isinstance(data, dict) else {}
    primary = normalized_box(detections.get("subjectBox"))
    anchors = detections.get("checkAnchors", {})
    candidates = [r for r in candidate_regions(detections) if r["confidence"] >= 0.65]
    limits = {}
    for label in allowed:
        limit = _small_detail_limit([label], detections, anchors.get(label, primary))
        if limit:
            limits[label] = limit
    observations, rejected, seen = {}, [], set()
    rows = data.get("observations")
    for row in (rows if isinstance(rows, list) else [])[:16]:
        if not isinstance(row, dict):
            continue
        key, text = _text(row.get("id")), _text(row.get("text"))
        box = review_box(row.get("bbox"), data.get("bbox_format"))
        reason = ""
        if not key or key in seen or not text or not box:
            reason = "missing_or_invalid_visual_anchor"
        elif not isinstance(row.get("kind"), str) or row["kind"] not in {"visual", "reading", "absence"}:
            reason = "invalid_observation_kind"
        elif any(term in text for term in ("锈死", "功能正常", "启闭正常", "符合规范", "合格", "齐全", "应当", "必须", "建议", "YOLO", "候选框", "模型")) or (
            "运行正常" in text and not (row.get("kind") == "reading" and re.search(r"显示|屏幕", text))
        ):
            reason = "non_visual_claim"
        elif re.search(r"指针|读数|压力正常|压力异常|绿色区|红色区|黄色区", text) and row.get("kind") != "reading":
            reason = "reading_requires_readability_evidence"
        elif re.search(r"\d+(?:\.\d+)?\s*(?:cm|厘米|毫米|米)", text, re.I):
            reason = "unmeasured_distance"
        elif row.get("kind") == "reading" and row.get("readable") is not True:
            reason = "unreadable_detail"
        elif row.get("kind") == "reading" and re.search(r"指针|压力|绿色区|红色区|黄色区", text) and not (
            (box[2] - box[0]) * detections.get("imageWidth", 0) >= 32
            and (box[3] - box[1]) * detections.get("imageHeight", 0) >= 32
        ):
            reason = "insufficient_original_reading_pixels"
        elif "缺失" in re.sub(r"(?:未见|未发现|无|未)(?:明显)?(?:断裂或)?缺失", "", text) and row.get("kind") != "absence":
            reason = "absence_requires_complete_view"
        elif row.get("kind") == "absence" and row.get("coverage_complete") is not True:
            reason = "incomplete_view_cannot_prove_absence"
        elif re.search(r"取用|通道|周边环境|摆放位置", text) and data.get("capture_context") != "onsite":
            reason = "onsite_context_not_confirmed"
        elif (colors := re.search(r"^(红|黑|白|灰|蓝|黄|绿|银)色[^，；。]*?[，,].*?呈(红|黑|白|灰|蓝|黄|绿|银)色", text)) and colors[1] != colors[2]:
            reason = "contradictory_appearance_claim"
        if key in seen:
            observations.pop(key, None)
        seen.add(key)
        if reason:
            rejected.append({"id": key, "reason": reason})
        else:
            observations[key] = {"id": key, "text": text, "bbox": box, "kind": row["kind"],
                                 "readable": row.get("readable") is True,
                                 "coverage_complete": row.get("coverage_complete") is True}

    checks = {}
    duplicate_checks, conflicts, relinked = set(), [], []
    rows = data.get("checks")
    for row in (rows if isinstance(rows, list) else []):
        if not isinstance(row, dict) or not isinstance(row.get("label"), str) or row["label"] not in allowed:
            continue
        label = row["label"]
        # 共享一次推理，但主、次设备的定位、像素门槛和证据不能互用。
        anchor = anchors.get(label, primary)
        regions = [r for r in candidates if not anchor or same_subject(r["bbox"], anchor)]
        if label in checks:
            duplicate_checks.add(label)
        refs = row.get("evidence_ids")
        linked = [observations[k] for k in dict.fromkeys(k for k in refs if isinstance(k, str))
                  if k in observations] if isinstance(refs, list) else []
        state = row.get("state")
        if state == "not_applicable":
            fact = inapplicable_fact(label, linked, detections, data, [*prior, *observations.values()])
            if fact and (not anchor or same_subject(fact["bbox"], anchor)):
                checks[label] = {"label": label, "state": state, "evidence_ids": [fact["id"]]}
            else:
                rejected.append({"label": label, "reason": "unproven_non_applicability"})
            continue
        valid = bool(linked) and len(linked) == len(refs) and isinstance(state, str) and state in {"supported", "refuted"}
        terms = TARGET_TERMS.get(label, ())
        # A reading or empty region for a different component cannot qualify
        # an otherwise unrelated visual observation in the same list of refs.
        relevant = [o for o in linked if all(any(term in o["text"] for term in group) for group in terms)]
        relevant = [o for o in relevant if matches_claim(label, state, o)]
        if state == "refuted" and label in PRESENCE_TARGETS and (not valid or not relevant):
            fact = _presence_reference(label, observations.values(), regions)
            if fact:
                relevant, valid = [fact], True
                relinked.append(label)
        if anchor and label in {COVER, MOUNT, SPRINKLER, PRESSURE, PANEL, PIN, WIRING, OUTDOOR_BODY}:
            relevant = [o for o in relevant if same_subject(o["bbox"], anchor)]
        if label == WIRING:
            valid = valid and bool(anchor)
        if label == PIN and state == "supported":
            valid = valid and bool(anchor) and any(
                min((o["bbox"][2]-o["bbox"][0]) * detections.get("imageWidth", 0),
                    (o["bbox"][3]-o["bbox"][1]) * detections.get("imageHeight", 0)) >= 32
                for o in relevant if o["kind"] == "absence")
        if label in {COVER, MOUNT, SPRINKLER}:
            target = "sprinkler" if label == SPRINKLER else "fire_detector"
            relevant = [o for o in relevant if not conflicting_facility_evidence(target, o["bbox"], detections)]
        relevant = _linked_details(label, state, relevant, regions, detections)
        if label in SUPPLY_RULES:
            relevant = grounded_supply(label, state, relevant, detections.get("supplyRegions", []))
        if label in {SPRINKLER, COVER, MOUNT} and detections.get("imageWidth") and detections.get("imageHeight"):
            # 局部特写放大后并不会增加原始像素。
            relevant = [o for o in relevant
                        if (o["bbox"][2] - o["bbox"][0]) * detections["imageWidth"] >= 32
                        and (o["bbox"][3] - o["bbox"][1]) * detections["imageHeight"] >= 32]
        if label in limits:
            relevant = []
        valid = valid and bool(relevant)
        if state == "supported" and ("缺失" in label or "无消防" in label or "无箱体" in label or "数量不足" in label) and not (
            label == "灭火器喷管或压把缺失损坏" and any(
                o["kind"] == "visual" and re.search(r"断裂|破损|折断|脱落", o["text"]) for o in relevant)
        ):
            valid = valid and row.get("coverage_complete") is True and any(o["kind"] == "absence" for o in relevant)
        if label in {PANEL, "消防泵控制柜处于手动状态"}:
            valid = valid and any(o["kind"] == "reading" and o["readable"] for o in relevant)
        if label in ONSITE_ONLY:
            valid = valid and data.get("capture_context") == "onsite"
        if label == PRESSURE:
            valid = valid and row.get("readable") is True and any(o["kind"] == "reading" and o["readable"] for o in linked)
            # A tiny original dial cannot become readable by enlarging a crop.
            width, height = detections.get("imageWidth", 0), detections.get("imageHeight", 0)
            valid = valid and any(
                (o["bbox"][2] - o["bbox"][0]) * width >= 32
                and (o["bbox"][3] - o["bbox"][1]) * height >= 32
                for o in relevant if o["kind"] == "reading"
            )
        if label == "灭火器压力指示器不可辨" and state == "supported":
            valid = False  # Insufficient evidence is not a confirmed equipment defect.
        if valid and any(_conflicts(label, state, fact, observations.values()) for fact in relevant):
            conflicts.append(label)
            valid = False
        checks[label] = {"label": label, "state": state if valid else "uncertain",
                         "evidence_ids": [o["id"] for o in relevant] if valid else []}
    for label in allowed:
        if label not in checks or label in duplicate_checks:
            checks[label] = {"label": label, "state": "uncertain", "evidence_ids": []}
    # 操作说明仅作建议，不能单独判不合格，也不阻断其他项目的结论。
    advisory = checks.pop(INSTRUCTION, {})
    suggestions = ["建议补充或更新箱门操作说明。"] if advisory.get("state") == "supported" else []
    review = {"observations": list(observations.values()), "checks": list(checks.values()),
              "suggestions": suggestions, "advisory": advisory, "rejected": rejected, "conflicts": conflicts,
              "relinked": relinked,
              "scopeComplete": data.get("scope_complete") is True,
              "captureContext": data.get("capture_context") if data.get("capture_context") in ("onsite", "product", "unknown") else "unknown"}
    if limits:
        review["detailLimit"] = next(iter(limits.values()))
        review["detailLimits"] = limits
    _conclude(review, data.get("scope_complete"))
    return review


def _conclude(review, coverage):
    checks = review["checks"]
    review["notApplicable"] = [c["label"] for c in checks if c["state"] == "not_applicable"]
    checks = [c for c in checks if c["state"] != "not_applicable"]
    review["labels"] = [c["label"] for c in checks if c["state"] == "supported"]
    review["uncertain"] = [c["label"] for c in checks if c["state"] == "uncertain"]
    # 一次局部补核不能把未拍全的设备升级为整机合格。
    local = (coverage is False and review["captureContext"] == "onsite"
             and {c["label"] for c in checks} in DETAIL_SCOPES)
    clear = (checks and not review["uncertain"] and review["observations"]
             and (coverage is True or local) and review["captureContext"] != "product")
    review["verdict"] = "不合规" if review["labels"] else ("合规" if clear else "无法判断")
    review["detailOnly"] = local and review["verdict"] == "合规"


DOUBLE_CHECK = {CYLINDER, RUST, OUTDOOR_DAMAGE}


def _resolve_gaps(model, image, branch, scope, review, detections, usage, coverage):
    # 易混淆的污渍、掉漆与锈蚀在同一轮补核中反查，不向复核者展示首轮结论。
    first_damage = {}
    for check in review["checks"]:
        if check["label"] in DOUBLE_CHECK and check["state"] == "supported":
            first_damage[check["label"]] = [o for o in review["observations"] if o["id"] in check["evidence_ids"]]
            check.update(state="uncertain", evidence_ids=[])
    if first_damage:
        _conclude(review, coverage)
    # 补核沿用同一张原图和首轮现场属性。不可改变的约束不再耗费一次推理，仍保留未决状态。
    skipped = {}
    for label in review["uncertain"]:
        if label in review.get("detailLimits", {}):
            skipped[label] = "insufficient_original_detail_pixels"
        elif label in ONSITE_ONLY and review["captureContext"] != "onsite":
            skipped[label] = "onsite_context_not_confirmed"
    pending = [label for label in review["uncertain"] if label not in skipped]
    trace = review["followUp"] = {"requested": pending, "skipped": skipped, "resolved": [], "conflicts": []}
    if not pending:
        return
    items = [item for item in review["checkPlan"]["items"] if item["label"] in pending]
    data, extra = review_gaps(model, image, scope, branch, items, detections)
    for key, value in (extra or {}).items():
        if isinstance(value, (int, float)):
            usage[key] = usage.get(key, 0) + value
    if first_damage:
        trace["initialDamageIds"] = [o["id"] for group in first_damage.values() for o in group]
    if data is None:
        trace["error"] = "invalid_follow_up_json"
        return
    # 锁定首轮场景和完整性，禁止局部图自认现场。只替换未决项，保留首轮证据。
    data["capture_context"] = review["captureContext"]
    data["scope_complete"] = coverage
    checked = validate_evidence(data, pending, detections, prior=review["observations"])
    trace["rejected"] = checked["rejected"]
    trace["conflicts"] = list(checked["conflicts"])
    facts = {o["id"]: o for o in checked["observations"]}
    replacements = {c["label"]: c for c in checked["checks"] if c["state"] != "uncertain"}
    used = {o["id"] for o in review["observations"]}
    for check in review["checks"]:
        label = check["label"]
        if label not in replacements:
            continue
        updated = replacements[label]
        fact = facts[updated["evidence_ids"][0]]
        # 首轮虽未形成有效判定，同一部位已有相反事实时也不可用补核强行翻案。
        if label in review["conflicts"] or (updated["state"] != "not_applicable" and
                _conflicts(label, updated["state"], fact, review["observations"])):
            trace["conflicts"].append(label)
            trace.setdefault("disputed", []).append({"label": label, "observation": fact})
            continue
        if label in DOUBLE_CHECK and updated["state"] == "supported":
            defects = cylinder_defects(fact["text"])
            # 仅复核新增的锈蚀或凹陷不能单独进入结果；同一位置、同一损伤类型才可采纳。
            if not any(defects and defects == cylinder_defects(o["text"])
                       and (same_subject(o["bbox"], fact["bbox"]) or same_subject(fact["bbox"], o["bbox"]))
                       for o in first_damage.get(label, [])):
                trace["conflicts"].append(label)
                trace.setdefault("disputed", []).append({"label": label, "observation": fact})
                continue
        key = fact["id"]
        while key in used:
            key = "_" + key
        used.add(key)
        review["observations"].append({**fact, "id": key})
        check.update(state=updated["state"], evidence_ids=[key])
        trace["resolved"].append(label)
    _conclude(review, coverage)


def _verify_dials(model, image, review, detections, usage):
    check = next((c for c in review["checks"] if c["label"] == PRESSURE), None)
    if not check or check["state"] == "uncertain":
        return
    facts = [o for o in review["observations"] if o["id"] in check["evidence_ids"]]
    regions = [r for r in candidate_regions(detections)
               if r["name"] == "灭火器/压力指示器" and r["confidence"] >= .65
               and any(same_subject(o["bbox"], r["bbox"]) for o in facts)]
    # 限制单次上传的额外开销；多表不能只看一只就排除全图风险。
    verified, trace = set(), []
    for box, url in dial_crops(image, regions[:3]):
        response = invoke_required(model, [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": DIAL_PROMPT},
        ]}], LOCAL)
        for key, value in (response.usage or {}).items():
            if isinstance(value, (int, float)):
                usage[key] = usage.get(key, 0) + value
        detail = extract_json_object(response.content)
        hit = next((o for o in facts if o["id"] not in verified and same_subject(o["bbox"], box)
                    and verifies_dial(detail, o["text"])), None)
        if hit:
            verified.add(hit["id"])
        trace.append({"bbox": box, "confirmed": bool(hit)})
    review["dialCrossCheck"] = trace
    if not verified or (check["state"] == "refuted" and len(verified) != len(facts)):
        check.update(state="uncertain", evidence_ids=[])
        review["uncertain"].append(PRESSURE)
        review["labels"] = [label for label in review["labels"] if label != PRESSURE]
        review["verdict"] = "不合规" if review["labels"] else "无法判断"
    else:
        check["evidence_ids"] = [o["id"] for o in facts if o["id"] in verified]


_extra_slot = BoundedSemaphore(1)


@contextmanager
def _prefetch_states(enabled, model, image, detections):
    """同一后端进程最多追加一条并行请求；有其他任务占用时改走原来的串行读数。"""
    if not enabled or not _extra_slot.acquire(blocking=False):
        yield None
        return
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            yield executor.submit(read_states, model, image, detections)
    finally:
        _extra_slot.release()


def _elapsed_ms(start):
    return round((perf_counter() - start) * 1000)


def review_image_evidence(model: Any, image: str, branch: str, scope: str,
                          draft: str, detections: dict, observation_only: bool = False,
                          *, detail_model: Any = None, parallel_states=False, secondary=None) -> tuple[str, str, dict, dict]:
    started = perf_counter()
    inventory_usage, timing = {}, {}
    if branch == "water_supply" and not observation_only:
        # 泵房与泵柜共用一个大类。先在原图确认可见部位，不能直接下发整类问题。
        discovery = invoke_required(model, [{"role": "user", "content": image_review_content(image, INVENTORY)}])
        regions = supply_regions(extract_json_object(discovery.content))
        detections = {**detections, "supplyRegions": regions}
        inventory_usage = discovery.usage or {}
        timing["inventory"] = _elapsed_ms(started)
        if not regions:
            review = validate_evidence({}, [], detections)
            review.update(checkPlan={"branch": branch, "scope": scope, "items": []},
                          supplyRegions=[], timingMs=timing)
            structured, public = render_evidence(review, scope)
            return structured, public, review, inventory_usage
    detections = inspection_focus(detections, branch)
    plan = [] if observation_only else build_check_plan(branch, scope, detections)
    if secondary and not observation_only:
        other = secondary["branch"]
        box = secondary["bbox"]
        extra = build_check_plan(other, EXTENDED_TYPES[other], {**detections, "subjectBox": box})
        detections = {**detections, "secondary": secondary,
                      "checkAnchors": {item["label"]: box for item in extra}}
        scope += "、" + EXTENDED_TYPES[other]
        plan.extend({**item, "subjectBox": box} for item in extra)
    # 状态由独立读数判定，不允许通用外观检查借用挂牌或按钮文字。
    items = [item for item in plan if item["label"] not in STATE_PARTS]
    has_states = len(plan) != len(items)
    with _prefetch_states(parallel_states and has_states, model, image, detections) as pending:
        review, usage = _review_appearance(model, image, branch, scope, items, detections, observation_only)
        timing.update(review["timingMs"])
        if has_states:
            # 并行时只计汇合等待与判读时间，不能与外观阶段重复计时。
            joined = perf_counter()
            review["checkPlan"]["items"] = plan
            review_states(model, image, review, usage, detections, pending=pending)
            review["parallelStates"] = pending is not None
            timing["stateJoin"] = _elapsed_ms(joined)
            _conclude(review, review["scopeComplete"])

    for key, value in inventory_usage.items():
        if isinstance(value, (int, float)):
            usage[key] = usage.get(key, 0) + value
    detail_started = perf_counter()
    complete = not review["error"] and not review.get("followUp", {}).get("error")
    if detail_model is not None and branch == "fire_extinguisher":
        if PRESSURE in review["uncertain"] and complete:
            probe_pressure(detail_model, image, review, detections, usage)
            _conclude(review, review["scopeComplete"])
        else:
            _verify_dials(detail_model, image, review, detections, usage)
    if branch == "wet_alarm_valve" and complete and not observation_only:
        probe_alarm(model, image, review, detections, usage)
        _conclude(review, review["scopeComplete"])
    timing["detail"] = _elapsed_ms(detail_started)
    if "followUp" in review:
        follow_up = review["followUp"]
        follow_up["resolved"] = [k for k in follow_up["resolved"] if k not in review["uncertain"]]
        follow_up["remaining"] = [k for k in review["uncertain"]
                                  if k in follow_up["requested"] or k in follow_up["skipped"]]
    review["removedDraftLabels"] = [label for label in labels_from_report(draft) if label not in review["labels"]]
    if not observation_only and not review["error"]:
        review["suggestions"].extend(maintenance_notes(review, branch, detections.get("subjectBox")))
    structured, public = render_evidence(review, scope, observation_only)
    review["timingMs"] = {**timing, "total": _elapsed_ms(started)}
    return structured, public, review, usage


def _review_appearance(model, image, branch, scope, items, detections, observation_only):
    started = perf_counter()
    allowed = [item["label"] for item in items]
    prompt = (
        f"你是独立图像证据核验员，本次主体为{scope}。只核验上传的原图；候选名称可能错。"
        "逐项观察对象、所在位置与可见状态，观察必须给出原图归一化bbox。"
        "不要把灯具当探测器，不猜读模糊表盘或铭牌，不从外观推断锈死、功能或运行状态，"
        "不推测取景外的通道环境、数量、尺寸或配置要求。文字和指针读数用kind=reading，"
        "先判断capture_context：真实安装或使用现场为onsite，白底展示或商品宣传图为product，"
        "局部特写或无法确认现场为unknown。product/unknown不能断言现场通道、取用条件或摆放位置。"
        "只有原始像素足以分辨才可readable=true；表盘绿色背景不等于指针在绿色区。"
        "缺失用kind=absence，只有应存放区域完整可见、无遮挡且确实为空才可coverage_complete=true。"
        "YOLO未检出不是缺失证据；部分照片不能证明全部齐全。"
        "只写检查项对应的事实，每条只写一个部位及状态，不罗列颜色、形状和无关物品。"
        "消防软管卷盘的软管不是消防水带，不能以软管在位排除水带缺失。"
        f"逐项核验以下问题，冒号前是标签：\n{check_questions(items)}\n每个标签都输出一个check，"
        "supported表示异常成立，refuted表示图像明确排除该异常，uncertain表示无法判断。"
        "not_applicable仅用于明确允许且有完整场景证据的条件项，不可用于必查件缺失。"
        "supported/refuted必须引用实际支持该项判断的observation id，不得借用无关位置或否定句作异常依据。"
        f"若只做组件描述，checks为空。最多{max(4,len(allowed)+3)}条观察，每条不超过32字。"
        "按当前允许检查项逐项查找直接证据；可见的正常状态也要记录，不为凑条数编造观察。"
        "不描述材质、内部结构、型号、认证、无关背景，也不猜测两个设备之间的连线关系。"
        "主体以确认区域为准，避免把旁边的照明灯作为探测器。"
        f"主体确认区域（原图归一化坐标）：{detections.get('subjectBox')}。"
        "输出坐标统一为原图千分制整数0到1000，左上和右下坐标。不要输出小数、算式或省略号。"
        "引用同一观察时须明确主体和状态，不能把附着物、墙体的破损算给设备。"
        "每个有依据的检查项只给一条直接观察；看不清则uncertain，不需要凑满观察数量。"
        '\n严格JSON：{"bbox_format":"norm1000","observations":[{"id":"e1","text":"位置+可见事实",'
        '"bbox":[100,100,500,500],"kind":"visual|reading|absence",'
        '"readable":false,"coverage_complete":false}],'
        '"checks":[{"label":"指定标签","state":"supported|refuted|uncertain|not_applicable",'
        '"evidence_ids":["e1"],"readable":false,"coverage_complete":false}],'
        '"scope_complete":false,"capture_context":"onsite|product|unknown"}。scope_complete仅在本次适用范围全部可清楚核验时为true。'
    )
    prompt += REVIEW_FOCUS.get(branch, "")
    if branch in EXTENDED_TYPES:
        prompt += ("本次为照片可见专项，不是整机功能认证。支持异常必须有正向事实，排除异常必须有明确相反事实；"
                   "局部可见不能证明整个设施正常。停用须读取明确状态文字，黑屏、暗灯不等于停用。"
                   "手动档仅在明确为需要自动值守的在用泵柜时计异常；检修、工况不明则uncertain。"
                   "阀门只凭清楚可辨且与该阀型对应的位置标识判断，不能根据手轮角度猜开关。"
                   "产品照片、仅见局部及不适用的专项不能判为已排除。")
    usage, error, retry_count, excerpt = {}, "", 0, ""
    try:
        messages = [{"role": "user", "content": image_review_content(
            image, prompt, detections, include_review=True, checks=None if observation_only else items,
        )}]
        response = invoke_required(model, messages)
        usage = response.usage
        data = extract_json_object(response.content)
        if data is None:
            retry_count = 1
            messages[0]["content"].append({"type": "text", "text": "上次输出无法作为JSON解析。请重新从原图核验，严格输出一个完整JSON对象；数值只能用十进制常数，禁止算式、注释、尾逗号及省略号。"})
            response = invoke_required(model, messages)
            usage = {key: (usage or {}).get(key, 0) + (response.usage or {}).get(key, 0)
                     for key in set(usage or {}) | set(response.usage or {})}
            data = extract_json_object(response.content)
            if data is None:
                error, excerpt = "invalid_evidence_json", response.content[:500] + response.content[-500:]
    except ComponentError:
        raise
    except Exception:
        data, error = None, "evidence_review_unavailable"
    review = validate_evidence(data, allowed, detections)
    review["checkPlan"] = {"branch": branch, "scope": scope, "items": items}
    if "secondary" in detections:
        review["checkPlan"]["secondary"] = detections["secondary"]
    usage = dict(usage or {})
    if "supplyRegions" in detections:
        review["supplyRegions"] = detections["supplyRegions"]
    review["timingMs"] = {"appearance": _elapsed_ms(started)}
    if (review["uncertain"] or DOUBLE_CHECK.intersection(review["labels"])) and not error and isinstance(data, dict):
        started = perf_counter()
        _resolve_gaps(model, image, branch, scope, review, detections, usage, data.get("scope_complete"))
        review["timingMs"]["followUp"] = _elapsed_ms(started)
    review["error"] = error
    review["formatRetries"] = retry_count
    if excerpt:
        review["parseFailureExcerpt"] = excerpt
    return review, usage
