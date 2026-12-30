"""保险销按压把逐具归属。一个销孔不能排除同图其他灭火器的缺失风险。"""
import re

from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.facility_checks import PIN
from backend.modules.inspection.visual_claims import matches_claim
from backend.modules.inspection.image_evidence import (
    candidate_regions, contains_detail, image_review_content, normalized_box, owns_region, review_box,
    same_subject, unique_owner,
)

HANDLE = "灭火器/提压把"
LOCK = "灭火器/保险装置"

_CLEAR_GAP = re.compile(
    r"(?:提压把|压把|提把)(?:根部|处)?(?:的)?(?:保险)?销孔(?:处|内)?"
    r"(?:(?:未见|没有)(?:金属)?保险销(?:穿入)?[，,；;]孔内(?:无遮挡|清晰可见且为空|为空腔?)"
    r"|(?:清晰可见|无遮挡)[，,；;](?:孔内)?(?:为空腔?|未见(?:金属)?保险销(?:穿入)?))[。.]?"
)


def retain_pin_clue(review, detections):
    """首检定位到无遮挡的销孔，局部复读也报空，但缺少确证。仅给出同一孔位的疑点。"""
    follow = review.get("followUp", {})
    reading = follow.get("readings", {}).get(PIN, {})
    if (review.get("captureContext") not in ("onsite", "unknown") or review.get("error")
            or follow.get("error") or PIN in follow.get("failed", [])
            or PIN in review.get("conflicts", []) or PIN in follow.get("conflicts", [])
            or PIN in review.get("detailLimits", {}) or review.get("pinReadings")
            or follow.get("strategy", {}).get(PIN) != "pin_hole" or reading.get("clear") is not True
            or reading.get("hole") != "empty" or reading.get("conflict")
            or not any(c["label"] == PIN and c["state"] == "uncertain" for c in review["checks"])
            or any(o.get("claim") == PIN for o in review.get("weakObservations", []) + follow.get("observed", []))):
        return
    facts = [o for o in review["observations"] if o.get("claim") == PIN]
    if len(facts) != 1:
        return
    fact = facts[0]
    if (fact.get("kind") not in ("visual", "absence") or fact.get("coverage_complete") is not True
            or not _CLEAR_GAP.fullmatch(fact["text"])):
        return
    owner = normalized_box(detections.get("subjectBox"))
    box = normalized_box(fact.get("bbox"))
    if not owner or not box or not contains_detail(box, owner):
        return
    regions = candidate_regions(detections, include_review=True, limit=None)
    handles = [r for r in regions if r["name"] == HANDLE]
    # 多只压把或已有保险装置候选时，不能靠空孔文字推断缺失。
    if (len(handles) != 1 or handles[0].get("reviewOnly") or handles[0]["confidence"] < .65
            or not contains_detail(box, handles[0]["bbox"]) or any(r["name"] == LOCK for r in regions)):
        return
    width, height = detections.get("imageWidth"), detections.get("imageHeight")
    if not width or not height:
        return
    x, y, r, b = [q * scale for q, scale in zip(box, (width, height, width, height))]
    if min(r - x, b - y) < 32 or not any(
        0 <= left <= x < r <= right <= width and 0 <= top <= y < b <= bottom <= height
        and right - left < width and bottom - top < height
        for left, top, right, bottom in follow.get("windows", {}).get(PIN, [])
    ):
        return
    review.setdefault("weakObservations", []).append(dict(
        id="pin_gap_" + fact["id"], reference=fact["id"], claim=PIN, bbox=box,
        reason="pin_gap", text="压把销孔内未见销杆，疑似缺少保险销。"))


