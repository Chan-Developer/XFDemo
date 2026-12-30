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
from backend.modules.inspection import compact_review as compact
from backend.modules.inspection import field_notes, field_route, valve_context
from backend.modules.inspection.check_plan import build_check_plan, check_questions, claim_key, decode_checks, inapplicable_fact
from backend.modules.inspection.detail_reads import ALARM, alarm_target, pressure_target, probe_alarm, probe_pressure
from backend.modules.inspection.evidence_summary import render_evidence
from backend.modules.inspection.observed_risks import weak_observations, observed_hint
from backend.modules.inspection.door_header import corroborate, disputed_presence, header_target, probe_header
from backend.modules.inspection.door_arm import retain_arm_clue
from backend.modules.inspection.door_scope import probe_entrance, probe_mount
from backend.modules.inspection.edge_review import EDGE
from backend.modules.inspection.door_surface import SURFACE, paired_surface
from backend.modules.inspection.linkage import CLOSER, probe_link
from backend.modules.inspection.closer_conflict import recover as recover_closer
from backend.modules.inspection.instrument_review import read_dial_group, review_instruments, try_profile_first
from backend.modules.inspection.hardware_review import review_hardware
from backend.modules.inspection.ceiling import ceiling_probe
from backend.modules.inspection.component_catalog import BY_NAME
from backend.modules.inspection.component_review import ComponentLane, inspect_components
from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.ceiling_search import append_context
from backend.modules.inspection.detector_cover import retain_cover_clue
from backend.modules.inspection.surface_risks import inspect_surfaces
from backend.modules.inspection.water_context import retain_fixture_clue, retain_sign_fields
from backend.modules.inspection.scene_relations import (
    attach_relations, crosses_instances, instance_groups, relation_prompt, subjects,
)
from backend.modules.inspection.facility_checks import EXTENDED_TERMS, EXTENDED_TYPES, PIN, REVIEW_FOCUS, WIRING
from backend.modules.inspection.focused_review import review_gaps
from backend.modules.inspection.labels import OUTDOOR_ACCESS, OUTDOOR_BODY, OUTDOOR_DAMAGE, OUTDOOR_MARK
from backend.modules.inspection.labels import OUTDOOR_BURIED
from backend.modules.inspection.facility_checks import SEQUENCER
from backend.modules.inspection.visual_claims import (
    COVER, CYLINDER, DETAIL_SCOPES, DIAL_PROMPT, INSTRUCTION, MOUNT, PANEL, PRESSURE, SPRINKLER,
    HOSE, SITE_SIGN, cylinder_defects, empty_hose_area, matches_claim, opposes_claim, readable_supply_plate, verifies_dial,
    BLUR, SIGN, shared_cylinder_detail, sign_reading,
)
from backend.modules.inspection.image_evidence import (
    candidate_regions, conflicting_facility_evidence, dial_crops, image_review_content, inspection_focus,
    hinged_door, normalized_box, owns_region, review_box, same_subject, unique_owner,
)
from backend.modules.inspection.parser import extract_json_object, labels_from_report
from backend.modules.inspection.panel_review import inspect_panel
from backend.modules.inspection.pin_review import inserted_in_hole, pin_facts, retain_pin_clue, verify_pins
from backend.modules.inspection.review_tasks import detail_hints, plan_rechecks
from backend.modules.inspection.screening import maintenance_notes
from backend.modules.inspection.supply_states import STATE_PARTS, read_states, review_states, state_proposals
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
    # 只确认对象，方向由 matches_claim 判断。“箱门前通道畅通”无需再重复“遮挡”。
    "室内消火栓箱体或箱门被物品遮挡": (("箱",),),
    INSTRUCTION: (("操作说明", "使用说明", "说明图", "操作步骤", "使用方法"),),
    OUTDOOR_BODY: (("栓体", "消火栓"),),
    OUTDOOR_BURIED: (("栓体", "栓身", "消火栓"),),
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
    if label == PIN:
        return pin_facts(state, facts, regions)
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

    if len(boxes) == 1:
        return [o for o in facts if matches(o, boxes[0])]
    linked = [(o, unique_owner(o["bbox"], boxes)) for o in facts]
    grounded = [(o, i) for o, i in linked if i is not None and matches(o, boxes[i])]
    if state == "refuted" and len({i for _, i in grounded}) < len(boxes):
        return []
    return [o for o, _ in grounded]


def _linked_sign(label, fact, readings, owner):
    """短句可从同一标识的实读位置继承对象，不继承另一项的状态。"""
    if not owner or fact.get("claim") != label or not owns_region(fact["bbox"], owner):
        return False
    if label == SIGN:
        return sign_reading(fact)
    if label != BLUR or not re.search("标识|字样|文字|字迹", fact["text"]):
        return False
    if re.search("其他|相邻|说明|铭牌|广告|海报|反光|不清|看不|难辨|褪色|脱落", fact["text"]):
        return False
    nearby = [o for o in readings if o.get("claim") == SIGN and sign_reading(o)
              and owns_region(o["bbox"], owner) and owns_region(o["bbox"], fact["bbox"])
              and owns_region(fact["bbox"], o["bbox"])]
    return len(nearby) == 1 and matches_claim(BLUR, "refuted", fact, identified_sign=True)


def _conflicts(label, state, fact, others):
    for other in others:
        if other is fact or not (same_subject(other["bbox"], fact["bbox"]) or same_subject(fact["bbox"], other["bbox"])):
            continue
        if label == SITE_SIGN and state == "supported" and readable_supply_plate(other):
            return True
        if (label == COVER and state == "refuted" and other.get("claim") == COVER
                and re.search(r"(?:未见|看不到|没有)(?:裸露|外露)的?(?:格栅|进烟孔|孔槽)", other["text"])
                and re.search(r"(?:格栅|进烟孔|孔槽).{0,4}(?:外露|裸露)|(?:裸露|外露)的?(?:格栅|进烟孔|孔槽)", fact["text"])):
            return True
        if all(any(t in other["text"] for t in group) for group in TARGET_TERMS[label]):
            if opposes_claim(label, state, other, fact):
                return True
    return False


def _anchored_base(fact, anchor, regions, observations):
    """底座句可省略设备名，前提是同框有探测器读数且定位唯一，不能借用邻近设备。"""
    if (not anchor or fact.get("claim") != MOUNT or fact["kind"] != "visual"
            or not fact["readable"] or not fact["coverage_complete"]
            or not re.match(r"^底座(?:侧面|侧边|侧缘|边缘|接缝|底边)", fact["text"])
            or not re.search(r"天花板|安装面|顶面|顶棚|吊顶|楼板", fact["text"])
            or re.search(r"灯具|喷头|相邻|另一|一侧|局部|部分|松动|翘起", fact["text"])):
        return False
    box = fact["bbox"]
    matched = [r for r in regions if owns_region(r["bbox"], box) and owns_region(box, r["bbox"])]
    return (len(matched) == 1 and "/点型火灾探测器" in matched[0]["name"]
            and owns_region(box, anchor) and owns_region(anchor, box)
            and any(o.get("claim") == COVER and o["kind"] == "visual" and o["readable"]
                    and re.search("探测器|探头", o["text"]) and re.search("进烟孔|格栅", o["text"])
                    and owns_region(o["bbox"], box) and owns_region(box, o["bbox"]) for o in observations))


def _presence_reference(label, observations, regions):
    """仅修复在位观察的错引。类别一致、双方定位相符、文字明确，三项缺一不可。"""
    for fact in observations:
        if fact.get("claim", label) != label:
            continue
        if fact["kind"] != "visual" or not any(t in fact["text"] for t in TARGET_TERMS[label][0]):
            continue
        if not matches_claim(label, "refuted", fact):
            continue
        if any(r["name"] == PRESENCE_TARGETS[label]
               and same_subject(fact["bbox"], r["bbox"]) and same_subject(r["bbox"], fact["bbox"])
               for r in regions):
            return fact
    return None


