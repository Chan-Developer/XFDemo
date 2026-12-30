"""按实例核验外观。专项检查与零件损伤分别记录，不能互相替代。"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
import re
from time import perf_counter

from backend.modules.inspection import compact_review as compact
from backend.modules.inspection.availability import LOCAL, invoke_required
from backend.modules.inspection.observed_risks import observed_hint
from backend.modules.inspection.pin_review import LOCK, verify_fracture
from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.scene_relations import attach_relations, relation_prompt

from backend.modules.inspection.component_catalog import AUXILIARY, BY_NAME, REVIEW_MIN
from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.image_evidence import (
    candidate_regions, contains_detail, hinged_door, image_review_content, normalized_box, owns_region,
    review_box, same_subject, unique_owner,
)

# 供水原有专项以现场盘点部位而非检测器名称建表，只有与该部位定位相符才能沿用。
SUPPLY_PARTS = {"手自动转换开关": "控制柜", "给水管道": "管道", "蝶阀": "控制阀", "消防设备控制柜": "控制柜"}
BATCH_SIZE = 4
MAX_VIEWS = 12
_DAMAGE = "折断|断裂|脱落|撕裂|剥落|破损|破裂|破皮|穿孔|开裂|破洞|破碎|变形|凹陷|损坏|裂纹|缺失"
_NEGATED = re.compile(
    rf"(?:未见|未发现|没有|无)(?:明显|可见)?(?:{_DAMAGE})(?:[、或和及](?:{_DAMAGE}))*(?=[，,。；;]|$)"
)


def plan_components(branch, detections, items):
    """先在全部框上做归属检查，再限制模型输入数量。低分、歧义和超限均留下原因。"""
    primary = normalized_box(detections.get("focusBox") or detections.get("subjectBox"))
    secondary = detections.get("secondary") or {}
    candidates = candidate_regions(detections, include_review=True, limit=None)
    regions = []
    for candidate in candidates:
        spec = BY_NAME.get(candidate["name"])
        if not spec:
            continue
        box = candidate["bbox"]
        other = spec.branch == secondary.get("branch")
        owner = normalized_box(secondary.get("bbox")) if other else primary
        part = SUPPLY_PARTS.get(spec.title)
        relevant = [item["bbox"] for item in detections.get("supplyRegions", []) if item["part"] == part]
        match = unique_owner(box, relevant) if relevant else None
        # 泵房不是一台设备。用现场盘点的唯一同类区域绑定，不把整间泵房当作组件主体。
        if not owner and branch == spec.branch == "water_supply" and match is not None:
            owner = relevant[match]
        row = dict(id=f"R{len(regions)+1}", name=spec.name, branch=spec.branch, bbox=box,
                   confidence=candidate["confidence"],
                   owner=owner, question=spec.question, state="pending", checks=[])
        regions.append(row)
        if candidate.get("reviewOnly") or candidate["confidence"] < REVIEW_MIN:
            row.update(state="skipped", reason="context_only")
            continue
        if branch == "unknown":
            # 主体未定时，只有原来没有独立入口的附件可以再查；绝不把框当成主体确认。
            if spec.branch not in AUXILIARY or candidate["confidence"] < .85:
                row.update(state="skipped", reason="unconfirmed_facility")
                continue
            row["owner"] = box
        elif spec.branch != branch and not other:
            if spec.branch not in AUXILIARY or not owner or not owns_region(box, owner):
                row.update(state="skipped", reason="outside_review_scope")
                continue
        elif owner and not owns_region(box, owner):
            if (spec.title == "箱门" and hinged_door(box, owner, [
                    r for r in candidates if not r.get("reviewOnly") and r["confidence"] >= REVIEW_MIN])):
                row.update(state="specialist", checks=["室内消火栓箱门缺失"])
                continue
            row.update(state="skipped", reason="outside_subject")
            continue
        if branch != "unknown" and not owner:
            row.update(state="skipped", reason="missing_owner")
            continue
        if any(r["name"] == spec.name and r["state"] != "skipped"
               and contains_detail(box, r["bbox"]) and contains_detail(r["bbox"], box)
               for r in regions[:-1]):
            row.update(state="skipped", reason="duplicate_instance")
            continue
        if match is not None:
            row["checks"] = [item["label"] for item in items if part in item["components"]]
        else:
            row["checks"] = [item["label"] for item in items if spec.name in item["components"]
                             and ("subjectBox" in item) == other]
        if row["checks"]:
            row["state"] = "specialist"
        x, y, r, b = box
        if min((r-x)*detections.get("imageWidth", 0), (b-y)*detections.get("imageHeight", 0)) < 32:
            row.update(state="skipped", reason="insufficient_original_pixels")
    return regions


def _read_batch(model, image, batch, usage, *, audit=None):
    trial = audit is not None and compact.enabled(model)
    first = batch[0]["id"] if trial else "R1"
    auxiliary = {i: (r["branch"], r["bbox"]) for i, r in enumerate(batch, 1)
                 if r["branch"] in AUXILIARY and is_local_q4(model)}
    # 附件批次还需返回空间关系，保留整包协议。补核仍用原格式，避免重复同一种格式错误。
    framed = trial and len(batch) > 1 and not auxiliary and not audit.get("retry")
    prompt = (
        "仅核对编号对应的组件外观，先核对全图位置再看每张局部图。候选可能错，不能照抄。"
        "逐个确认设备身份与部位；只在看到该零件本身的具体异常时填defect，"
        "部位完整可见且明确完好才填intact。不能确认则unknown。"
        "不推断设备功能、未拍到的零件、阀位、通电或合规。不得借用相邻设备。"
        "bbox必须圈定实际证据在全图的位置，整数千分制。每项独立输出："
    )
    if framed:
        prompt += (
            "每个编号单独一行：编号=JSON数组。不要外层对象、行间逗号、代码块或说明。"
            "格式：" + first + '=[身份确认,细节清楚,"状态",[左,上,右,下],"部件和现象"]。'
            "前两列填true或false，状态仅选defect、intact、unknown，文字限16字。"
            "疑似损伤也要给部件、现象、定位框和身份确认。无法确认且无疑点时框填null，文字填空串。"
            "逐一返回以下编号，各一次，不重新编号：" + "、".join(audit["expected"]) + "。\n"
        )
    elif trial:
        prompt += ('{"items":[{"id":"' + first + '","v":[true,true,"defect|intact|unknown",'
                   '[左,上,右,下],"部件名称和事实"]}]}。v依次填身份已确认、细节清楚（两项各填true或false）、'
                   "状态、原图框、部件和现象(16字内)。只返回这些id，各一次，不重新编号：" +
                   "、".join(audit["expected"]) + "。无法确认且无疑点时v填[false,false,\"unknown\",null,\"\"]。"
                   "疑似损伤也要带部件、现象、定位框和身份确认，不能省略。\n")
        if audit.get("retry"):
            prompt += "只核对余下的编号，输出id必须原样使用：" + "、".join(audit["expected"]) + "。\n"
    else:
        prompt += ('{"items":[{"id":"R1","identified":true,"clear":true,"state":"defect|intact|unknown",'
                   '"bbox":[0,0,0,0],"text":"部件名称和直接可见事实，不超过32字"}]}\n')
    if auxiliary:
        prompt += relation_prompt(auxiliary) + "为该JSON附capture_context=onsite或unknown。\n"
    if any(row["name"] == "室内消火栓/消火栓箱门" for row in batch):
        prompt += ("观察门边与框是否贴合。门扇明显错位或翘起时写位置和疑似闭合不严，状态unknown；"
                   "正常门缝、主动开门或透视偏差不算异常，不推断锁具功能。\n")
    views = [dict(name=row["id"] + " " + row["name"], bbox=row["bbox"]) for row in batch]
    prompt += "\n".join(r["id"]+" "+r["name"]+"："+r["question"] for r in batch)
    parts = image_review_content(image, prompt, {}, views=views, close_up=True, ordered=trial)
    if sum(part["type"] == "image_url" for part in parts) != len(batch) + 1:
        if audit is not None:
            audit["error"] = "missing_crop"
        return []
    if audit is not None:
        started = perf_counter()
        response = invoke_required(model, [{"role": "user", "content": parts}], LOCAL)
        audit["durationMs"] = round((perf_counter() - started) * 1000)
        for key, value in (response.usage or {}).items():
            if isinstance(value, (int, float)):
                usage[key] = usage.get(key, 0) + value
        audit["outputTokens"] = (response.usage or {}).get("completion_tokens")
        audit["requestedFormat"] = "id_lines" if framed else "json"
        data = compact.component_packet(response.content, audit, framed=framed)
        rows, error = compact.component_rows(data, audit)
        received = [r["id"] for r in rows]
        counts = Counter(received)
        audit.update(received=received, missing=[k for k in audit["expected"] if not counts[k]],
                     duplicate=[k for k in counts if counts[k] > 1],
                     unexpected=[k for k in counts if k not in audit["expected"]])
        if error:
            audit["error"] = "ambiguous_lines" if audit.get("framingError") else error
        data = {**(data if isinstance(data, dict) else {}), "items": rows}
    else:
        data = ask(model, parts, usage)
    rows = data.get("items")
    if auxiliary:
        holder = {}
        attach_relations(holder, dict(data, bbox_format="norm1000"), auxiliary)
        for item in holder.get("spatialRisks", []):
            batch[item["target"]-1].setdefault("nearby", []).append(item)
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)] if isinstance(rows, list) else []


def accept_detail(task, fact, tasks):
    """消费同一实例的局部证据。相同类型的框有重叠时，不按先后顺序任选一个。"""
    spec = BY_NAME[task["name"]]
    box = review_box(fact.get("bbox"), "norm1000")
    peers = [r for r in tasks if r["name"] == task["name"] and r.get("reason") not in
             ("duplicate_instance", "context_only")]
    idx = unique_owner(box, [r["bbox"] for r in peers]) if box else None
    if (fact.get("id") != task["id"] or idx is None or peers[idx]["id"] != task["id"]
            or not task["owner"] or not owns_region(box, task["owner"])):
        return "ambiguous_owner"
    if fact.get("identified") is not True:
        return "unclear_identity_or_detail"
    text = fact.get("text")
    names = (spec.title, spec.name.split("/")[-1], *re.split("[与和及]", spec.area))
    if not isinstance(text, str) or not 2 <= len(text) <= 48 or not any(s in text for s in names):
        return "wrong_or_missing_part"
    if (spec.title == "箱门" and fact.get("state") == "unknown" and observed_hint(text)
            and re.search("错位|翘起|翘曲|脱框", text) and not re.search("未见|没有|透视|主动打开", text)):
        task["observationRisk"] = dict(text=text, bbox=box)
        return "unverified_closure"
    if observed_hint(text) and re.search(spec.defects, text) and fact.get("state") != "intact":
        task["observationRisk"] = dict(text=text, bbox=box)
        return "unverified_condition"
    if fact.get("clear") is not True:
        return "unclear_identity_or_detail"
    if re.search("疑似|模糊|不清|可能|无法|遮挡|未拍|运行|功能|合格|应该|建议|另一个|相邻|旁边", text):
        return "unverified_condition"
    if fact.get("state") == "defect" and re.search(rf"迹象|痕迹|或许|(?:{_DAMAGE})或(?:{_DAMAGE})", text):
        return "ambiguous_damage"
    # 否定只作用到同一分句的并列损伤词，不能吃掉后一句的真实异常。
    remaining = _NEGATED.sub("", text)
    defect = re.search(spec.defects, remaining)
    clear = re.search("完好|完整|无损|未见破损", text) or any(
        re.search(spec.defects, match[0]) for match in _NEGATED.finditer(text))
    direct = any(any(name in part for name in names) and re.search(spec.defects, part)
                 and not re.search("墙面|墙体|贴纸|标签|涂层|背景|油漆", part)
                 for part in re.split("[，,。；;]", remaining))
    if (fact.get("state") == "defect" and defect and direct and not clear
            and not re.search("无|未|非|不|没有|正常|防止|避免", text)):
        task.update(state="defect", detail=defect[0])
    elif (fact.get("state") == "intact" and clear and not defect
          and not re.search(_DAMAGE + "|不|并非|未能|未见完|没有完|缺损|坏掉|松动|除外|但是|尚未", remaining)):
        task.update(state="intact")
    else:
        return "inconsistent_state"
    task.update(evidenceBox=box, text=text)
    return None


def _same_damage(row, review):
    """同一部位、同一损伤只报一次；局部事实及各自的证据编号仍分别保留。"""
    spec = BY_NAME[row["name"]]
    for check in review.get("checks", []):
        if check["state"] != "supported" or check["label"] not in row["checks"]:
            continue
        for fact in review["observations"]:
            if (fact["id"] in check["evidence_ids"] and fact["kind"] == "visual"
                    and (spec.title in fact["text"] or spec.name.split("/")[-1] in fact["text"])
                    and row["detail"] in fact["text"]
                    and same_subject(fact["bbox"], row["evidenceBox"])
                    and same_subject(row["evidenceBox"], fact["bbox"])):
                return check["label"]


@dataclass
class ComponentReads:
    tasks: list
    batches: list
    audits: list
    usage: dict


def read_components(model, image, tasks, instances):
    """只做模型读图；不接触主线程的结论、证据索引或用量字典。"""
    batches, audits, usage = [], [], {}
    # 专项问的是在位、状态或特定隐患，不代表已经检查了零件损伤。
    # 保留原本没有专项的零件优先级；跨出柜体的铰接门仅用于证明在位。
    pending = [r for r in tasks if r["state"] == "pending"]
    pending.extend(r for r in tasks if r["state"] == "specialist"
                   and r["owner"] and owns_region(r["bbox"], r["owner"]))
    # 新增弱候选不能挤掉原来就会核验的部件。
    pending.sort(key=lambda r: r.get("confidence", 1) < .65)
    for row in pending[MAX_VIEWS:]:
        row.update(state="skipped", reason="view_budget")
    # 6 是 image_review_content 的视图上限；仍逐零件校验编号、归属和证据。
    batch_size = 6 if is_local_q4(model) else BATCH_SIZE
    retried = False
    for start in range(0, min(len(pending), MAX_VIEWS), batch_size):
        batch = pending[start:min(start+batch_size, MAX_VIEWS)]
        audit = None
        if is_local_q4(model):
            audit = {"expected": [row["id"] for row in batch]}
            audits.append(audit)
            replies = _read_batch(model, image, batch, usage, audit=audit)
            if (compact.enabled(model) and instances and not retried
                    and audit.get("error") != "missing_crop"):
                # 每张最多补一批。已有或冲突的编号不能被后一次回答覆盖。
                received = {r["id"] for r in replies}
                missing = [r for r in batch if r["id"] not in received]
                if missing:
                    retried = True
                    retry = {"expected": [r["id"] for r in missing], "retry": True}
                    audits.append(retry)
                    extra = _read_batch(model, image, missing, usage, audit=retry)
                    replies = replies + [r for r in extra if r["id"] in retry["expected"]]
        else:
            replies = _read_batch(model, image, batch, usage)
        batches.append((batch, replies, audit))
    return ComponentReads(tasks, batches, audits, usage)


class ComponentLane:
    """单张图片内的一条只读支路，最多一个后台调用，与补查或局部读数重叠。"""
    def __init__(self, model, image, branch):
        self.model, self.image, self.branch = model, image, branch
        self.pool = self.future = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)

    def start(self, detections, items, review):
        if (self.future is not None or os.getenv("XF_REVIEW_LANES") != "2"
                or not callable(getattr(self.model, "invoke", None))
                or not is_local_q4(self.model) or review.get("captureContext") == "product"
                or review.get("panelReview", {}).get("kind") == "station"):
            return
        tasks = plan_components(self.branch, detections, items)
        if not any(row["state"] in ("pending", "specialist") for row in tasks):
            return
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="component-review")
        self.started = perf_counter()
        self.future = self.pool.submit(read_components, self.model, self.image, tasks,
                                       review.get("instanceReview", False))

    def collect(self, review):
        if self.future is None:
            return None
        joined = perf_counter()
        result = self.future.result()
        end = perf_counter()
        review["componentOverlap"] = {
            "waitMs": round((end-joined)*1000),
            "dispatchToJoinMs": round((end-self.started)*1000),
            "modelMs": sum(a.get("durationMs", 0) for a in result.audits),
        }
        return result


def inspect_components(model, image, branch, detections, review, usage, *, prepared=None):
    if prepared is None:
        tasks = plan_components(branch, detections, review["checkPlan"]["items"])
        prepared = read_components(model, image, tasks, review.get("instanceReview"))
    tasks = review["components"] = prepared.tasks
    if prepared.audits:
        review.setdefault("componentBatches", []).extend(prepared.audits)
    for key, value in prepared.usage.items():
        if isinstance(value, (int, float)):
            usage[key] = usage.get(key, 0) + value
    # 坐标、所属系统和供水范围均有实读记录时，只保留铭牌事实，不能替代现场标志判定。
    plates = [r["bbox"] for r in tasks if r["name"] == "消防水泵接合器/铭牌" and r["state"] == "specialist"]
    if plates and review.get("captureContext") == "onsite":
        for obs in review["observations"]:
            if (obs.get("claim") == "水泵接合器现场标志缺失" and obs["kind"] == "reading"
                    and obs.get("readable") and unique_owner(obs["bbox"], plates) is not None
                    and re.search(r"系统[：:]\s*[^；，。]{1,12}接合器", obs["text"])
                    and re.search(r"供水范围[：:]\s*[0-9一二三四五六七八九地下]+[层楼区]", obs["text"])
                    and not re.search("模糊|不清|无法|未见|疑似|可能", obs["text"])):
                review["plateReference"] = obs["id"]
                break
    for batch, replies, audit in prepared.batches:
        counts = Counter(r["id"] for r in replies)
        answers = {r["id"]: r for r in replies}
        for row in batch:
            key = row["id"]
            if counts[key] == 1:
                reason = ("invalid_row" if audit is not None and answers[key].get("invalid")
                          else accept_detail(row, answers[key], tasks))
            elif audit is not None:
                reason = "duplicate_id" if counts[key] else audit.get("error") or "missing_id"
            else:
                reason = "duplicate_id" if counts[key] else "missing_id"
            if (not reason and review.get("instanceReview") and row["name"] == LOCK
                    and row["state"] == "defect" and not verify_fracture(model, image, row, tasks, detections, usage)):
                reason = "unconfirmed_pin_fracture"
                row["observationRisk"] = dict(text="保险装置疑似断裂，断口未核实", bbox=row["evidenceBox"])
                row.pop("detail", None)
                row.pop("text", None)
            # 管道卡箍与蝶阀相似。盘点未能定位该阀时不能单凭局部形态报告阀柄损伤。
            if (not reason and row["name"] == "消防供水设施/管网蝶阀" and row["state"] == "defect"
                    and "supplyRegions" in detections
                    and not any(r["part"] == "控制阀" and owns_region(row["evidenceBox"], r["bbox"])
                                for r in detections["supplyRegions"])):
                reason = "unconfirmed_valve_identity"
            if reason:
                row.update(state="uncertain", reason=reason)
                continue
            eid = "component_" + key
            used = {o["id"] for o in review["observations"]}
            while eid in used:
                eid = "_" + eid
            row["evidenceId"] = eid
            for clue in row.get("nearby", []):
                clue["evidenceIds"] = [eid]
                review.setdefault("spatialRisks", []).append(clue)
            review["observations"].append(dict(id=eid, bbox=row["evidenceBox"], text=row["text"],
                                                kind="visual", readable=False, coverage_complete=False))
            if row["state"] == "defect":
                if row["name"] == "室内消火栓/操作说明":
                    # 与操作说明缺失的专项保持一致，单独损伤只给建议。
                    row["state"] = "advisory"
                    note = "建议补充或更新箱门操作说明。"
                    if note not in review.setdefault("suggestions", []):
                        review["suggestions"].append(note)
                    continue
                row["label"] = _same_damage(row, review) or row["name"] + "可见损伤"
                if row["label"] not in review["labels"]:
                    review["labels"].append(row["label"])
                review["verdict"] = "不合规"
    if review["verdict"] == "合规" and any(
            r["state"] == "uncertain" or r.get("reason") in ("view_budget", "insufficient_original_pixels")
            for r in tasks):
        review.update(verdict="无法判断", detailOnly=False)
    if review["verdict"] == "合规" and any(r.get("reason") == "outside_subject" for r in tasks):
        review.update(verdict="无法判断", detailOnly=True, partialSubject=True)
    review.setdefault("evidenceIndex", []).extend(
        dict(facility=row["branch"], subjectBox=row["owner"], componentBox=row["bbox"],
             label=row.get("label", row["name"]), state=row["state"],
             evidence_ids=[row["evidenceId"]] if "evidenceId" in row else [])
        for row in tasks if row["state"] in ("defect", "intact", "uncertain", "advisory")
    )