def inserted_in_hole(fact, regions):
    """接受孔在前的在位事实。必须有对应压把；销孔旁挂着拉环不能算穿入。"""
    text = fact["text"]
    handles = [r["bbox"] for r in regions if r["name"] == HANDLE]
    if (fact["kind"] != "visual" or fact.get("claim") != PIN
            or unique_owner(fact["bbox"], handles) is None
            or re.search("疑|可能|似乎|未|无|不|非|没|空|挡|模糊|断|残|旁|另一|脱|缺|拔|退出|如果|是否", text)):
        return False
    return bool(re.search(
        r"(?:销孔|插孔|锁定孔)(?:内|处|中)?(?:已)?(?:插有|穿有|穿入了?|插入了?)"
        r"(?:带[一-龥]{1,6}的)?(?:[红黄蓝绿银黑白]色)?(?:金属|塑料)?保险(?:销|栓)(?!孔|套|帽|环|座)", text))


def verify_fracture(model, image, task, tasks, detections, usage):
    """在位与断裂是两个问题。只给复读者无标记的原图局部，不传首轮答案。"""
    initial = task["text"]
    audit = task["pinAudit"] = {"initial": initial, "bbox": task["evidenceBox"]}
    windows = []
    parts = image_review_content(image, "", views=[task], close_up=True, shown=windows)
    if len(windows) != 1 or len(parts) != 4:
        audit["reason"] = "missing_crop"
        return False
    prompt = ("只看中央保险装置。分别辨认销杆和拉环，排除铅封线、压把边缘、反光和遮挡。"
              "part填实际可辨的shaft销杆或ring拉环。能看清同一零件两侧断面和中间断口才填gap，"
              "圈住断口与两侧断端。能从一端连续追踪到另一端且全段无遮挡才填continuous，圈住全段。"
              "正常端头、拉环接头、仅见一截或被遮挡时均为unknown。both_ends表示两端均清楚。"
              '只返回JSON，局部千分制：{"part":"shaft|ring|unknown","contour":"gap|continuous|unknown",'
              '"clear":false,"both_ends":false,"bbox":[左,上,右,下]}')
    row = ask(model, [parts[-1], {"type":"text","text":prompt}], usage)
    audit.update(window=windows[0], reading={k:row.get(k) for k in ("part","contour","clear","both_ends","bbox")})
    box = review_box(row.get("bbox"), "norm1000")
    ring = "拉环" in initial
    if (not box or row.get("clear") is not True or row.get("both_ends") is not True
            or row.get("part") != ("ring" if ring else "shaft")
            or (ring and "销杆" in initial)):
        audit["reason"] = "unclear_contour"
        return False
    x, y, r, b = windows[0]
    width, height = detections["imageWidth"], detections["imageHeight"]
    full = [(x+box[0]*(r-x))/width, (y+box[1]*(b-y))/height,
            (x+box[2]*(r-x))/width, (y+box[3]*(b-y))/height]
    peers = [p for p in tasks if p["name"] == LOCK and p.get("reason") != "duplicate_instance"]
    owner = unique_owner(full, [p["bbox"] for p in peers])
    audit["position"] = full
    if (owner is None or peers[owner]["id"] != task["id"] or not owns_region(full, task["owner"])
            or not same_subject(full, task["evidenceBox"])
            or min((full[2]-full[0])*width, (full[3]-full[1])*height) < 12):
        audit["reason"] = "unverified_position"
        return False
    part = "拉环" if ring else "销杆"
    if row.get("contour") == "gap" and not same_subject(task["bbox"], full):
        task.update(text=f"保险销{part}可见两侧断面及断口，发生断裂", detail="断裂", evidenceBox=full)
        return True
    # 复读必须覆盖首轮所指范围。两次均有具体、相反的物理证据时保留疑点。
    if (row.get("contour") == "continuous" and same_subject(task["evidenceBox"], full)
            and not re.search("断口|断面|断端|缺口|裂缝", initial)):
        task.update(state="intact", text=f"保险销{part}两端及中段连续", evidenceBox=full)
        task.pop("detail", None)
        return True
    audit["reason"] = "unconfirmed_fracture"
    return False