def _visible_condition(review, branch, detections):
    """保留能在同一部位定位的外观，即使当前状态还没有读数。"""
    panel = branch == "fire_alarm_controller"
    suffix = "/报警控制器显示器" if panel else "/点型火灾探测器"
    owner = normalized_box(detections.get("subjectBox"))
    if not owner or review["captureContext"] != "onsite":
        return
    targets = [r["bbox"] for r in candidate_regions(detections, limit=None)
               if r["name"].endswith(suffix) and r["confidence"] >= .65 and owns_region(r["bbox"], owner)]
    if len(targets) != 1:
        return
    for obs in review["observations"]:
        if (obs.get("claim") not in ((PANEL,) if panel else (COVER, MOUNT)) or obs["kind"] != "visual"
                or not owns_region(obs["bbox"], targets[0]) or not owns_region(targets[0], obs["bbox"])):
            continue
        text = obs["text"]
        if panel and re.fullmatch(r"(?:主机|控制器)?(?:显示屏|屏幕|主屏)(?:亮起|点亮|有显示)[。.]?", text):
            review["visibleCondition"] = "控制器主屏亮起。"
        elif not panel and re.fullmatch(r"(?:点型)?(?:火灾)?探测器(?:吸顶安装|安装在顶棚)[，,](?:周围|外部)?(?:未见遮挡|无遮挡)[。.]?", text):
            review["visibleCondition"] = "点型火灾探测器吸顶安装，外部未见遮挡。"
        else:
            continue
        review["visibleConditionId"] = obs["id"]
        return


def _reconcile_cabinet(review, detections):
    """局部复核已确认实物时，补齐同箱的在位题；不由外观推断朝向、连接或性能。"""
    follow = review.get("followUp", {})
    owner = normalized_box(detections.get("subjectBox"))
    if (not owner or review.get("captureContext") != "onsite" or review.get("error") or follow.get("error")
            or review.get("partialSubject") or detections.get("secondary")):
        return
    regions = [r for r in candidate_regions(detections, limit=None) if r["confidence"] >= .65]
    cabinets = [r for r in regions if r["name"] == "室内消火栓/消火栓箱体" and owns_region(r["bbox"], owner)]
    if len(cabinets) != 1:
        return
    blocked = set(review["conflicts"] + follow.get("conflicts", []))
    blocked.update(o.get("claim") for o in review.get("weakObservations", []) + follow.get("observed", []))
    blocked.update(o.get("claim") for o in review["observations"]
                   if o.get("kind") == "absence" or re.search("缺失|未见|为空|没有|疑似", o["text"]))
    for check in review["checks"]:
        label = check["label"]
        if (check["state"] != "uncertain" or label in blocked
                or label not in (HOSE, "室内消火栓无消防水枪", "室内消火栓手轮缺失", "室内消火栓消防接口缺失")):
            continue
        parts = [r for r in review.get("components", []) if r["name"] == PRESENCE_TARGETS[label]
                 and r.get("reason") not in ("context_only", "duplicate_instance")]
        if len(parts) != 1 or parts[0]["state"] != "intact" or label not in parts[0].get("checks", []):
            continue
        obs = [o for o in review["observations"] if o["id"] == parts[0].get("evidenceId")]
        fact = _presence_reference(label, obs, [parts[0]])
        if (not fact or not owns_region(fact["bbox"], cabinets[0]["bbox"])
                or re.search(r"卷盘|软管|接头|水带接口|支架|挂架|标志|字样|无法|模糊|未见本体", fact["text"])):
            continue
        if label == "室内消火栓消防接口缺失" and not re.search("栓口|栓体|出水端", fact["text"]):
            continue
        check.update(state="refuted", evidence_ids=[fact["id"]], evidenceBasis="verified_component")
        review.setdefault("componentPresence", {})[label] = fact["id"]
        for entry in review["evidenceIndex"] + review["tasks"]:
            if entry["label"] == label:
                entry.update(state="refuted", evidence_ids=[fact["id"]])
                if "steps" in entry:
                    entry["steps"].append("component_presence")
                    entry["reason"] = None
    if review.get("componentPresence"):
        review["uncertain"] = [l for l in review["uncertain"] if l not in review["componentPresence"]]
        if (not review["labels"] and not review["uncertain"] and review["scopeComplete"]
                and not any(r["state"] == "uncertain" or r.get("reason") in (
                    "view_budget", "insufficient_original_pixels", "outside_subject") for r in review["components"])):
            _conclude(review, True)


ONSITE_ONLY = {
    OUTDOOR_BURIED, SEQUENCER,
    WIRING, "疏散通道被占用堵塞", "水泵接合器操作区域被遮挡", "水泵接合器现场标志缺失",
    "灭火器被遮挡或取用受限", "室外消火栓被遮挡或圈占", "室内消火栓箱体或箱门被物品遮挡",
    *SUPPLY_RULES,
}


