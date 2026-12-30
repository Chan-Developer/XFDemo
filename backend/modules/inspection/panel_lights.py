"""控制柜状态补核：灯色、标签和发光分开取证，机械开关另走刻度校核。"""

import math
import re
from statistics import median

from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.detail_reads import record
from backend.modules.inspection.image_evidence import candidate_regions, contains_detail
from backend.modules.inspection.instrument_reads import (
    acquire,
    mode_caption,
    point,
    uniform_bank,
)
from backend.modules.inspection.panel_index import verify_selector
from backend.modules.inspection.panel_mode import bank_mode, mode_word, selector_mode


def lamp_votes(image, detail):
    left, top, right, bottom = detail["window"]
    raw = detail["first"]
    lamps = raw.get("lit")
    if raw.get("panel") != "pump" or not isinstance(lamps, list) or len(lamps) > 48:
        return []
    radius = round(min(right - left, bottom - top) * 0.013)
    votes = []
    if radius < 5:
        return votes
    for lamp in lamps:
        if not isinstance(lamp, dict) or not point(lamp.get("center")):
            continue
        mode = mode_caption(lamp.get("caption"))
        if not mode:
            continue
        cx, cy = lamp["center"]
        x = round(left + (right - left) * cx / 1000)
        y = round(top + (bottom - top) * cy / 1000)
        if not left + radius < x < right - radius or not top + radius < y < bottom - radius:
            continue
        pixels = image.crop((x - radius, y - radius, x + radius, y + radius)).resize((32, 32))
        # 仅有白色反光或深色透光罩均不能当作亮灯。
        active = sum(
            max(r, g) >= 215 and max(r, g) - min(r, g, b) > 32 and max(r, g) - b > 16
            for r, g, b in pixels.getdata()
        )
        votes.append({"mode": mode, "center": [x, y], "lit": active >= 90, "bright": active})
    return votes


def _confirm_bank(model, image, review, detections, usage, check, row, bank):
    raw = row["raw"]
    if (bank.get("target") != row["id"] or raw.get("service") not in ("normal", "unknown")
            or "on" in (raw.get("manual_light"), raw.get("auto_light"))
            or review.get("error") or review.get("followUp", {}).get("error")):
        return
    regions = candidate_regions(detections)
    cabinets = [r["bbox"] for r in regions if r["name"].endswith("/消防设备控制柜")]
    switches = sorted(r["bbox"] for r in regions if r["name"].endswith("手动自动状态转换开关")
                      and contains_detail(r["bbox"], row["bbox"]))
    if (len(cabinets) != 1 or len(switches) != 2 or switches != bank.get("boxes")
            or not all(contains_detail(b, cabinets[0]) for b in switches)):
        return
    prior = [bank_mode(r["raw"]) for r in bank["reads"]]
    if len(prior) != 2 or not all(prior) or set(prior[0][1]).intersection(prior[1][1]):
        return
    views = [acquire(model, image, b, "bank", usage) for b in switches]
    audit = {"method": "paired_scales", "switches": views}
    review.setdefault("instrumentReview", {})[check["label"]] = audit
    fresh = [
        bank_mode(v["first"]) if v["first"].get("position") == r["raw"].get("position") else None
        for v, r in zip(views, bank["reads"])
    ]
    # 复读必须同一位置、同组泵号、同一挡位。不同组不能互相作证。
    if fresh == prior and prior[0][0] == prior[1][0]:
        manual = prior[0][0] == "manual"
        text = "两组转换开关的指针均指向" + ("手动" if manual else "自动") + "挡。"
        record(review, check, row["bbox"], text, "supported" if manual else "refuted")
        return
    for i, (first, second) in enumerate(zip(prior, fresh)):
        if first == second and first[0] == "manual":
            side = "左" if i == 0 else "右"
            review.setdefault("weakObservations", []).append(dict(
                id="bank_" + str(i), claim=check["label"], bbox=switches[i],
                text=side + "侧转换开关疑似指向手动挡", reason="partial_bank_reading",
            ))