def pin_facts(state, facts, regions):
    handles = [r["bbox"] for r in regions if r["name"] == HANDLE]
    locks = [r["bbox"] for r in regions if r["name"] == LOCK]
    if state == "supported":
        # 销孔通常比整个保险装置小。正反两个方向都要检查，冲突不能反向推定在位。
        if not handles and any(r["name"].startswith("灭火器/") for r in regions):
            return []
        return [o for o in facts
                if (not handles or unique_owner(o["bbox"], handles) is not None)
                and not any(same_subject(b, o["bbox"]) or same_subject(o["bbox"], b) for b in locks)]
    if handles:
        linked = [(o, unique_owner(o["bbox"], handles)) for o in facts]
        if not set(range(len(handles))) <= {i for _, i in linked}:
            return []
        return [o for o, i in linked if i is not None]
    return facts


def _reread(model, image, boxes, usage):
    windows = []
    parts = image_review_content(image, "", views=[dict(name="压把局部", bbox=b) for b in boxes],
                                 close_up=True, shown=windows)
    crops = [p for p in parts[2:] if p["type"] == "image_url"]
    if len(crops) != len(boxes):
        return []
    prompt = ("各图为独立局部，按图序逐一观察压把根部的机械锁定孔。先找压把转轴旁的孔缘。"
              "分清实心铆钉和穿孔。透过完整孔缘能看到背景且没有销杆，填empty；"
              "看清实体销杆贯穿该孔才填inserted，亮斑、拉环或铅封线不能代替销杆。"
              "锈坑、铆钉、背面、握柄缺口、遮挡、孔缘不清均为unknown。不要跨图借用。"
              "bbox圈紧销孔，以每张局部图为独立千分制。只返回JSON，每张一项，id从1开始："
              '{"items":[{"id":1,"hole":"empty|inserted|unknown","round_rim":true,'
              '"clear":true,"bbox":[左,上,右,下]}]}')
    data = ask(model, [*crops, {"type":"text","text":prompt}], usage, item_batch=True)
    rows = data.get("items")
    if not isinstance(rows, list) or len(rows) != len(boxes):
        return []
    return [(row, win) for i, (row, win) in enumerate(zip(rows, windows), 1)
            if isinstance(row, dict) and type(row.get("id")) is int and row["id"] == i]