def validate_evidence(data: Any, allowed: list[str], detections: dict, *, prior=(),
                      item_coverage=False, instance_review=False) -> dict:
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
    paired = set()
    # 编号只在当前提示词内有效。先还原标签，再和补核轮次的事实合并。
    claims = {f"C{i}": label for i, label in enumerate(allowed, 1)}
    rows = data.get("observations")
    for row in (rows if isinstance(rows, list) else [])[:16]:
        if not isinstance(row, dict):
            continue
        key, text = _text(row.get("id")), _text(row.get("text"))
        box = review_box(row.get("bbox"), data.get("bbox_format"))
        reason = ""
        label = claims.get(claim_key(row.get("claim")))
        if not key or key in seen or not text or not box:
            reason = "missing_or_invalid_visual_anchor"
        elif allowed and "claim" in row and label is None:
            reason = "unknown_claim"
        elif not isinstance(row.get("kind"), str) or row["kind"] not in {"visual", "reading", "absence"}:
            reason = "invalid_observation_kind"
        elif row["kind"] in {"reading", "visual"} and crosses_instances(
                box, detections.get("instanceGroups", {}).get(label, [])):
            if (label == SURFACE and row["kind"] == "visual" and row.get("coverage_complete") is True
                    and data.get("capture_context") == "onsite"
                    and paired_surface(text, box, detections)):
                paired.add(key)
            else:
                reason = "ambiguous_component_instances"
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
            if allowed and "claim" in row:
                observations[key]["claim"] = label

    checks = {}
    conflicts, relinked = [], []
    check_rows = data.get("checks")
    decoded = decode_checks(check_rows, allowed, rejected)
    for row in decoded:
        label = row["label"]
        # 共享一次推理，但主、次设备的定位、像素门槛和证据不能互用。
        anchor = anchors.get(label, primary)
        regions = [r for r in candidates if not anchor or same_subject(r["bbox"], anchor)]
        refs = row.get("evidence_ids")
        linked = [observations[k] for k in dict.fromkeys(k for k in refs if isinstance(k, str))
                  if k in observations] if isinstance(refs, list) else []
        # 旧版没有 claim 的观察仍走文字和位置校验；显式声明归属的不能跨项借用。
        crossed = any(o.get("claim", label) != label for o in linked)
        if crossed:
            rejected.append({"label": label, "reason": "cross_claim_reference"})
            linked = []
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
        if label == HOSE and state == "supported" and any(empty_hose_area(o) for o in linked):
            # “储带区为空”须归属于同一个完整可见的箱体，且不能有水带在位证据。
            cabinets = [r["bbox"] for r in regions if r["name"] == "室内消火栓/消火栓箱体"]
            relevant = [o for o in linked if empty_hose_area(o) and o.get("claim") == HOSE
                        and anchor and data.get("capture_context") == "onsite" and data.get("scope_complete") is True
                        and len(cabinets) == 1 and owns_region(cabinets[0], o["bbox"])
                        and owns_region(o["bbox"], cabinets[0])]
        if (label == MOUNT and state == "refuted" and valid and len(linked) == 1 and not relevant
                and data.get("capture_context") == "onsite" and detections.get("imageWidth")
                and detections.get("imageHeight") and _anchored_base(linked[0], anchor, regions, observations.values())):
            relevant = linked
        relevant = [o for o in relevant if matches_claim(label, state, o)
                    or (label == SURFACE and state == "refuted" and o["id"] in paired)
                    or (instance_review and label == PIN and state == "refuted" and inserted_in_hole(o, regions))]
        if not relevant and state == "refuted" and label in (SIGN, BLUR):
            relevant = [o for o in linked if _linked_sign(label, o, [*prior, *observations.values()], anchor)]
        if state == "refuted" and not crossed and label in PRESENCE_TARGETS and (not valid or not relevant):
            fact = _presence_reference(label, observations.values(), regions)
            if fact:
                relevant, valid = [fact], True
                relinked.append(label)
        # 操作空间、标志和通道需要观察设备外围。供水分支另有逐阀、逐表的实例框。
        if anchor and label not in SUPPLY_RULES:
            owner = anchors.get(label) or normalized_box(detections.get("focusBox")) or anchor
            context = label in (ONSITE_ONLY - {WIRING}) or label in {OUTDOOR_MARK, "灭火器缺失或数量不足"}
            others = {tuple(b) for b in [primary, *anchors.values()] if b and b != anchor}
            def belongs(o):
                box = o["bbox"]
                if any(owns_region(box, peer) for peer in others):
                    return False
                if (label == "室内消火栓箱门缺失" and state == "refuted" and o["kind"] == "visual"
                        and re.search("铰链|合页", o["text"]) and re.search("连接|相连|连在", o["text"])
                        and not re.search("脱落|断开|未连接|无法|松脱|未相连|没连|断裂|不再|相邻", o["text"])
                        and hinged_door(box, owner, candidates)):
                    return True
                return owns_region(box, owner) or (context and same_subject(owner, box))
            rejected.extend({"id": o["id"], "label": label, "reason": "owner_mismatch"}
                            for o in relevant if not belongs(o))
            relevant = [o for o in relevant if belongs(o)]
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
        if label == SEQUENCER and state == "supported" and any(
                r["name"] == "防火门/顺序器" and any(same_subject(r["bbox"], o["bbox"]) for o in relevant)
                for r in regions):
            relevant = []
        if label == "进出口控制阀关闭" and state == "refuted":
            # 允许分两条读同组的进、出口，但一侧开启不能代替另一侧。
            opened = [clause for o in relevant for clause in re.split("[，,。；;]", o["text"])
                      if re.search("全开|开启|打开|开位|开状态|处于开|指示开", clause)
                      and not re.search("看不清|不明|未|不确定|无法|遮挡|模糊|部分|关闭", clause)]
            if not (any(re.search("进水|进口|进出口", s) for s in opened)
                    and any(re.search("出水|出口", s) for s in opened)):
                relevant = []
        if label == compact.COUNT:
            # 仅原图首轮可单独证明配置点完整。必须在同一事实中通过全景、配置牌和实有数校验。
            local_count = (item_coverage and len(linked) == len(relevant) == 1
                           and relevant[0]["readable"] and row.get("readable") is True
                           and relevant[0]["coverage_complete"] and row.get("coverage_complete") is True)
            valid = valid and data.get("capture_context") == "onsite" and (
                data.get("scope_complete") is True or local_count)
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
        if not valid and not crossed and state in ("supported", "refuted") and label not in conflicts:
            rejected.append({"label": label, "reason": "unverified_claim" if linked else "missing_reference"})
        checks[label] = {"label": label, "state": state if valid else "uncertain",
                         "evidence_ids": [o["id"] for o in relevant] if valid else []}
    for label in allowed:
        if label not in checks:
            checks[label] = {"label": label, "state": "uncertain", "evidence_ids": []}
    # 操作说明仅作建议，不能单独判不合格，也不阻断其他项目的结论。
    advisory = checks.pop(INSTRUCTION, {})
    suggestions = ["建议补充或更新箱门操作说明。"] if advisory.get("state") == "supported" else []
    review = {"observations": list(observations.values()), "checks": list(checks.values()),
              "checkReceipt": {"expected": len(allowed), "received": len(check_rows) if isinstance(check_rows, list) else 0,
                               "matched": len(decoded)},
              "suggestions": suggestions, "advisory": advisory, "rejected": rejected, "conflicts": conflicts,
              "relinked": relinked,
              "scopeComplete": data.get("scope_complete") is True,
              "captureContext": data.get("capture_context") if data.get("capture_context") in ("onsite", "product", "unknown") else "unknown"}
    weak = weak_observations(rows[:16] if isinstance(rows, list) else [], claims, rejected,
                             data.get("bbox_format"), review_box)
    if weak:
        review["weakObservations"] = weak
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
    scope = {c["label"] for c in checks}
    dual = (review.get("pairedCeiling") and scope == {COVER, MOUNT, SPRINKLER}
            and not review.get("conflicts") and not review.get("followUp", {}).get("conflicts")
            and not review.get("followUp", {}).get("error") and not review.get("partialSubject")
            and all(c["state"] == "refuted" and c["evidence_ids"] for c in checks)
            and len({k for c in checks for k in c["evidence_ids"]}) == sum(len(c["evidence_ids"]) for c in checks))
    local = (coverage is False and review["captureContext"] == "onsite"
             and (scope in DETAIL_SCOPES or bool(dual)))
    clear = (checks and not review["uncertain"] and review["observations"]
             and (coverage is True or local) and review["captureContext"] != "product")
    review["verdict"] = "不合规" if review["labels"] else ("合规" if clear else "无法判断")
    review["detailOnly"] = local and review["verdict"] == "合规"


DOUBLE_CHECK = {CYLINDER, RUST, OUTDOOR_DAMAGE}


def task_outcomes(review, tools):
    """合并首检、补查和专项读数，避免把未进入通用补查的工具误记成未执行。"""
    follow = review.get("followUp", {})
    outcomes = []
    for entry in review["evidenceIndex"]:
        label = entry["label"]
        initial = review["initialStates"].get(label)
        steps = ["appearance"] if initial else []
        if label in follow.get("requested", []):
            steps.append(follow["strategy"][label])
        if label in review.get("instrumentReview", {}):
            steps.append(review["instrumentReview"][label]["method"])
        if label in review.get("hardwareReview", {}):
            steps.append("hardware_geometry")
        if label == SEQUENCER and review.get("headerReview"):
            steps.append("door_header")
        if tools.get(label) in ("door_link", "ceiling_surface", "edge_detail") and tools[label] not in steps:
            steps.append(tools[label])
        if label == COVER and review.get("coverTint"):
            steps.append("tinted_slots")
        if label == "消防泵控制柜处于手动状态" and review.get("bankSelectors"):
            steps.append("paired_selectors")
        if label in STATE_PARTS and any(r["part"] == STATE_PARTS[label] for r in review.get("stateReadings", [])):
            steps.append("supply_state")
            if STATE_PARTS[label] == "控制柜" and "selectorRead" in review:
                steps.append("selector_detail")
        if label == ALARM and review.get("alarmReadings"):
            steps.append("valve_geometry")
        if label == PRESSURE:
            if review.get("dialGroup"):
                steps.append("multi_dial")
            if review.get("dialReadings"):
                steps.append("dial_rotation")
            if review.get("dialCrossCheck"):
                steps.append("dial_cross_check")
        reason = None
        if entry["state"] == "uncertain":
            reason = follow.get("skipped", {}).get(label)
            if label == SEQUENCER and review.get("headerReview"):
                reason = review["headerReview"].get("reason") or reason
            if label in follow.get("conflicts", []) or label in review["conflicts"]:
                reason = "evidence_conflict"
            elif label in follow.get("failed", []):
                reason = "invalid_follow_up_json"
            elif label == PRESSURE:
                reason = review.get("dialGroup", {}).get("reason") or review.get("dialSkipped", reason)
            elif label == ALARM:
                reason = review.get("alarmSkipped", reason)
            elif tools.get(label) == "ceiling_surface":
                detail = review.get("ceilingReview", {})
                reason = (detail.get("alternate", {}) if label == COVER else detail).get("reason") or reason
            elif tools.get(label) == "door_link":
                reason = review.get("linkageReview", {}).get("reason") or "unconfirmed_endpoints"
            elif label == "消防泵控制柜处于手动状态":
                reason = review.get("bankSelectors", {}).get("reason") or reason
            reason = (review.get("hardwareReview", {}).get(label, {}).get("reason")
                      or reason or review.get("error") or "insufficient_evidence")
            if label == COVER and review.get("coverTint"):
                reason = "tinted_slots"
        outcomes.append({**entry, "initial": initial, "tool": tools.get(label, "appearance"),
                         "steps": steps, "reason": reason})
    return outcomes


