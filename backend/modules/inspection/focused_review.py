"""只对缺少证据的项目回看原图；补核的事实仍须通过首轮同一套校验。"""
import json
import re

from backend.modules.inspection.availability import invoke_required
from backend.modules.inspection.bound_details import DIRECTION
from backend.modules.inspection.ceiling_focus import is_local_q4
from backend.modules.inspection import compact_review as compact
from backend.modules.inspection.check_plan import check_questions, decode_checks
from backend.modules.inspection.facility_checks import PIN, REVIEW_FOCUS, SEQUENCER, WIRING
from backend.modules.inspection.image_evidence import image_review_content, review_box, same_subject
from backend.modules.inspection.utils import strip_reasoning
from backend.modules.inspection.visual_claims import SITE_SIGN, SPRINKLER


DETAIL = {
    WIRING: (
        "先找灯具的进线口，沿同一根电线回溯到线管或线槽末端，区分金属管、导线和阴影。"
        "只检查管槽保护是否连续，不检查金属线芯。电线本身的绝缘皮不等于保护管。"
        "span填管口到进线口之间实际看到的物体：独立可见的一段电线为wire，连续管槽为conduit，"
        "被遮挡、归属不清或不能区分软管和电线时为unknown。connected表示确定接入该灯具。"
        "管槽中断且导线在管外可见才填gap；能看全该段且管槽连续接至灯具才填continuous。"
        "text写清所见的灯具类型、进线口与管槽末端之间的物体和状态，不复述隐患名称。"
        '只返回JSON：{"span":"wire|conduit|unknown","connected":true,"protection":"gap|continuous|unknown",'
        '"clear":true,"text":"实际可见状态","bbox":[x1,y1,x2,y2]}'
    ),
    PIN: (
        "先看提把与压把铰接位置。区分压力表边、压把根部的小圆孔与握柄上的大开口。"
        "排除铆钉、装饰孔、减重孔和反光，区分金属销钉穿入与孔内深色空腔。"
        "只检查照片可见一侧，销孔归属明确、孔缘完整清楚且孔内确实为空才可填empty和coverage_complete=true。"
        "不能仅因未见拉环判缺失。文字写明压把销孔为空或保险销穿入。"
        "hole仅在销孔明确为空时填empty，能看到保险销穿入时填inserted，否则unknown。"
        '坐标需声明bbox_format。只返回JSON：{"bbox_format":"norm1000","part":"locking_hole|other|unknown",'
        '"hole":"empty|inserted|unknown","clear":true,"coverage_complete":false,'
        '"text":"销孔或保险销的实际可见状态","bbox":[x1,y1,x2,y2]}'
    ),
}


def _detail_reading(label, row, views):
    """专项只读物理属性，不由模型选择标签、决定是否合规。文本和坐标仍过统一证据门。"""
    if not isinstance(row, dict) or row.get("label", label) != label or row.get("clear") is not True:
        return None
    units = row.get("bbox_format", "norm1000")
    box = review_box(row.get("bbox"), units)
    if not box or not any(same_subject(box, v["bbox"]) for v in views):
        return None
    if units == "norm1":
        row = {**row, "bbox": [round(c*1000) for c in box], "bbox_format": "norm1000"}
    if label == WIRING:
        if row.get("connected") is not True or row.get("protection") not in ("gap", "continuous"):
            return None
        positive = row["protection"] == "gap"
        # 区分线芯绝缘与管槽保护。物体和连续性必须一致，文字原样交给通用校验。
        if "span" in row and row["span"] != ("wire" if positive else "conduit"):
            return None
    else:
        if row.get("hole") not in ("empty", "inserted"):
            return None
        positive = row["hole"] == "empty"
        if row.get("part", "locking_hole") != "locking_hole":
            return None
        if positive and row.get("coverage_complete") is not True:
            return None
    state = "supported" if positive else "refuted"
    if row.get("state", state) != state:
        return None
    return {**row, "label": label, "state": state, "kind": "absence" if label == PIN and positive else "visual"}


