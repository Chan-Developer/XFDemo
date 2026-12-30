"""门顶取景与端点回投。模型的枚举和文字不能代替同一位置的几何证据。"""
import math

from PIL import Image, ImageOps

from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.image_evidence import _open_image, detail_content, normalized_box, review_box, same_subject

CLOSER = "防火门闭门器可见破损"


def _chain(view, mirror):
    """仅验证明确下垂的细杆，不用未找到下垂反推连接正常。"""
    if not isinstance(view, dict) or view.get("shape") != "dangling":
        return None
    text = view.get("feature")
    if not isinstance(text, str) or not text.strip() or any(
            t in text for t in ("暗处", "遮挡", "出画", "不清", "无法", "疑似", "可能", "固定在")):
        return None
    points = []
    for key in ("mount", "elbow", "tip"):
        point = view.get(key)
        if not isinstance(point, list) or len(point) != 2 or not all(type(v) is int and 0 < v < 1000 for v in point):
            return None
        x, y = point
        points.append((1000-x if mirror else x, y))
    (x0, y0), (_, y1), (x2, y2) = points
    if not y0 < y1 < y2 or y2-y0 < 120 or abs(x2-x0) > y2-y0:
        return None
    return points


def aligned_tip(forward, reverse, window):
    """两视角取点需回到同一根杆；一致只产生候选，仍须核验安装座归属。"""
    left = _chain(forward, False)
    right = _chain(reverse, True)
    if not left or not right or not isinstance(window, (tuple, list)) or len(window) != 4:
        return None
    if not all(type(k) is int and k >= 0 for k in window):
        return None
    a, b, c, d = window
    if min(c-a, d-b) < 96 or any(math.dist(p, q) > 75 for p, q in zip(left, right)):
        return None
    x, y = left[-1]
    return [round(a + x*(c-a)/1000), round(b + y*(d-b)/1000)]


LOCATE = """查找与消防箱分离、供人进出的建筑门。只接受有门框、门扇和闭门器的通行门，排除设备箱门。
先看上框左右两侧，正常折臂两端有固定点，中央顺序器单臂不能当作断开。仅当侧边闭门器杆件明确脱开时提供所在侧。
只返回JSON，门框整体坐标0至1000：{"pedestrian_door":true,"frame":[左,上,右,下],"detached":"left|right|unknown"}"""
POINTS = """仅定位侧边闭门器折臂，忽略中央顺序器、门框边和电线。沿安装座、关节至自由端逐点定位。
两端固定填fixed，只有一端明确脱开、垂落在空中填dangling。没有杆、模糊、出画均为unknown。
坐标按当前图左上为原点，0至1000。只输出JSON：
{"shape":"fixed|dangling|unknown","mount":[x,y],"elbow":[x,y],"tip":[x,y],"feature":"端点与周边的接触关系"}"""


HEADER = """只查通行门的固定上横框，不能包含开向两侧的门扇。沿横框从左到右找两端与竖框的交点。
另找闭门器连杆在横框上的固定座和末端。两端均固定则填connected；若末端悬在空中且未连接门扇填free；
不可见填unknown。只返回当前图的0到1000坐标JSON：
{"left":[x,y],"right":[x,y],"bracket":[x,y],"end":[x,y],"contact":"connected|free|unknown","hardware":"closer|sequencer|unknown"}"""


def on_header(row, window, mount, tip, side):
    """独立验证上固定点与自由端落在同一套五金上，不能把中央顺序器当作掉杆。"""
    if row.get("hardware") != "closer" or row.get("contact") != "free":
        return False
    x, y, r, b = window
    points = []
    for key in ("left", "right", "bracket", "end"):
        p = row.get(key)
        if not isinstance(p, list) or len(p) != 2 or not all(type(t) is int and 0 < t < 1000 for t in p):
            return False
        points.append((x+p[0]*(r-x)/1000, y+p[1]*(b-y)/1000))
    left, right, seat, end = points
    span = right[0]-left[0]
    if span < 120 or abs(right[1]-left[1]) > .25*span:
        return False
    fraction = (seat[0]-left[0])/span
    # 中部有可能是顺序器。侧区边界模糊时，交给端点特写再辨，不能只靠“垂下”。
    if not (0 <= fraction < .5 if side == "left" else .5 < fraction <= 1):
        return False
    top = left[1]+fraction*(right[1]-left[1])
    # 以实际杆长排除中央的短拨片，三个视角的投影须在同一侧、同一杆件上。
    return (abs(seat[1]-top) <= .08*span and math.dist(seat, mount) <= .075*span
            and math.dist(end, tip) <= .075*span and end[1]-seat[1] >= max(32, .16*span)
            and abs(mount[0]-(left[0]+right[0])/2) > .075*span)