def _resolve_gaps(model, image, review, detections, usage, coverage):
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
        elif (label == compact.COUNT and review.get("compactReview") and coverage is not True
              and label not in review["conflicts"] and label not in review.get("detailHints", {})
              and not any(o.get("claim") == label for o in review["observations"])):
            # 补核只能继承原图覆盖范围。没有新线索时重复放大瓶身也读不到应配数。
            skipped[label] = "configuration_scope_incomplete"
    trace = review["followUp"] = {"requested": [], "skipped": skipped, "resolved": [], "conflicts": [],
                                  "strategy": {}, "windows": {}, "rejected": []}
    if first_damage:
        trace["initialDamageIds"] = [o["id"] for group in first_damage.values() for o in group]
    items = [i for i in review["checkPlan"]["items"] if i["label"] in review["uncertain"]
             and i["label"] not in skipped]
    if not items:
        return
    batches = plan_rechecks(image, items, review, detections, trace, fixture_context=is_local_q4(model))
    trace["calls"] = len(batches)
    for batch in batches:
        data, extra = review_gaps(model, image, batch["scope"], batch["group"][0],
                                  batch["items"], detections, batch["views"], trace)
        for key, value in (extra or {}).items():
            if isinstance(value, (int, float)):
                usage[key] = usage.get(key, 0) + value
        if data is None:
            trace["error"] = "invalid_follow_up_json"
            trace.setdefault("failed", []).extend(i["label"] for i in batch["items"])
            continue
        _merge_recheck(data, batch["items"], review, detections, coverage, first_damage)
    _conclude(review, coverage)


def _merge_recheck(data, items, review, detections, coverage, first_damage):
    trace = review["followUp"]
    trace["rejected"].extend(data.get("idErrors", []))
    if len(items) == 1 and data.get("detailReading"):
        trace.setdefault("readings", {})[items[0]["label"]] = data["detailReading"]
    # 锁定首轮场景和完整性，禁止局部图自认现场。只替换未决项，保留首轮证据。
    data["capture_context"] = review["captureContext"]
    data["scope_complete"] = coverage
    # 专项常省略灯具类型。只允许从同一项目、同一灯具的首轮定位继承身份，不继承状态。
    if len(items) == 1 and items[0]["label"] == WIRING:
        owner = normalized_box(items[0].get("subjectBox") or detections.get("subjectBox"))
        for row in data.get("observations", []):
            box = review_box(row.get("bbox"), data.get("bbox_format"))
            text = _text(row.get("text"))
            if (not box or not owner or not same_subject(box, owner) or row.get("connected") is not True
                    or not re.match(r"灯具(?:进线口|出线口|接线处|接线端|连接处)", text)):
                continue
            identities = [o for o in review["observations"] if o.get("claim") == WIRING
                          and re.match(r"应急(?:照明)?灯", o["text"])
                          and same_subject(o["bbox"], owner) and same_subject(box, o["bbox"])]
            if len(identities) == 1:
                trace.setdefault("identitySource", {})[WIRING] = identities[0]["id"]
                row["text"] = "应急" + text
    checked = validate_evidence(data, [i["label"] for i in items], detections, prior=review["observations"],
                                instance_review=review.get("instanceReview", False))
    trace["rejected"].extend(checked["rejected"])
    if any(o.get("claim") == SITE_SIGN and re.search("铭牌|挂牌|立牌|标识|标志|标牌", o["text"])
           and o["kind"] != "absence" for o in checked["observations"]):
        trace["signSeen"] = True
        trace.setdefault("signReadings", []).extend(
            o for o in checked["observations"] if o.get("claim") == SITE_SIGN and o["kind"] == "reading")
    clues = [o for o in checked["observations"] + checked.get("weakObservations", [])
             if observed_hint(o["text"])]
    if clues:
        trace.setdefault("observed", []).extend(clues)
    trace["conflicts"].extend(checked["conflicts"])
    for item in items:
        label = item["label"]
        if label in review["conflicts"]:
            # 新的一次观察可记录供复核，但不能凭票数消掉同一位置的反向事实。
            trace.setdefault("conflictReview", {})[label] = next(
                (c["state"] for c in checked["checks"] if c["label"] == label), "uncertain")
    facts = {o["id"]: o for o in checked["observations"]}
    replacements = {c["label"]: c for c in checked["checks"] if c["state"] != "uncertain"}
    used = {o["id"] for o in review["observations"]}
    for check in review["checks"]:
        label = check["label"]
        if label not in replacements:
            continue
        updated = replacements[label]
        fact = facts[updated["evidence_ids"][0]]
        if (label == SEQUENCER and updated["state"] == "refuted" and "instanceGroups" in detections
                and "headerReview" not in review and disputed_presence(review["observations"], fact, detections)):
            # 初检仅称“未见”不能证明缺失，但也不能用同一模型的一句“在位”关闭专项检查。
            trace["deferredPresence"] = fact
            continue
        # 首轮虽未形成有效判定，同一部位已有相反事实时也不可用补核强行翻案。
        if label in review["conflicts"] or (updated["state"] != "not_applicable" and any(
                _conflicts(label, updated["state"], facts[k], review["observations"])
                for k in updated["evidence_ids"])):
            trace["conflicts"].append(label)
            trace.setdefault("disputed", []).append({"label": label, "observation": fact})
            continue
        if label in DOUBLE_CHECK and updated["state"] == "supported":
            defects = cylinder_defects(fact["text"])
            # 仅复核新增的锈蚀或凹陷不能单独进入结果；同一位置、同一损伤类型才可采纳。
            nearby = [o for o in first_damage.get(label, []) if same_subject(o["bbox"], fact["bbox"])
                      or same_subject(fact["bbox"], o["bbox"])]
            exact = any(defects and defects == cylinder_defects(o["text"]) for o in nearby)
            agreed = False
            if not exact and label == CYLINDER:
                for previous in nearby:
                    detail = shared_cylinder_detail(previous, fact)
                    if detail:
                        trace.setdefault("agreement", {})[label] = {
                            "first": previous["id"], "original": fact["text"], "shared": detail}
                        facts[fact["id"]] = {**fact, "text": detail}
                        updated["evidence_ids"] = [fact["id"]]
                        agreed = True
                        break
            if not exact and not agreed:
                trace["conflicts"].append(label)
                trace.setdefault("disputed", []).append({"label": label, "observation": fact})
                continue
        # 每只表、每个阀的引用均须保留，不能只留下补核的第一条。
        ids = []
        for ref in updated["evidence_ids"]:
            key = ref
            while key in used:
                key = "_" + key
            used.add(key)
            review["observations"].append({**facts[ref], "id": key})
            ids.append(key)
        check.update(state=updated["state"], evidence_ids=ids)
        trace["resolved"].append(label)


def _verify_header(model, image, review, detections, usage):
    # 仅补漏，不重排第一次请求的标签，也不把上沿框用作整扇门的证据。
    current = next((c for c in review["checks"] if c["label"] == SEQUENCER), None)
    if (review["captureContext"] != "onsite" or SEQUENCER in review["conflicts"]
            or (current and current["state"] != "uncertain")
            or SEQUENCER in review.get("followUp", {}).get("conflicts", [])):
        return
    target = header_target(detections)
    if not target:
        return
    views, upper = target
    item = {"label": SEQUENCER, "components": ["防火门/门框"], "question": "核实门框中央顺序器"}
    if not current:
        review["checkPlan"]["items"].append(item)
        review["checks"].append({"label": SEQUENCER, "state": "uncertain", "evidence_ids": []})
    review.setdefault("followUp", {"requested": [], "skipped": {}, "resolved": [], "conflicts": [],
                                   "strategy": {}, "windows": {}, "rejected": []})
    data, reading = probe_header(model, image, detections, views, upper, usage)
    reason = corroborate(data, detections, upper)
    if not reason and review["followUp"].get("deferredPresence"):
        reason = "requires_independent_detail"
    review["headerReview"] = {"windows": [v["window"] for v in views], "anchor": upper, "reading": reading,
                              "added": current is None, "consistent": bool(data), "reason": reason}
    if not reason:
        scoped = {**detections, "subjectBox": upper, "focusBox": upper, "checkAnchors": {}}
        _merge_recheck(data, [item], review, scoped, review["scopeComplete"], {})
    _conclude(review, review["scopeComplete"])