def _compact_batch(model, content, response, pending, trace):
    audit = {}
    usage = dict(response.usage or {})
    try:
        data = compact.parse(response.content, raise_syntax=True)
        if data is None:
            return None, usage
    except json.JSONDecodeError as exc:
        data = compact.recover_wrapper(exc, pending.values())
        if data is not None:
            audit["recoveredOuterArray"] = True
    if data is None:
        # 一张图最多补发一次，原图、局部和问题均不变。禁止从断包中提取看似完整的证据。
        if not strip_reasoning(response.content) or trace.get("formatRetry"):
            return None, usage
        trace["formatRetry"] = list(pending)
        trace["calls"] = trace.get("calls", 1) + 1
        reminder = (
            "请重新独立核查。只输出一个完整 JSON 对象，不用代码块，最外层不用数组。"
            '开头是 {"items":[ ，结尾是 ]} 。逐项写编号：' + "、".join(pending.values()) +
            "。有事实填七列，最后两列是布尔值；无事实填两列。"
        )
        retry_content = [*content, {"type": "text", "text": reminder}]
        retry = invoke_required(model, [{"role": "user", "content": retry_content}])
        for key, value in (retry.usage or {}).items():
            if isinstance(value, (int, float)):
                usage[key] = usage.get(key, 0) + value
        data = compact.parse(retry.content)
    rows = compact.follow_up_rows(data, audit)
    if audit:
        trace.setdefault("formatVariants", []).append(dict(labels=list(pending), **audit))
    return rows, usage


