"""Qwen4 隔离试验：模型只提供逐项事实，引用由程序生成，判定仍走原有证据校验。"""
import json
import os
import re

from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection.check_plan import claim_key
from backend.modules.inspection.image_evidence import review_box
from backend.modules.inspection.utils import strip_reasoning
from backend.modules.inspection.water_supply import PARTS

COUNT = "灭火器缺失或数量不足"


def enabled(model):
    return os.getenv("XF_Q4_COMPACT_REVIEW") == "1" and is_local_q4(model)


def instance_enabled(model):
    return enabled(model) and os.getenv("XF_Q4_INSTANCE_REVIEW") == "1"


FORMAT = (
    "仅输出一个JSON对象，每个检查编号一行数组，按顺序填：本轮编号、state、kind、原图bbox、"
    "部位和事实(24字内)、readable、coverage_complete，最后两列必须是布尔值。"
    "有可疑迹象即使判uncertain也要写完整七列。无事实时只填编号和uncertain，可加第三列定位框。"
    '格式：{"bbox_format":"norm1000","capture_context":"onsite|product|unknown","scope_complete":false,'
    '"items":[["C1","supported|refuted|uncertain|not_applicable","visual|reading|absence",'
    '[左,上,右,下],"部位和事实",false,false]]}。'
    "scope_complete仅在全部适用范围可核时为true。"
)

COUNT_SCOPE = (
    "只有配置点全貌、配置牌应配数与实有数都清楚，才给数量事实同时填readable=true、"
    "coverage_complete=true。数量明确不足用absence，足额用reading。"
)


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate_json_key")
        result[k] = v
    return result


def parse(text, *, raise_syntax=False):
    # 不从截断的数组中挑出单项，也不允许 JSON 重名字段覆盖相反的状态。
    raw = strip_reasoning(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I)
    try:
        return json.loads(raw, object_pairs_hook=_unique)
    except json.JSONDecodeError:
        if raise_syntax:
            raise
        return None
    except (ValueError, RecursionError):
        return None


def recover_inventory(text):
    """仅允许清单内一个坐标分隔符重复，四个数值和整份清单必须原本就齐全。"""
    try:
        parse(text, raise_syntax=True)
    except json.JSONDecodeError as exc:
        raw, pos = exc.doc, exc.pos
    else:
        return None
    if raw[pos:pos+1] != "," or not re.search(
            r'"bbox"\s*:\s*\[\s*(?:[0-9]{1,4}\s*,\s*){1,3}\Z', raw[:pos]):
        return None
    data = parse(raw[:pos] + raw[pos+1:])
    if (not isinstance(data, dict) or set(data) - {"site"} != {"bbox_format", "parts"}
            or data.get("site", "unknown") not in ("roof", "outdoor", "pump_room", "unknown")
            or data["bbox_format"] != "norm1000" or not isinstance(data["parts"], list)
            or not 1 <= len(data["parts"]) <= 32):
        return None
    for row in data["parts"]:
        if (not isinstance(row, dict) or set(row) != {"part", "bbox"}
                or not isinstance(row["part"], str) or row["part"] not in PARTS
                or not review_box(row["bbox"], "norm1000")):
            return None
    return data


def expand_item(row):
    """还原显式字段，禁止按行号推算项目或补全缺失的事实。"""
    if not isinstance(row, list):
        return row
    if len(row) in (2, 3) and row[1] in ("uncertain", "not_applicable"):
        return dict(label=row[0], state=row[1], focus_bbox=row[2] if len(row) == 3 else None)
    if len(row) != 7 or not all(isinstance(flag, bool) for flag in row[5:]):
        return None
    label, state, kind, box, text, readable, complete = row
    if kind not in ("visual", "reading", "absence") or not isinstance(text, str):
        return None
    fact = dict(kind=kind, bbox=box, text=text, readable=readable, coverage_complete=complete)
    return dict(label=label, state=state, facts=[fact], focus_bbox=box if state == "uncertain" else None)


def recover_wrapper(error, expected):
    """只接受缺少最外层 ] 的单对象包；不截取片段，也不补内部字段。"""
    raw = error.doc.rstrip()
    if not raw.startswith("[") or not raw.endswith("}") or error.pos < len(raw):
        return None
    try:
        data = json.loads(raw[1:], object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"items"}:
        return None
    rows = data["items"]
    if not isinstance(rows, list) or not rows or len(rows) != len(expected):
        return None
    for key, row in zip(expected, rows):
        if (not isinstance(row, list) or len(row) not in (2, 3, 5, 7) or row[0] != key
                or row[1] not in ("supported", "refuted", "uncertain", "not_applicable")):
            return None
        item = expand_item([*row, False, False] if len(row) == 5 else row)
        if not item or (len(row) > 2 and not review_box(row[2 if len(row) == 3 else 3], "norm1000")):
            return None
        if len(row) >= 5 and not row[4].strip():
            return None
    return data