def _scene_door(model, image, branch, review, detections, usage):
    """副主体只追加独立题目。用隔离的证据范围，不能把主管道的定位当门框。"""
    if (branch not in ("evacuation_passage", "water_supply", "indoor_hydrant")
            or review["captureContext"] != "onsite"
            or any(c["label"] in (SEQUENCER, CLOSER) for c in review["checks"])):
        return
    frames = [r["bbox"] for r in candidate_regions(detections)
              if r["name"] == "防火门/门框" and r["confidence"] >= .65]
    if len(frames) == 1:
        scoped = {**detections, "subjectBox": frames[0], "focusBox": frames[0], "checkAnchors": {}}
        if not header_target(scoped):
            return
        _verify_header(model, image, review, scoped, usage)
        if "headerReview" in review:
            review["sceneDoor"] = {"label": SEQUENCER, "bbox": review["headerReview"]["anchor"]}
    elif not frames and branch == "indoor_hydrant":
        audit = probe_link(model, image, detections.get("subjectBox"), usage)
        if not audit:
            return
        review["linkageReview"] = audit
        if "region" not in audit:
            # 明确找到了门和疑似脱开端，但落点不一致，不能默默跳过，更不能判为完好。
            if "forward" in audit:
                review["checks"].append(dict(label=CLOSER, state="uncertain", evidence_ids=[]))
                review["checkPlan"]["items"].append(dict(label=CLOSER, components=["闭门器"], question="复核连杆连接端"))
                review["sceneDoor"] = {"label": CLOSER, "bbox": review_box(audit["locator"]["frame"], "norm1000")}
                review["checkPlan"]["scope"] += "、防火门"
                _conclude(review, review["scopeComplete"])
            return
        ref = "door_link"
        while any(o["id"] == ref for o in review["observations"]):
            ref += "_"
        side = "左" if audit["locator"]["detached"] == "left" else "右"
        review["observations"].append(dict(id=ref, claim=CLOSER, kind="visual", readable=True,
            coverage_complete=False, text=f"通行门{side}侧闭门器连杆末端悬空，疑似脱开。", bbox=audit["region"]))
        review["sceneDoor"] = {"label": CLOSER, "bbox": audit["region"]}
        review["checks"].append(dict(label=CLOSER, state="supported", evidence_ids=[ref]))
        review["checkPlan"]["items"].append(dict(label=CLOSER, components=["闭门器"], question="复核连杆连接端"))
        _conclude(review, review["scopeComplete"])
    if review.get("sceneDoor"):
        review["checkPlan"]["scope"] += "、防火门"


def _scene_ceiling(model, image, branch, review, detections, usage):
    if branch not in ("sprinkler", "evacuation_passage") or review["captureContext"] != "onsite":
        return {}
    result = ceiling_probe(model, image, branch, detections, usage)
    if not result:
        return {}
    audit, sprinkler, detector = result
    review["ceilingReview"] = audit
    original = next((c for c in review["checks"] if c["label"] == SPRINKLER), None)
    if original:
        audit["previous"] = dict(original)
        # 同一检查项的相反结论不可互相覆盖。若来自相邻目标，先隔离其旧证据。
        if original["state"] == "supported":
            # 不允许旁路将已有告警降级；新目标单独记录，留待复核。
            audit["reason"] = "existing_finding"
            return {}
        if original["state"] == "refuted" and sprinkler and original["state"] != sprinkler[1]:
            audit["reason"] = "contradiction"
            sprinkler = None
    owners = {}
    for label, item, crop, name, facility in [
        (SPRINKLER, sprinkler, audit, "洒水喷头", "sprinkler"),
        (COVER, detector, audit.get("alternate"), "点型探测器", "fire_detector"),
    ]:
        if not crop:
            continue
        if label == COVER and not item and not any(
                v["raw"].get("device") == "detector" for v in crop["views"]):
            continue
        check = next((c for c in review["checks"] if c["label"] == label), None)
        if not check:
            check = {"label": label}
            review["checks"].append(check)
            review["checkPlan"]["items"].append(dict(label=label, components=[name], question=label))
            review["checkPlan"]["scope"] += "、" + name
        owners[label] = (crop["bbox"], facility)
        check.update(state="uncertain", evidence_ids=[])
        if item and label not in review["conflicts"] and label not in review.get("followUp", {}).get("conflicts", []):
            ref = "local_" + facility
            while any(o["id"] == ref for o in review["observations"]):
                ref += "_"
            review["observations"].append(dict(id=ref, claim=label, kind="visual", readable=True,
                coverage_complete=True, text=item[2], bbox=crop["bbox"]))
            check.update(state=item[1], evidence_ids=[ref])
    review["partialSubject"] = True
    review["scopeComplete"] = False
    _conclude(review, False)
    return owners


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


def review_conflicting_door(model, image, detections, meta):
    """场景冲突与局部连接证据分开处理。局部排除不代表整门合格。"""
    usage = {}
    result = recover_closer(model, image, detections, meta, usage)
    if not result:
        return None, usage
    review = validate_evidence({}, [], detections)
    observations = [
        dict(id=f"arm_{i}", claim=CLOSER, kind="visual", bbox=box, text=text,
             readable=True, coverage_complete=False)
        for i, (box, text) in enumerate(zip(result["boxes"], result["texts"]))
    ]
    check = dict(label=CLOSER, state=result["state"], evidence_ids=[o["id"] for o in observations])
    plan = dict(branch="fire_door", scope="通行门闭门器（局部）",
                items=[dict(label=CLOSER, components=["闭门器"], question="复核连杆连接端")])
    review.update(checkPlan=plan, checks=[check], observations=observations, components=[],
                  captureContext="onsite", initialStates={}, error="", closerDetail=result["audit"],
                  checkReceipt=dict(expected=1, received=1, matched=1))
    review["evidenceIndex"] = [dict(check, facility="fire_door", subjectBox=None)]
    review["tasks"] = task_outcomes(review, {CLOSER: "door_link"})
    _conclude(review, False)
    return review, usage


def review_untyped_door(model, image, detections, meta, detect):
    usage = {}
    if (not is_local_q4(model) or meta.get("error") != "missing_identity_evidence"
            or meta.get("conflict") or not meta.get("doorCandidate")):
        return None, usage
    candidate = meta["doorCandidate"]
    if candidate.get("edgeOnly"):
        label, component, probe = EDGE, "防火门/门扇", probe_entrance
        question = "门扇侧边是否有面板分离、门芯外露？"
    else:
        label, component, probe = SEQUENCER, "防火门/顺序器", probe_mount
        question = "上框中央是否可见独立短臂及支座？"
    audit = probe(model, image, detections, candidate, usage, detect)
    if not audit:
        return None, usage
    review = validate_evidence({}, [], detections)
    check = dict(label=label, state="uncertain", evidence_ids=[])
    plan = dict(branch="facility_components", scope="", items=[
        dict(label=label, components=[component], question=question)])
    review.update(checkPlan=plan, checks=[check], components=[], captureContext="unknown",
                  initialStates={}, error="", hardwareReview={label: audit},
                  checkReceipt=dict(expected=1, received=1, matched=1))
    if not audit["reason"]:
        audit["reason"] = "unconfirmed_door_type"
        # 已有对应检查项，只附加观察，不另报空间风险或写入明确缺失标签。
        if label == EDGE:
            plan["scope"] = "门扇侧边（局部）"
            for i, window in enumerate(audit["windows"]):
                if window["split"]:
                    text = window["side"] + "侧门扇边缘疑似破损，面板分离、填充物外露。门型未确认。"
                    review["observations"].append(dict(id=f"edge_{i}", claim=EDGE, bbox=window["box"],
                        kind="visual", text=text, readable=False, coverage_complete=False))
        else:
            plan["scope"] = "双扇门上框（局部）"
            text = "双扇门上框中央未见独立短臂或固定座，疑似缺少顺序器。门型及配置要求尚未确认。"
            review["observations"].append(dict(id="mount", claim=SEQUENCER, bbox=audit["box"], kind="visual",
                                               text=text, readable=False, coverage_complete=False))
    review["evidenceIndex"] = [dict(check, facility=plan["branch"], subjectBox=candidate["bbox"])]
    review["tasks"] = task_outcomes(review, {label: "edge_detail" if label == EDGE else "door_header"})
    _conclude(review, False)
    return review, usage