def review_gaps(model, image, scope, branch, items, detections, views=None, trace=None):
    pending = {item["label"]: f"C{i}" for i, item in enumerate(items, 1)}
    questions = check_questions(items)
    detail = items[0]["label"] if views and len(items) == 1 and items[0]["label"] in DETAIL else None
    concise = not detail and compact.enabled(model)
    prompt = (
        f"本次只补核{scope}以下项目。原图主体框：{items[0].get('subjectBox', detections.get('subjectBox'))}。"
        "先在原图定位，放大核对细节，再回原图确认归属。不得用候选名称、未检测到、猜测或经验作证。\n"
        f"{questions}\n{REVIEW_FOCUS.get(branch, '')}\n"
        "只回答列出的标签，逐项一行。state=supported为异常成立，refuted为有明确相反事实，"
        "uncertain为看不清，not_applicable仅用于明确允许的项目。text写部位和状态，限32字，不写推理、建议或无关细节。"
        "仅在应放区域完全可见、无遮挡且确实为空时用absence且coverage_complete=true。"
        "读字、指针必须用reading且确实可读才写readable=true。阀门只看对应阀位标识，不凭手轮角度。"
        "bbox使用第一张原图的千分制整数坐标，不能用局部图坐标。看不清则只写label和state，不猜答案。"
    )
    prompt += (
        '有疑点也要附具体事实和框。仅返回JSON，每行依次为编号、state、kind、bbox、text、'
        'readable、coverage_complete。无事实只写前两列。'
        '{"items":[["C1","supported|refuted|uncertain|not_applicable","visual|reading|absence",'
        '[左,上,右,下],"部位和事实",false,false]]}' if concise else
        'label只填本轮编号。仅返回JSON：{"items":[{"label":"C1","state":"supported|refuted|uncertain|not_applicable",'
        '"text":"部位和状态","bbox":[100,100,300,300],"kind":"visual|reading|absence",'
        '"readable":false,"coverage_complete":false}]}'
    )
    if DIRECTION in pending and is_local_q4(model):
        prompt += ("先找到手轮下方与栓体连成一体的出水短管，排除旁边的水带接扣。"
                   "沿短管向金属环看伸出方向，以箱体背板为参照，写明栓口轴线是垂直向外还是沿背板横向。"
                   "左右按原图，不按设备自身。栓体在箱子左侧不代表栓口朝左。")
    if SITE_SIGN in pending and is_local_q4(model):
        prompt += ("逐台查周围墙面、立杆、地面和固定或悬挂式标志。设备铭牌不等于现场标志。"
                   "没有挂牌不等于没有其他标志。若确实缺失，写清看全的安装范围和未见的现场标志；"
                   "被遮挡或超出画面时只陈述所见。")
    if concise and SPRINKLER in pending:
        prompt += ("对喷头依次看支架、溅水盘、感温元件，分别看有无附着物，不能以支架代替感温元件。"
                   "排除时写明三处是否裸露；有附着物就写位置和跨缝形态；看不清则说明哪一处。"
                   "白色、明暗或轮廓本身不是喷涂证据。")
    if SEQUENCER in pending:
        prompt += (
            "顺序器的text先写原图实际门扇数（双扇门或单扇门），单扇或门扇数量不明填uncertain。"
            "对双扇门先排除左右闭门器连杆。单独核对中间的顺序器摆臂和它连接门框的固定端。"
            "排除缺失时须在text分别描述摆臂、固定端是否在位，圈住实际部件；只看见一端不能排除。"
            "报告缺失时须交代上框及搭接处是否完整可见、顺序器安装位是否为空。"
            "遮挡、暗装或无法定位安装位均为uncertain，不能推测或照抄提示。"
        )
    if views == [] and branch == "evacuation_passage":
        prompt += "从近处到通道尽头观察可通行区域。说明堆物是否占据通行空间；有人能通过不等于没有占用。"
    if detail:
        prompt = (f"只读{scope}的{detail}所需部位。先用第一张原图确认归属，再看局部。"
                  "不作合规判断。bbox写原图千分制整数，不能用局部坐标。看不清填clear=false，"
                  "coverage_complete仅在部位完整无遮挡时为true。" + DETAIL[detail])
        if detail == PIN:
            prompt += "bbox须圈住销孔或保险销，不能直接照抄取景范围。使用0至1小数时必须写bbox_format=norm1。"
    content = image_review_content(image, prompt, detections, include_review=True, checks=items,
                                   close_up=True, views=views or None)
    response = invoke_required(model, [{"role": "user", "content": content}])
    # 兼容模型省略外层 items 直接返回数组；不从残缺 JSON 中截取个别结论。
    usage = response.usage
    if concise:
        rows, usage = _compact_batch(model, content, response, pending, trace if trace is not None else {})
    else:
        raw = strip_reasoning(response.content).strip()
        try:
            data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I))
        except ValueError:
            return None, usage
        rows = data.get("items") if isinstance(data, dict) else data
    reading = {}
    if detail:
        row = rows[0] if isinstance(rows, list) and len(rows) == 1 else data if rows is None else None
        if isinstance(row, dict):
            reading = {k: row[k] for k in ("span", "connected", "protection", "clear", "hole")
                       if isinstance(row.get(k), (str, bool)) and len(str(row[k])) <= 16}
            if detail == PIN and row.get("hole") == "empty" and (
                row.get("part", "locking_hole") != "locking_hole" or row.get("label", PIN) != PIN
                or row.get("state", "supported") not in ("supported", "uncertain")
                or row.get("coverage_complete") is False
            ):
                reading["conflict"] = True
        fact = _detail_reading(detail, row, views)
        rows = [fact] if fact else [{"label": detail, "state": "uncertain"}]
    if not isinstance(rows, list):
        return None, usage
    observations, checks, errors = [], [], []
    for i, row in enumerate(decode_checks(rows, pending, errors)):
        key = f"focus_{i}"
        checks.append({**row, "evidence_ids": [key]})
        if row.get("state") != "uncertain" or (concise and row.get("text") and row.get("bbox")):
            observations.append({**row, "id": key, "claim": pending[row["label"]]})
    result = {"bbox_format": "norm1000", "observations": observations, "checks": checks}
    if errors:
        result["idErrors"] = errors
    if reading:
        result["detailReading"] = reading
    return result, usage
