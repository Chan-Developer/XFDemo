"""区分壁挂终端和报警主机；把可见的面板提示与设备停用分开记录。"""
import re

from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.image_evidence import (
    _open_image, candidate_regions, image_review_content, normalized_box, same_subject,
)
from backend.modules.inspection.visual_claims import PANEL


WALL_SCOPE = "壁挂报警装置"
WALL_READ = (
    "先看现场，再核对局部。区分并排的报警按钮与壁挂显示装置、完整的火灾报警主机和其他电器。"
    "小屏幕不是主机证据。button表示可见有消防图形或文字的实体按钮，display表示旁边独立显示装置。"
    "只看面板正面是否被物品挡住，无遮挡才填unobstructed=true。clear表示设备外形可辨，不要求读字。"
    "screen_readable只表示屏幕上的当前提示能否逐字看清。回看原图，stairs指同一处可见楼梯踏步，"
    "sounder指同一墙面另有可辨认的火灾声光警报器，不凭红色判断。"
    '只返回JSON：{"device":"wall_display|controller|other|unknown","button":false,'
    '"display":false,"unobstructed":false,"clear":false,"screen_readable":false,"stairs":false,"sounder":false}'
)


def _wall_pair(model, image, owner, regions, usage, *, visual_retry=False):
    x, y, r, b = owner
    if r-x > .25 or b-y > .25:
        return None
    boxes = []
    for region in regions:
        if not region["name"].endswith(("/消火栓按钮", "/手动火灾报警按钮")):
            continue
        left, top, right, bottom = region["bbox"]
        if (same_subject(owner, region["bbox"]) or min(b, bottom) <= max(y, top)
                or max(x-right, left-r) > max(r-x, right-left)):
            continue
        boxes.append([min(left,x), min(top,y), max(right,r), max(bottom,b)])
    if not boxes and visual_retry:
        # 视觉补定位的显示盘可能没有手报检测框。保留两侧，仍由模型核对是否并排。
        boxes.append([max(0, x-(r-x)), y, min(1, r+(r-x)), b])
    for box in boxes:
        parts = image_review_content(image, WALL_READ, {}, close_up=True,
                                     views=[{"name": "相邻壁挂设备", "bbox": box}])
        if len(parts) < 4:
            return None
        row = ask(model, parts, usage)
        if row.get("device") == "wall_display" and all(row.get(k) is True for k in ("button","display","clear")):
            result = {"kind": "station", "bbox": box, "unobstructed": row.get("unobstructed") is True,
                      "unreadable": row.get("screen_readable") is False}
            for key in ("stairs", "sounder"):
                if row.get(key) is True:
                    result[key] = True
            return result
    return None


def _washed_out(image, box):
    source = _open_image(image)
    if source is None:
        return False
    x, y, r, b = [v*s for v, s in zip(box, source.size*2)]
    dx, dy = .2*(r-x), .2*(b-y)
    if min(dx, dy) < 6:
        return False
    # 忽略边框。只有屏幕中心大面积高光饱和时，才否决该屏的文字读数。
    patch = source.crop((x+dx, y+dy, r-dx, b-dy)).convert("L")
    return sum(patch.histogram()[248:]) >= .90 * patch.width * patch.height


def _screen_signal(review, screen):
    for obs in review["observations"]:
        if (obs.get("claim", PANEL) != PANEL or obs.get("kind") != "reading" or not obs.get("readable")
                or not same_subject(obs["bbox"], screen)):
            continue
        text = obs["text"]
        if re.search(r"历史|记录|按键|菜单|测试|演示|模糊|疑似|未见|没有|无法|看不清", text):
            continue
        if not re.search("状态栏|显示屏|液晶屏|屏幕", text):
            continue
        for name in ("火警", "故障", "屏蔽"):
            match = re.search(name + r"[：:数\s]*([0-9]{1,5})(?![0-9])", text)
            if match and int(match[1]) > 0:
                return {"kind": "signal", "name": name, "evidenceId": obs["id"]}


def inspect_panel(model, image, review, detections, usage):
    """可直接说明的屏幕状态无需泛化复问。无明确证据时仍走原有局部复核。"""
    owner = normalized_box(detections.get("subjectBox"))
    if not owner or review.get("captureContext") == "product":
        return False
    regions = [r for r in candidate_regions(detections) if r["confidence"] >= .65]
    parts = {r["name"].split("/")[-1] for r in regions if same_subject(r["bbox"], owner)}
    screens = [r["bbox"] for r in regions if r["name"].endswith("/报警控制器显示器")
               and same_subject(r["bbox"], owner)]
    result = None
    if (not parts.intersection({"火灾报警控制器", "报警控制器按键", "消防联动控制盘"})
            and not any(c.get("state") == "supported" for c in review["checks"])):
        result = _wall_pair(model, image, owner, regions, usage, visual_retry=detections.get("visualRetry"))
        if result:
            review["checkPlan"].update(scope=WALL_SCOPE, branch="alarm_station", items=[])
            review["checks"] = []
    if not result and len(screens) == 1:
        screen = screens[0]
        w = (screen[2]-screen[0])*detections.get("imageWidth", 0)
        h = (screen[3]-screen[1])*detections.get("imageHeight", 0)
        if _washed_out(image, screen):
            result = {"kind": "overexposed", "bbox": screen}
        elif w >= 96 and h >= 32:
            result = _screen_signal(review, screen)
        if result:
            result["keys"] = "报警控制器按键" in parts
            for check in review["checks"]:
                if check["label"] == PANEL and (result["kind"] == "overexposed" or check["state"] != "supported"):
                    check.update(state="uncertain", evidence_ids=[])
    if result:
        review["panelReview"] = result
        return True
    if len(screens) == 1 and "报警控制器按键" in parts and "报警控制器指示灯" in parts:
        review["visiblePanel"] = True
    return False


def panel_summary(result):
    if result["kind"] == "station":
        fact = "报警按钮和壁挂显示装置可见"
        if result.get("stairs"):
            fact = "楼梯旁可见报警按钮和壁挂显示装置"
        if result.get("sounder"):
            fact += "，同墙可见火灾声光警报器"
        if result["unobstructed"]:
            fact += "，按钮前无遮挡"
        if result.get("stairs") and result["unreadable"]:
            return fact + "。显示盘当前状态不清。", "请补拍楼梯入口上方的疏散标志区域，并近拍显示盘和指示灯。"
        if result["unreadable"]:
            return fact + "。显示文字不清，无法核实报警信息。", "请近拍壁挂显示屏上的提示文字。"
        return fact + "。", "请核对壁挂显示装置的提示内容。"
    if result["kind"] == "signal":
        name = result["name"]
        return f"报警控制器屏幕有{name}提示。", f"请值班人员立即核对{name}详情和对应点位。"
    parts = "显示屏和按键" if result.get("keys") else "显示屏"
    return f"报警控制器{parts}可见。屏幕过曝，无法读出状态栏。", "请降低曝光，近拍主屏状态栏和指示灯标识。"