def review_auxiliary(model, image, detections):
    """无整机路由的独立附件，只能凭局部复核给出外观结论。"""
    review = validate_evidence({}, [], detections)
    review.update(checkPlan={"branch": "unknown", "scope": "", "items": []}, error="")
    usage = {}
    inspect_components(model, image, "unknown", detections, review, usage)
    confirmed = [BY_NAME[r["name"]] for r in review["components"] if "evidenceId" in r]
    if confirmed:
        scope = "、".join(dict.fromkeys(c.title for c in confirmed)) + "外观"
        branches = {c.branch for c in confirmed}
        branch = confirmed[0].branch if len(branches) == 1 else "facility_components"
        review["checkPlan"].update(branch=branch, scope=scope)
    return review, usage


def review_image_evidence(model: Any, image: str, branch: str, scope: str,
                          draft: str, detections: dict, observation_only: bool = False,
                          *, detail_model: Any = None, parallel_states=False, secondary=None,
                          component_review=False, hardware_detector=None) -> tuple[str, str, dict, dict]:
    with ComponentLane(model, image, branch) as lane:
        return _review_image(model, image, branch, scope, draft, detections, observation_only,
                             detail_model, parallel_states, secondary, component_review,
                             hardware_detector, lane)


def _review_image(model, image, branch, scope, draft, detections, observation_only, detail_model,
                  parallel_states, secondary, component_review, hardware_detector, lane):
    started = perf_counter()
    inventory_usage, timing = {}, {}
    inventory_repaired = False
    if branch == "water_supply" and not observation_only:
        # 泵房与泵柜共用一个大类。先在原图确认可见部位，不能直接下发整类问题。
        field_supply = detections.get("fieldTask") == branch and field_route.enabled(model)
        prompt = INVENTORY + (" 坐标不用换行，输出完整的单行 JSON。" if field_supply else "")
        discovery = invoke_required(model, [{"role": "user", "content": image_review_content(image, prompt)}],
                                    response_format={"type": "json_object"} if field_supply else None)
        inventory = extract_json_object(discovery.content)
        if inventory is None and is_local_q4(model):
            inventory = compact.recover_inventory(discovery.content)
            inventory_repaired = inventory is not None
        regions = supply_regions(inventory)
        site = (inventory or {}).get("site")
        detections = {**detections, "supplyRegions": regions,
                      "supplySite": site if site in ("roof", "outdoor", "pump_room") else "unknown"}
        inventory_usage = dict(discovery.usage or {})
        timing["inventory"] = _elapsed_ms(started)
        if not regions:
            review = validate_evidence({}, [], detections)
            review.update(checkPlan={"branch": branch, "scope": scope, "items": []},
                          supplyRegions=[], timingMs=timing)
            review["inventoryFailure"] = ("invalid_json" if inventory is None else
                                          "missing_parts" if not isinstance(inventory.get("parts"), list)
                                          else "empty_or_invalid_regions")
            # 位置只用于补读状态。未被原图清单确认的候选不下发外观、缺件或整机检查。
            proposals = state_proposals(detections) if is_local_q4(model) and not secondary else []
            if proposals:
                scoped = {**detections, "supplyRegions": proposals, "stateProposals": True}
                review["checkPlan"]["items"] = [i for i in build_check_plan(branch, scope, scoped)
                                                if i["label"] in STATE_PARTS]
                review.update(initialStates={}, error="")
                joined = perf_counter()
                review_states(model, image, review, inventory_usage, scoped)
                timing["stateJoin"] = _elapsed_ms(joined)
                _conclude(review, False)
                review["evidenceIndex"] = [dict(c, facility=branch, subjectBox=detections.get("subjectBox"))
                                           for c in review["checks"]]
                review["tasks"] = task_outcomes(review, dict.fromkeys(STATE_PARTS, "supply_state"))
            if component_review and review["captureContext"] != "product":
                inspect_components(model, image, branch, detections, review, inventory_usage)
            structured, public = render_evidence(review, scope)
            timing["total"] = _elapsed_ms(started)
            return structured, public, review, inventory_usage
    detections = inspection_focus(detections, branch)
    plan = [] if observation_only else build_check_plan(branch, scope, detections)
    field = bool(plan and not secondary and field_route.enabled(model))
    if (field and branch == "fire_detector" == detections.get("fieldTask")
            and (review := field_notes.small_detector(model, image, detections, plan))):
        review.update(checkPlan=dict(branch=branch, scope=scope, items=plan),
                      timingMs=dict(total=_elapsed_ms(started)))
        _conclude(review, False)
        structured, public = render_evidence(review, scope)
        return structured, public, review, review["fieldCalls"][0]["usage"]
    # 任务只在原图路由时选一次。单组可绑定实例直接专项读数，多组保留原有逐阀核查。
    if (plan and not secondary and branch == field_route.KEY == detections.get("fieldTask")
            and field_route.enabled(model) and (targets := field_route.single_group(detections))):
        data, call = field_route.read(model, image, targets, plan)
        if field_route.valve_evidence():
            field_route.review_parts(model, image, detections, targets, data, call)
            field_route.review_neighbours(model, image, detections, targets, data, call)
        review = field_route.observations(targets, data, plan)
        review.update(checkPlan=dict(branch=branch, scope=scope, items=plan), fieldCalls=[call],
                      timingMs=dict(total=_elapsed_ms(started)))
        _conclude(review, review["scopeComplete"])
        structured, public = render_evidence(review, scope)
        return structured, public, review, call["usage"]
    if secondary and not observation_only:
        other = secondary["branch"]
        box = secondary["bbox"]
        extra = build_check_plan(other, EXTENDED_TYPES[other], {**detections, "subjectBox": box})
        detections = {**detections, "secondary": secondary,
                      "checkAnchors": {item["label"]: box for item in extra}}
        scope += "、" + EXTENDED_TYPES[other]
        plan.extend({**item, "subjectBox": box} for item in extra)
    # 状态由独立读数判定，不允许通用外观检查借用挂牌或按钮文字。
    # 能独立读数的单表、报警支管只交给专用工具，避免通用外观先猜一次再诱导读数。
    tools = {label: "supply_state" for label in STATE_PARTS if any(i["label"] == label for i in plan)}
    has_states = bool(tools)
    if (not observation_only and branch == "fire_extinguisher" and detail_model is not None
            and pressure_target(detections, require_size=True)):
        tools[PRESSURE] = "dial_rotation"
    if not observation_only and branch == "wet_alarm_valve" and alarm_target(detections):
        tools[ALARM] = "valve_geometry"
    items = [item for item in plan if item["label"] not in tools]
    # 会扩充计划的场景要等新增的门、顶棚或控制设备归属落定。水泵状态已有独立支路。
    def after_first(validated):
        if (component_review and not observation_only and not has_states and not secondary
                and branch in ("indoor_hydrant", "fire_extinguisher", "wet_alarm_valve", "fire_detector",
                               "outdoor_hydrant", "water_pump_connector")):
            lane.start(detections, plan, validated)

    with _prefetch_states(parallel_states and has_states, model, image, detections) as pending:
        review, usage = _review_appearance(model, image, branch, scope, items, detections, observation_only,
                                           after_first)
        timing.update(review["timingMs"])
        review["checkPlan"]["items"] = plan
        for label in tools:
            if label not in STATE_PARTS:
                review["checks"].append({"label": label, "state": "uncertain", "evidence_ids": []})
        _conclude(review, review["scopeComplete"])
        if has_states:
            # 并行时只计汇合等待与判读时间，不能与外观阶段重复计时。
            joined = perf_counter()
            review_states(model, image, review, usage, detections, pending=pending)
            review["parallelStates"] = pending is not None
            timing["stateJoin"] = _elapsed_ms(joined)
            _conclude(review, review["scopeComplete"])

    if inventory_repaired:
        review["inventoryRepair"] = "duplicate_bbox_separator"
    for key, value in inventory_usage.items():
        if isinstance(value, (int, float)):
            usage[key] = usage.get(key, 0) + value
    detail_started = perf_counter()
    complete = not review["error"]
    overhead = {}
    if branch == "fire_door" and complete and not observation_only and not secondary:
        _verify_header(model, image, review, detections, usage)
        if "headerReview" in review:
            tools[SEQUENCER] = "door_header"
    elif complete and component_review and not observation_only and not secondary:
        _scene_door(model, image, branch, review, detections, usage)
        if review.get("sceneDoor"):
            tools[review["sceneDoor"]["label"]] = "door_header" if "headerReview" in review else "door_link"
        else:
            overhead = _scene_ceiling(model, image, branch, review, detections, usage)
            tools.update(dict.fromkeys(overhead, "ceiling_surface"))
    if complete and component_review and not observation_only:
        lane.start(detections, review["checkPlan"]["items"], review)
    if detail_model is not None and branch == "fire_extinguisher" and not observation_only:
        if complete:
            verify_pins(detail_model, image, review, detections, usage,
                        field=not secondary and field_route.enabled(model))
            if component_review and not secondary and is_local_q4(model):
                retain_pin_clue(review, detections)
            _conclude(review, review["scopeComplete"])
        if PRESSURE in review["uncertain"] and complete:
            dial_start = perf_counter()
            if review.get("instanceReview") and component_review and not secondary:
                read_dial_group(detail_model, image, review, detections, usage)
                if "dialGroup" in review:
                    tools[PRESSURE] = "multi_dial"
            if (component_review and not secondary and tools.get(PRESSURE) == "dial_rotation"
                    and review.get("compactReview")):
                try_profile_first(detail_model, image, review, detections, usage)
            probe_pressure(detail_model, image, review, detections, usage)
            if review.get("compactReview"):
                review["pressureMs"] = _elapsed_ms(dial_start)
            _conclude(review, review["scopeComplete"])
        else:
            _verify_dials(detail_model, image, review, detections, usage)
    if branch == "wet_alarm_valve" and complete and not observation_only:
        probe_alarm(model, image, review, detections, usage)
        _conclude(review, review["scopeComplete"])
    if complete and component_review and not observation_only and not secondary:
        review_instruments(detail_model or model, image, branch, review, detections, usage)
        review_hardware(detail_model or model, image, branch, review, detections, usage, hardware_detector)
        if is_local_q4(model):
            if branch == "water_pump_connector":
                retain_sign_fields(review, detections)
            retain_fixture_clue(image, branch, review, detections)
        _conclude(review, review["scopeComplete"])
    elif (complete and component_review and not observation_only and secondary and is_local_q4(model)
          and {branch, secondary["branch"]} == {"fire_detector", "sprinkler"}):
        # 同框的喷头和探测器各自持有原图位置，不能共用主设备的裁剪或读数。
        main, other = normalized_box(detections.get("subjectBox")), normalized_box(secondary["bbox"])
        if main and other and not same_subject(main, other) and not same_subject(other, main):
            review["pairedCeiling"] = True
        for kind, box in ((branch, detections.get("subjectBox")), (secondary["branch"], secondary["bbox"])):
            scoped = {**detections, "subjectBox": box, "focusBox": box}
            inspect_surfaces(detail_model or model, image, kind, review, scoped, usage)
        _conclude(review, review["scopeComplete"])
    if (complete and component_review and not observation_only and is_local_q4(model)
            and retain_cover_clue(image, branch, review, detections)):
        _conclude(review, review["scopeComplete"])
    timing["detail"] = _elapsed_ms(detail_started)
    if "followUp" in review:
        follow_up = review["followUp"]
        follow_up["resolved"] = [k for k in follow_up["resolved"] if k not in review["uncertain"]]
        follow_up["remaining"] = [k for k in review["uncertain"]
                                  if k in follow_up["requested"] or k in follow_up["skipped"]]
    # 专项读数可能改写最终状态；只在最后生成审计索引，报告不直接展示内部编号。
    owners = dict(detections.get("checkAnchors", {}))
    # 多阀组和双开关的证据必须指向实际复核的设备，而非默认前景。
    owners.update({k: v["selectedOwner"] for k, v in review.get("instrumentReview", {}).items()
                   if v.get("selectedOwner")})
    if "headerReview" in review:
        owners[SEQUENCER] = review["headerReview"]["anchor"]
    door = review.get("sceneDoor", {})
    owners.update({label: result[0] for label, result in overhead.items()})
    if door:
        owners[door["label"]] = door["bbox"]
    header = review.get("hardwareReview", {}).get(SEQUENCER)
    if header and not header["reason"]:
        owners[SEQUENCER] = header["box"]
    facilities = {label: secondary["branch"] for label in detections.get("checkAnchors", {})} if secondary else {}
    if door:
        facilities[door["label"]] = "fire_door"
    facilities.update({label: result[1] for label, result in overhead.items()})
    review["evidenceIndex"] = [
        {"facility": facilities.get(c["label"], branch),
         "subjectBox": owners.get(c["label"], detections.get("subjectBox")),
         "label": c["label"], "state": c["state"], "evidence_ids": c["evidence_ids"]}
        for c in review["checks"]
    ]
    review["tasks"] = task_outcomes(review, tools)
    if not observation_only and not review["error"]:
        review["suggestions"].extend(maintenance_notes(review, branch, detections.get("subjectBox")))
        if (component_review and review["captureContext"] != "product"
                and review.get("panelReview", {}).get("kind") != "station"):
            detail_started = perf_counter()
            inspect_components(model, image, branch, detections, review, usage, prepared=lane.collect(review))
            if branch == "indoor_hydrant" and is_local_q4(model):
                _reconcile_cabinet(review, detections)
            timing["components"] = _elapsed_ms(detail_started)
    if complete and component_review and not observation_only and not secondary and is_local_q4(model):
        started_arm = perf_counter()
        retain_arm_clue(image, branch, detections, review, hardware_detector)
        if "armSearch" in review:
            timing["armSearch"] = _elapsed_ms(started_arm)
    if field and complete and component_review:
        note_start = perf_counter()
        field_notes.supplement(model, image, branch, detections, review, usage)
        if review.get("fieldCalls"):
            timing["fieldNote"] = _elapsed_ms(note_start)
    review["removedDraftLabels"] = [label for label in labels_from_report(draft) if label not in review["labels"]]
    structured, public = render_evidence(review, review["checkPlan"]["scope"], observation_only)
    review["timingMs"] = {**timing, "total": _elapsed_ms(started)}
    return structured, public, review, usage