def verify_pins(model, image, review, detections, usage, *, field=False):
    check = next((c for c in review["checks"] if c["label"] == PIN), None)
    if not check or PIN in review.get("conflicts", []) or PIN in review.get("followUp", {}).get("conflicts", []):
        return
    owner = detections.get("subjectBox")
    rows = candidate_regions(detections, include_review=True, limit=None)
    # 路由没有主体框时，单具单压把可独立取景；多具或已有保险装置候选不得跨实例复用。
    single = (field and not owner and review["captureContext"] in ("onsite", "unknown")
              and not review.get("multipleExtinguishers")
              and not any(r["name"] == LOCK for r in rows)
              and all(sum(r["name"] == part for r in rows) == 1 for part in (HANDLE, "灭火器/瓶体")))
    if not single and review["captureContext"] != "onsite":
        return
    regions = [r for r in rows if r["confidence"] >= .65 and not r.get("reviewOnly")
               and (single or owner and same_subject(r["bbox"], owner))]
    handles = sorted(r["bbox"] for r in regions if r["name"] == HANDLE)
    width, height = detections.get("imageWidth"), detections.get("imageHeight")
    if not handles or not width or not height:
        return
    facts = [o for o in review["observations"] if o["id"] in check["evidence_ids"]]
    if single and check["state"] in ("refuted", "supported") and facts and all(
            o.get("claim") == PIN and same_subject(handles[0], o["bbox"]) for o in facts):
        # 整把框不证明穿销或空孔，初读仅留审计，不作为局部复读的反证。
        review["pinInitial"] = facts
        review["observations"] = [o for o in review["observations"] if o not in facts]
        check.update(state="uncertain", evidence_ids=[])
    # 多具同框逐一回看；近景只有首轮遮挡与次轮空孔相冲突时才追加特写。
    lone_gap = len(handles) == 1 and check["state"] == "uncertain"
    if lone_gap:
        locks = [r["bbox"] for r in regions if r["name"] == LOCK and owns_region(r["bbox"], handles[0])]
        if len(locks) > 1:
            return
        # 有锁定件框时看锁孔周围；没有框仍须回看压把，禁止用漏检推断空孔。
        x, y, r, b = locks[0] if locks else handles[0]
        if min((r-x)*width, (b-y)*height) < 32:
            return
        boxes = handles if single else [[max(0, 1.5*x-.5*r), max(0, 1.5*y-.5*b),
                                        min(1, 1.5*r-.5*x), min(1, 1.5*b-.5*y)]]
    elif len(handles) == 1:
        if (check["state"] != "supported" or len(facts) != 1 or not any(
                re.search("销孔|保险销", o["text"]) and re.search("遮挡|覆盖|不可见", o["text"])
                and same_subject(facts[0]["bbox"], o["bbox"]) for o in review["observations"])):
            return
        x, y, r, b = facts[0]["bbox"]
        boxes = [[max(0,2*x-r), max(0,2*y-b), min(1,2*r-x), min(1,2*b-y)]]
    elif check["state"] != "uncertain" or len(handles) > 4:
        return
    else:
        boxes = handles
    result = _reread(model, image, boxes, usage)
    audit = review["pinReadings"] = []
    if len(result) != len(handles):
        check.update(state="uncertain", evidence_ids=[])
        return
    confirmed = []
    for i, (raw, window) in enumerate(result):
        audit.append({"window": window, "raw": raw})
        box = review_box(raw.get("bbox"), "norm1000")
        if (not box or raw.get("clear") is not True or raw.get("round_rim") is not True
                or raw.get("hole") not in ("empty", "inserted")):
            continue
        x, y, r, b = window
        full = [(x+box[0]*(r-x))/width, (y+box[1]*(b-y))/height,
                (x+box[2]*(r-x))/width, (y+box[3]*(b-y))/height]
        dx, dy = (full[2]-full[0])*width, (full[3]-full[1])*height
        if min(dx,dy) < 12 or not .5 <= dx/dy <= 2 or unique_owner(full, handles) != i:
            continue
        empty = raw["hole"] == "empty"
        if single and same_subject(handles[i], full):
            continue
        if lone_gap and not single and not empty and (not locks or not owns_region(full, locks[0])):
            continue
        if len(handles) == 1 and not lone_gap and (not empty or not owns_region(full, facts[0]["bbox"])):
            continue
        if empty and not pin_facts("supported", [{"bbox": full}], regions):
            continue
        opposite = "refuted" if empty else "supported"
        if any(o.get("claim") == PIN and (same_subject(full, o["bbox"]) or same_subject(o["bbox"], full))
               and matches_claim(PIN, opposite, o) for o in review["observations"]):
            continue
        audit[-1]["bbox"] = full
        if empty and (min(dx,dy) < 32 or review["captureContext"] != "onsite"):
            if single and lone_gap:
                review.setdefault("weakObservations", []).append(dict(
                    id="pin_hole", claim=PIN, bbox=full, reason="pin_gap",
                    text="压把销孔内未见销杆，疑似缺少保险销。"))
            continue
        confirmed.append((i, full, empty))
    if len(handles) == 1 and not lone_gap:
        if not confirmed:
            check.update(state="uncertain", evidence_ids=[])
        return
    # 新读数不能覆盖同位置的反向证据，多个在位必须逐一核实。
    missing = [entry for entry in confirmed if entry[2]]
    if (not missing and len(confirmed) != len(handles)) or PIN in review.get("followUp", {}).get("conflicts", []):
        return
    refs = []
    for i, full, empty in missing or confirmed:
        ref = f"pin_{i+1}"
        while any(o["id"] == ref for o in review["observations"]):
            ref = "_" + ref
        refs.append(ref)
        text = f"从左第{i+1}具压把" + ("销孔为空" if empty else "保险销已穿入销孔")
        review["observations"].append(dict(id=ref, claim=PIN, text=text, bbox=full, readable=False,
                                           kind="absence" if empty else "visual", coverage_complete=empty))
    check.update(state="supported" if missing else "refuted", evidence_ids=refs)