def _side_mark(read):
    """主备互换只证明没指向中间手动挡，自动模式仍须同柜灯位佐证。"""
    if read.get("position") not in ("left", "right"):
        return False
    if selector_mode(read) == "auto" or (bank_mode(read) or (None,))[0] == "auto":
        return True
    marks = read.get("marks")
    if (not isinstance(marks, list) or len(marks) != 3 or not all(isinstance(m, str) for m in marks)
            or read.get("marker") not in ("triangle", "needle") or read.get("clear") is not True
            or marks[1] != "手动" or read.get("pointer_text") != marks[0 if read["position"] == "left" else 2]):
        return False
    ends = [re.sub(r"\s", "", m).replace("Ⅱ", "II").replace("Ⅰ", "I") for m in marks[::2]]
    return set(ends) in ({"I主II备", "II主I备"}, {"1主2备", "2主1备"})


def _diagonal(tile):
    """只校验浅底深色旋钮的上下偏移，不用长柄末端判定挡位。"""
    if min(tile.size) < 96:
        return None
    p = tile.convert("L").resize((64, 64)).load()
    centers = []
    for y in range(32, 57):
        xs = [x for x in range(18, 46) if p[x, y] < 108]
        if (len(xs) < 4 or len(xs) > 25 or len(xs) < (xs[-1] - xs[0] + 1) * .65
                or max(p[18, y], p[45, y]) < 165):
            return None
        # 取中位数，避免中心螺钉反光及框线干扰两端的位移。
        centers.append(median(xs))
    offset = (sum(centers[-4:]) - sum(centers[:4])) / 4
    if abs(offset) >= 6 and all(abs(x - 31.5) <= 5 for x in centers[:4]):
        return "left" if offset > 0 else "right"


def _resolve_lamp(model, image, review, detections, usage, check, row):
    raw = row["raw"]
    if (not is_local_q4(model) or review.get("error") or review.get("followUp", {}).get("error")
            or review.get("bankSelectors") or review.get("selectorRead") or row.get("result")
            or row.get("localPose") or row.get("lampStrip") or raw.get("clear") is not True
            or raw.get("service") != "normal" or raw.get("pointer") != "manual"
            or mode_word(raw.get("pointer_text")) != "手动" or raw.get("auto_light") != "on"
            or mode_word(raw.get("auto_text"), lamp=True) != "自动" or raw.get("manual_light") not in ("unknown", "off")):
        return
    regions = candidate_regions(detections, limit=120)
    cabinets = [r for r in regions if r["name"].endswith("/消防设备控制柜")]
    switches = [r for r in regions if r["name"].endswith("手动自动状态转换开关")]
    if len(cabinets) != 1 or len(switches) != 1 or cabinets[0]["confidence"] < .6 or switches[0]["confidence"] < .8:
        return
    box, owner = switches[0]["bbox"], cabinets[0]["bbox"]
    if not contains_detail(box, owner) or not contains_detail(box, row["bbox"]):
        return
    tile = image.crop([round(s * v) for s, v in zip(image.size * 2, box)])
    axis = _diagonal(tile)
    audit = {"method": "lamp_switch_conflict", "switch": box, "axis": axis}
    review.setdefault("instrumentReview", {})[check["label"]] = audit
    if not axis:
        return
    detail = audit["scale"] = acquire(model, image, box, "bank", usage)
    if detail["first"].get("position") != axis or not _side_mark(detail["first"]):
        return
    panel_read = audit["panel"] = acquire(model, image, owner, "panel", usage)
    if panel_read["first"].get("maintenance") != "no":
        return
    votes = audit["lights"] = lamp_votes(image, panel_read)
    lamps = panel_read["first"].get("lit")
    if (len(votes) == 1 and votes[0]["lit"] and votes[0]["mode"] == "auto"
            and all(isinstance(lamp, dict) and point(lamp.get("center"))
                    and (mode_caption(lamp.get("caption")) == "auto"
                         or lamp.get("caption") in ("电源", "电源指示", "电源指示灯")) for lamp in lamps)
            and sum(mode_caption(lamp.get("caption")) == "auto" for lamp in lamps) == 1):
        record(review, check, owner, "控制柜自动指示灯亮，转换开关指向非手动挡。", "refuted")


