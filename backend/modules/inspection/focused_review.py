"""只对缺少证据的项目回看原图；补核的事实仍须通过首轮同一套校验。"""
import json
import re

from backend.modules.inspection.availability import invoke_required
from backend.modules.inspection.check_plan import check_questions
from backend.modules.inspection.facility_checks import REVIEW_FOCUS
from backend.modules.inspection.image_evidence import image_review_content
from backend.modules.inspection.utils import strip_reasoning


def review_gaps(model, image, scope, branch, items, detections):
    pending = {item["label"] for item in items}
    questions = check_questions(items)
    prompt = (
        f"本次只补核{scope}以下项目。原图主体框：{detections.get('subjectBox')}。"
        "先在原图定位，放大核对细节，再回原图确认归属。不得用候选名称、未检测到、猜测或经验作证。\n"
        f"{questions}\n{REVIEW_FOCUS.get(branch, '')}\n"
        "只回答列出的标签，逐项一行。state=supported为异常成立，refuted为有明确相反事实，"
        "uncertain为看不清，not_applicable仅用于明确允许的项目。text写部位和状态，限32字，不写推理、建议或无关细节。"
        "仅在应放区域完全可见、无遮挡且确实为空时用absence且coverage_complete=true。"
        "读字、指针必须用reading且确实可读才写readable=true。阀门只看对应阀位标识，不凭手轮角度。"
        "bbox使用第一张原图的千分制整数坐标，不能用局部图坐标。看不清则只写label和state，不猜答案。"
        '仅返回JSON：{"items":[{"label":"原标签","state":"supported|refuted|uncertain|not_applicable",'
        '"text":"部位和状态","bbox":[100,100,300,300],"kind":"visual|reading|absence",'
        '"readable":false,"coverage_complete":false}]}'
    )
    content = image_review_content(image, prompt, detections, include_review=True, checks=items, close_up=True)
    response = invoke_required(model, [{"role": "user", "content": content}])
    # 兼容模型省略外层 items 直接返回数组；不从残缺 JSON 中截取个别结论。
    raw = strip_reasoning(response.content).strip()
    try:
        data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I))
    except ValueError:
        return None, response.usage
    rows = data.get("items") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return None, response.usage
    observations, checks = [], []
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or row.get("label") not in pending:
            continue
        key = f"focus_{i}"
        checks.append({**row, "evidence_ids": [key]})
        if row.get("state") != "uncertain":
            observations.append({**row, "id": key})
    return {"bbox_format": "norm1000", "observations": observations, "checks": checks}, response.usage