def probe_link(model, image, owner, usage):
    """主体只占小块画面时，补看旁边的通行门。局部无法证实时不新增排除项。"""
    owner = normalized_box(owner)
    if not owner or (owner[2]-owner[0])*(owner[3]-owner[1]) >= .1:
        return None
    im = _open_image(image)
    if im is None:
        return None
    loc = ask(model, detail_content(im, LOCATE), usage)
    box = review_box(loc.get("frame"), "norm1000")
    side = loc.get("detached")
    audit = {"locator": loc}
    if (not box or loc.get("pedestrian_door") is not True or side not in ("left", "right")
            or same_subject(box, owner) or same_subject(owner, box)):
        return audit
    w, h = im.size
    x, y, r, b = box
    if (r-x)*w < 180 or (b-y)*h < 240:
        return audit
    # 以整图比例补足上下文，防止不准的小框把连杆裁掉。
    left, right = (x-.18, (x+r)/2+.05) if side == "left" else ((x+r)/2-.05, r+.18)
    win = [max(0, round(left*w)), max(0, round((y-.15)*h)), min(w, round(right*w)),
           min(h, round((y+.55*(r-x)*w/h)*h))]
    roi = im.crop(win)
    forward, reverse = [ask(model, detail_content(view, POINTS), usage) for view in (roi, ImageOps.mirror(roi))]
    tip = aligned_tip(forward, reverse, win)
    audit.update(window=win, forward=forward, reverse=reverse, tip=tip)
    if tip:
        a, t, c, d = win
        chain = [(a+(c-a)*forward[k][0]/1000, t+(d-t)*forward[k][1]/1000) for k in ("mount","elbow","tip")]
        if abs(chain[0][1]/h-y) > .15*(b-y) or chain[-1][1]-chain[0][1] < 32:
            return audit
        header = [max(0,round((x-.14)*w)), t, min(w,round((r+.14)*w)), d]
        check = ask(model, detail_content(im.crop(header), HEADER), usage)
        audit.update(headerWindow=header, header=check)
        if not on_header(check, header, chain[0], tip, side):
            audit["reason"] = "unconfirmed_joint"
            return audit
        # 特写独立核验：不能将正常折弯、滑轨、短拨片或出画当作自由端。
        pad = int(.5*(tip[1]-chain[0][1]))
        window = [max(0, tip[0]-pad), max(0, round(chain[0][1])-pad//2),
                  min(w, tip[0]+pad), min(h, tip[1]+pad//2)]
        question = """检查中间杆件的两端和关节。不要根据向下姿态推断连接情况。
仅输出JSON，只有能看清杆件的两个端点才填both_visible为true，遮挡、出画或暗处均为false。
{"type":"articulated_arm|wire|single_bar|unknown","both_visible":true或false,
"upper":"attached|free|unknown","lower":"attached|free|unknown","detail":"说明固定点、肘部与末端接触情况"}"""
        end = ask(model, detail_content(im.crop(window), question), usage)
        audit.update(jointWindow=window, joint=end)
        if (end.get("type") != "articulated_arm" or end.get("both_visible") is not True
                or end.get("upper") != "attached" or end.get("lower") != "free"
                or not end.get("detail") or any(t in str(end["detail"]) for t in ("遮挡", "出画", "看不清", "无法"))):
            audit["reason"] = "unconfirmed_contact"
            return audit
        xs, ys = zip(*chain)
        region = [max(0, (min(xs)-8)/w), max(0, (min(ys)-8)/h), min(1, (max(xs)+8)/w), min(1, (max(ys)+8)/h)]
        if not same_subject(region, owner):
            audit["region"] = region
    return audit