def follow_up_rows(data, audit=None):
    """只兼容补查实测的无歧义写法；外层损坏或同时存在两套编号时不猜。"""
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict) and set(data[0]) == {"items"}:
        data = data[0]
        if audit is not None:
            audit["unwrapped"] = True
    rows = data.get("items") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return None
    expanded = []
    invalid = 0
    for row in rows:
        if isinstance(row, dict):
            if "items" in row:
                return None
            expanded.append(row)
            continue
        if not isinstance(row, list) or not row or not isinstance(row[0], str):
            return None
        if len(row) == 5:
            # 只缺末尾两列时保留原文；绝不能据此确认读数或认定区域已拍全。
            row = [*row, False, False]
            if audit is not None:
                audit.setdefault("omittedFlags", []).append(row[0])
        item = expand_item(row)
        if item is None:
            # 显式坏行也必须参与 decode_checks 的重号检查，不能让另一条同号回答覆盖它。
            if not re.fullmatch(r"C[1-9]\d*", claim_key(row[0]) or ""):
                return None
            expanded.append({"label": row[0], "claim": None})
            invalid += 1
            if audit is not None:
                audit.setdefault("invalidRows", []).append(row[0])
            continue
        expanded.append(dict(label=item["label"], state=item["state"], **item.get("facts", [{}])[0]))
    return None if invalid and invalid == len(rows) else expanded


def parse_appearance(text):
    data = parse(text)
    if not isinstance(data, dict):
        return None
    if "items" not in data:
        return data if isinstance(data.get("checks"), list) and isinstance(data.get("observations"), list) else None
    if "checks" in data or "observations" in data or not isinstance(data["items"], list):
        return None
    if data.get("bbox_format") != "norm1000":
        return None
    checks, observations = [], []
    for item in data["items"]:
        row = expand_item(item)
        if not isinstance(row, dict) or any(k in row for k in ("evidence_ids", "claim", "id")):
            return None
        label = claim_key(row.get("label"))
        if not label or not re.fullmatch(r"C[1-9]\d*", label):
            return None
        facts = row.get("facts", [])
        if not isinstance(facts, list) or any(k in row for k in ("bbox", "text", "kind")):
            return None
        refs = []
        for fact in facts:
            if not isinstance(fact, dict) or any(k in fact for k in ("id", "claim", "label", "state")):
                return None
            ref = f"obs_{len(observations)+1}"
            observations.append(dict(fact, claim=label, id=ref))
            refs.append(ref)
        checks.append(dict(label=label, state=row.get("state"), evidence_ids=refs,
                           focus_bbox=row.get("focus_bbox"),
                           readable=any(f.get("readable") is True for f in facts),
                           coverage_complete=any(f.get("coverage_complete") is True for f in facts)))
    return dict(data, observations=observations, checks=checks)


def component_packet(text, audit, *, framed=False):
    """每个编号独占一行，只有边界明确时才隔离错误值。旧 JSON 整包仍严格解码。"""
    raw = strip_reasoning(text or "").strip()
    if not framed or not re.match(r"^[Rr][0-9]+\s*=", raw):
        audit["receivedFormat"] = "json"
        return parse(raw)
    audit["receivedFormat"] = "id_lines"
    rows = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        # 不从损坏的 JSON 数组里捞片段。缺行首、两个编号粘连或混入说明时拒绝整包。
        head, sep, payload = line.partition("=")
        key = head.strip().upper()
        if (not sep or not re.fullmatch(r"R[1-9][0-9]*", key)
                or "=" in payload or "{" in payload or "}" in payload):
            audit["framingError"] = True
            return None
        try:
            values = json.loads(payload, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            # 仍将坏行的编号送去重检查；同号的另一条有效回复不能覆盖它。
            values = None
        rows.append({"id": key, "v": values})
    return {"items": rows}


def component_rows(data, audit=None):
    """逐条解析显式编号。兼容单行或展开的数组，但不能靠数组位置分配组件。"""
    rows = data.get("items") if isinstance(data, dict) else data
    if isinstance(data, dict) and "id" in data:
        if "items" in data:
            return [], "ambiguous_items"
        rows = [data]
    if not isinstance(rows, list):
        return [], "invalid_json" if data is None else "invalid_items"
    normalized = []
    if audit is not None:
        audit["rowCount"] = len(rows)
    for row in rows:
        if isinstance(row, list) and row and isinstance(row[0], str):
            # 压缩格式 [id,v] 和 [id,identified,clear,state,bbox,text] 共用同一校验。
            row = {"id": row[0], "v": row[1] if len(row) == 2 else row[1:]}
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        # 仅接受显式 R 编号。不能按输出顺序、相同名称或第几张图猜归属。
        match = re.fullmatch(r"(R[1-9][0-9]*)|\[(R[1-9][0-9]*)\]", row["id"].strip().upper())
        if match:
            if "v" in row:
                # 格式错误的显式编号也参与重号检查，不能用一条有效回复掩盖另一条冲突回复。
                values = row["v"]
                # 同一编号下，模型有时将末列作为独立字段返回。仅允许一种无冲突的文本来源。
                if (isinstance(values, list) and len(values) == 4
                        and set(row) in ({"id", "v", "部件名称和事实"}, {"id", "v", "text"})):
                    text = row.get("text", row.get("部件名称和事实"))
                    if isinstance(text, str) and text.strip():
                        values = [*values, text]
                        row = {"id": row["id"], "v": values}
                        if audit is not None:
                            audit.setdefault("separateText", []).append(match[1] or match[2])
                if (set(row) == {"id", "v"} and isinstance(values, list) and len(values) == 5
                        and all(isinstance(v, bool) for v in values[:2])
                        and values[2] in ("defect", "intact", "unknown")):
                    row = dict(zip(("identified", "clear", "state", "bbox", "text"), values))
                else:
                    row = {"invalid": True}
            normalized.append(dict(row, id=match[1] or match[2]))
    if audit is not None:
        audit["unmappedRows"] = len(rows) - len(normalized)
        audit["invalidRows"] = [r["id"] for r in normalized if r.get("invalid")]
    return normalized, ""