def _review_appearance(model, image, branch, scope, items, detections, observation_only, after_first=None):
    started = perf_counter()
    allowed = [item["label"] for item in items]
    concise = bool(allowed) and not observation_only and compact.enabled(model)
    instances = (concise and branch == "fire_extinguisher" and not detections.get("secondary")
                 and compact.instance_enabled(model))
    parse = compact.parse_appearance if concise else extract_json_object
    prompt = (
        f"你是独立图像证据核验员，本次主体为{scope}。只核验上传的原图；候选名称可能错。"
        "逐项观察对象、所在位置与可见状态，观察必须给出原图归一化bbox。"
        "不要把灯具当探测器，不猜读模糊表盘或铭牌，不从外观推断锈死、功能或运行状态，"
        "不推测取景外的通道环境、数量、尺寸或配置要求。文字和指针读数用kind=reading，"
        "仅对列出的检查项取证。若部位可定位但细节看不清，"
        + ("在uncertain行附原图框，" if concise else "给该项check附focus_bbox，") +
        "标出需要近看的小区域，使用原图千分制坐标；无法定位时不填。"
        "先判断capture_context：真实安装或使用现场为onsite，白底展示或商品宣传图为product，"
        "局部特写或无法确认现场为unknown。product/unknown不能断言现场通道、取用条件或摆放位置。"
        "只有原始像素足以分辨才可readable=true；表盘绿色背景不等于指针在绿色区。"
        "缺失用kind=absence，只有应存放区域完整可见、无遮挡且确实为空才可coverage_complete=true。"
        "YOLO未检出不是缺失证据；部分照片不能证明全部齐全。"
    )
    prompt += ("一条事实只写一个部位和状态，不能跨项共用。" if concise else
               "每条观察只写一个部位和一个状态，claim填对应问题编号如C1。不同问题不能共用观察。")
    prompt += (
        "否定句必须明确否定的对象，不把未见障碍物当成未见设备。"
        "消防软管卷盘的软管不是消防水带，不能以软管在位排除水带缺失。"
        f"逐项核验以下问题：\n{check_questions(items)}\n"
        + ("每个编号只输出一行，首列填本轮编号，如C1。" if concise else
           "每个编号只输出一个check，label只填本轮编号，如C1。") +
        "supported表示异常成立，refuted表示图像明确排除该异常，uncertain表示无法判断。"
        "not_applicable仅用于明确允许且有完整场景证据的条件项，不可用于必查件缺失。"
    )
    prompt += ("每项判断必须有对应事实，不能借用无关位置或否定句作异常依据。" if concise else
        "supported/refuted必须引用实际支持该项判断的observation id，不得借用无关位置或否定句作异常依据。"
        f"若只做组件描述，checks为空。最多{max(4,len(allowed)+3)}条观察，每条不超过32字。"
    )
    prompt += (
        "按当前允许检查项逐项查找直接证据；可见的正常状态也要记录，不为凑条数编造观察。"
        "事实会直接展示给用户，用自然短句写出部位和看到的状态，疑点指出位置和可见依据。"
        "只写观察，不照抄异常名称或统计项数；一个细节看不清，不影响其他部位独立作答。"
        "不描述材质、内部结构、型号、认证、无关背景，也不猜测两个设备之间的连线关系。"
        "主体以确认区域为准，避免把旁边的照明灯作为探测器。"
        f"主体确认区域（原图归一化坐标）：{detections.get('subjectBox')}。"
        "输出坐标统一为原图千分制整数0到1000，左上和右下坐标。不要输出小数、算式或省略号。"
        "引用同一观察时须明确主体和状态，不能把附着物、墙体的破损算给设备。"
        "每个有依据的检查项只给一条直接观察；看不清则uncertain，不需要凑满观察数量。"
    )
    prompt += compact.FORMAT if concise else (
        '\n严格JSON：{"bbox_format":"norm1000","observations":[{"id":"e1","claim":"C1","text":"位置+可见事实",'
        '"bbox":[100,100,500,500],"kind":"visual|reading|absence",'
        '"readable":false,"coverage_complete":false}],'
        '"checks":[{"label":"C1","state":"supported|refuted|uncertain|not_applicable",'
        '"evidence_ids":["e1"],"readable":false,"coverage_complete":false}],'
        '"scope_complete":false,"capture_context":"onsite|product|unknown"}。scope_complete仅在本次适用范围全部可清楚核验时为true。'
    )
    if concise and compact.COUNT in allowed:
        prompt += compact.COUNT_SCOPE
    valve_scene = concise and branch == "wet_alarm_valve" and not detections.get("secondary")
    if valve_scene:
        prompt += valve_context.PROMPT
    if instances:
        prompt += ("销孔确实有销杆贯穿时写保险销穿入，只有拉环或铅封不能证明。"
                   "取用要看灭火器前方路径和障碍，不能只看瓶身；清楚时写明灭火器取用路径状态。")
    prompt += REVIEW_FOCUS.get(branch, "")
    if branch in EXTENDED_TYPES:
        prompt += ("本次为照片可见专项，不是整机功能认证。支持异常必须有正向事实，排除异常必须有明确相反事实；"
                   "局部可见不能证明整个设施正常。停用须读取明确状态文字，黑屏、暗灯不等于停用。"
                   "手动档仅在明确为需要自动值守的在用泵柜时计异常；检修、工况不明则uncertain。"
                   "阀门只凭清楚可辨且与该阀型对应的位置标识判断，不能根据手轮角度猜开关。"
                   "产品照片、仅见局部及不适用的专项不能判为已排除。")
    owners = subjects(branch, detections) if is_local_q4(model) and not observation_only else {}
    if owners:
        detections = {**detections, "instanceGroups": instance_groups(items, detections)}
    prompt += relation_prompt(owners)
    usage, error, retry_count, excerpt = {}, "", 0, ""
    shown = []
    context_window = None
    try:
        messages = [{"role": "user", "content": image_review_content(
            image, prompt, detections, include_review=True, checks=None if observation_only else items, shown=shown,
            locked=bool(owners),
        )}]
        if owners:
            context_window = append_context(messages[0]["content"], image, owners)
        response = invoke_required(model, messages)
        usage = response.usage
        data = parse(response.content)
        if data is None:
            retry_count = 1
            messages[0]["content"].append({"type": "text", "text": "上次输出无法作为JSON解析。请重新从原图核验，严格输出一个完整JSON对象；数值只能用十进制常数，禁止算式、注释、尾逗号及省略号。"})
            response = invoke_required(model, messages)
            usage = {key: (usage or {}).get(key, 0) + (response.usage or {}).get(key, 0)
                     for key in set(usage or {}) | set(response.usage or {})}
            data = parse(response.content)
            if data is None:
                error, excerpt = "invalid_evidence_json", response.content[:500] + response.content[-500:]
    except ComponentError:
        raise
    except Exception:
        data, error = None, "evidence_review_unavailable"
    review = validate_evidence(data, allowed, detections, item_coverage=concise and bool(data and "items" in data),
                               instance_review=instances)
    if instances:
        review["instanceReview"] = True
        regions = candidate_regions(detections, limit=None)
        review["multipleExtinguishers"] = any(
            sum(r["name"] == name and r["confidence"] >= .65 for r in regions) > 1
            for name in ("灭火器/瓶体", "灭火器/提压把", "灭火器/压力指示器"))
    if concise:
        review["compactReview"] = True
    if not error:
        attach_relations(review, data, owners)
        if valve_scene:
            valve_context.capture_scene(review, data, detections)
        if concise and not detections.get("secondary") and branch in ("fire_alarm_controller", "fire_detector"):
            _visible_condition(review, branch, detections)
    review["initialWindows"] = shown
    if context_window:
        review["contextWindow"] = context_window
    review["initialStates"] = {c["label"]: c["state"] for c in review["checks"]}
    review["checkPlan"] = {"branch": branch, "scope": scope, "items": items}
    if "secondary" in detections:
        review["checkPlan"]["secondary"] = detections["secondary"]
    usage = dict(usage or {})
    if "supplyRegions" in detections:
        review["supplyRegions"] = detections["supplyRegions"]
        review["supplySite"] = detections.get("supplySite", "unknown")
    review["timingMs"] = {"appearance": _elapsed_ms(started)}
    if not error and after_first:
        after_first(review)
    if (branch == "fire_alarm_controller" and not observation_only and not error and isinstance(data, dict)
            and inspect_panel(model, image, review, detections, usage)):
        _conclude(review, data.get("scope_complete"))
    elif (review["uncertain"] or DOUBLE_CHECK.intersection(review["labels"])) and not error and isinstance(data, dict):
        started = perf_counter()
        review["detailHints"] = detail_hints(data, items, detections)
        _resolve_gaps(model, image, review, detections, usage, data.get("scope_complete"))
        review["timingMs"]["followUp"] = _elapsed_ms(started)
    review["error"] = error
    review["formatRetries"] = retry_count
    if excerpt:
        review["parseFailureExcerpt"] = excerpt
    return review, usage