def panel(model, image, review, detections, usage, check):
    rows = [r for r in review.get("stateReadings", []) if r["part"] == "控制柜"]
    if len(rows) != 1 or review.get("captureContext") != "onsite":
        return
    row = rows[0]
    box, raw = row["bbox"], row["raw"]
    bank = review.get("bankSelectors") or {}
    paired = (
        bank.get("target") == row["id"]
        and bank.get("reason") == "service_not_confirmed"
        and bank.get("position") == "manual"
    )
    dual = (
        raw.get("service") == "normal"
        and raw.get("clear") is True
        and raw.get("manual_light") == raw.get("auto_light") == "on"
    )
    if raw.get("device") != "pump_panel":
        return
    if any(re.search("检修中|维护中|检修牌|检修模式开启|试验中", o["text"]) for o in review["observations"]):
        return
    if bank.get("reason") == "needs_bank_confirmation":
        _confirm_bank(model, image, review, detections, usage, check, row, bank)
        return
    if not (paired or dual):
        _resolve_lamp(model, image, review, detections, usage, check, row)
        if (
            bank.get("reason") in (None, "ambiguous_scale")
            and raw.get("service") in ("unknown", "normal")
            and raw.get("clear") is False
            and raw.get("auto_light") == raw.get("manual_light") == "unknown"
        ):
            if raw.get("pointer") == "unknown":
                verify_selector(model, image, review, detections, usage, check, box)
            elif (is_local_q4(model) and not bank and not review.get("selectorRead") and not row.get("lampStrip")
                  and not row.get("result") and not row.get("localPose") and not review.get("error")
                  and not review.get("followUp", {}).get("error")):
                word = mode_word(raw.get("pointer_text"))
                if word and (raw.get("pointer"), word) in (("manual", "手动"), ("auto", "自动")):
                    verify_selector(model, image, review, detections, usage, check, box, tentative=word)
        return
    views = [acquire(model, image, box, k, usage) for k in ("panel", "upper")]
    audit = {"method": "panel_lights", "views": views}
    review.setdefault("instrumentReview", {})[check["label"]] = audit
    if any(d["first"].get("maintenance") != "no" for d in views):
        return
    votes = [lamp_votes(image, d) for d in views]
    audit["lights"] = votes
    lit = [p for v in votes for p in v if p["lit"]]
    if paired:
        # 两轮独立取景，泵号、挡位与柜体归属必须一致；不对运行或检修工况下结论。
        switches = sorted(
            r["bbox"]
            for r in candidate_regions(detections)
            if r["name"].endswith("手动自动状态转换开关")
            and contains_detail(r["bbox"], box)
            and r["confidence"] >= 0.65
        )
        prior = [s["raw"] for s in bank["reads"]]
        if len(switches) != len(prior) or uniform_bank(prior) != "manual" or lit:
            return
        audit["switches"] = [acquire(model, image, b, "bank", usage) for b in switches]
        fresh = [s["first"] for s in audit["switches"]]
        if uniform_bank(fresh) == "manual" and list(map(bank_mode, prior)) == list(map(bank_mode, fresh)):
            record(review, check, box, "各组泵转换开关的指针均指向手动挡。")
        return
    if {v["mode"] for v in lit} != {"auto"} or raw.get("pointer") not in ("auto", "unknown"):
        return
    # 无机械指向佐证时，自动灯必须在两次取景中落在同一位置。
    corroborated = (
        len(lit) == 2
        and all(sum(p["lit"] for p in v) == 1 for v in votes)
        and math.dist(lit[0]["center"], lit[1]["center"]) < min(image.size) * 0.02
    )
    if corroborated or (
        raw.get("pointer") == "auto"
        and raw.get("pointer_text") == "自动"
        and any(v["mode"] == "manual" and v["bright"] < 12 for v in votes[0])
    ):
        record(review, check, box, "控制柜自动指示灯亮，显示为自动模式。", "refuted")
