"""定位读数而非直接让模型给合规结论。坐标均以经过 EXIF 校正的原图为准。"""

import math
import re

from PIL import Image

from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.image_evidence import detail_content
from backend.modules.inspection.panel_mode import bank_mode

LEVER = """只看图中心管道上的阀门。只定位，不判开关。先沿穿过阀体两端的实际管道判断轴向，忽略相邻管、轮盘和支架。
找与阀杆直接连成一体的长扁手柄。从转轴中心hub连向悬在空中、不连接任何管子的自由端tip。手轮、蜗轮、固定螺栓不是手柄。
坐标是当前局部图的千分制[x,y]，左上角为原点。只有阀轴、手柄末端、同一阀门两端管道均清晰且没有透视缩短时clear才是true。
只输出JSON：{"kind":"lever|wheel|unknown","axis":"horizontal|vertical|unknown","hub":[x,y],"tip":[x,y],"clear":true或false}"""

LIGHTS = """只抄录有明亮发光灯芯的圆形指示灯，按从左到右逐一找灯旁文字，不能将彩色外圈、按钮或反光当发光。
排除液晶、数码管、操作按钮、指针和装饰标识。每个灯的center为当前图左上起算千分制[x,y]。
另外找检修/维护/试验字样的发光灯或挂牌；只有看清检修证据才写yes，面板清楚且没有对应标志写no，否则unknown。
只输出JSON：{"lit":[{"caption":"紧邻标签原文","center":[x,y]}],"maintenance":"yes|no|unknown","panel":"pump|unknown"}"""

BANK = """读中心一个转换开关。按从左到右抄录三个刻度和泵号。只检查三角尖、白色短标线或指针指向的印字，
不是长柄尾部。禁止从其它开关推测，任一档文字不清或无明确指针则clear为false。
只输出JSON：{"marks":["左","中","右"],"marker":"triangle|needle|unknown","position":"left|center|right|unknown",
"pointer_text":"指向的刻度原文","clear":true或false}"""


def point(p):
    return isinstance(p, list) and len(p) == 2 and all(type(n) is int and 0 < n < 1000 for n in p)


def lever_pair(first, rotated, pipe_axis=None):
    """同一视野顺时针旋转九十度，再反投影。拒绝端点互换、跳到相邻阀或斜交。"""
    for row in (first, rotated):
        if (
            row.get("kind") != "lever"
            or row.get("clear") is not True
            or row.get("axis") not in ("vertical", "horizontal")
            or not point(row.get("hub"))
            or not point(row.get("tip"))
        ):
            return None
    if pipe_axis is None and rotated["axis"] == first["axis"]:
        return None
    if pipe_axis not in (None, "horizontal", "vertical"):
        return None
    for part in ("hub", "tip"):
        x, y = rotated[part]
        if math.dist(first[part], (y, 1000 - x)) > 85:
            return None
    votes = set()
    for turn, row in enumerate((first, rotated)):
        if math.dist(row["hub"], (500, 500)) > 260 or not all(20 < n < 980 for n in row["tip"]):
            return None
        dx, dy = [abs(x - y) for x, y in zip(row["hub"], row["tip"])]
        if max(dx, dy) < max(125, 2.3 * min(dx, dy)):
            return None
        # 已有独立管轴时只用模型定位手柄，避免把横柄本身当作横管。
        horizontal = (pipe_axis == "horizontal") != bool(turn) if pipe_axis else row["axis"] == "horizontal"
        parallel = (dx > dy) == horizontal
        votes.add("open" if parallel else "closed")
    return votes.pop() if len(votes) == 1 else None


def aggregate_valves(poses, roles):
    if not poses or len(poses) != len(roles):
        return None
    if "closed" in poses:
        return "supported"
    if all(p == "open" for p in poses) and sorted(roles) == sorted(["进水口", "出水口"]):
        return "refuted"


def mode_caption(word):
    if not isinstance(word, str):
        return None
    hit = re.fullmatch(r"(手动|自动)(?:运行|指示|模式)(?:灯)?", re.sub(r"\s", "", word))
    if hit:
        return "manual" if hit[1] == "手动" else "auto"


def uniform_bank(rows):
    seen, modes = set(), set()
    if len(rows) not in (2, 3):
        return None
    for row in rows:
        value = bank_mode(row)
        if not value or seen.intersection(value[1]):
            return None
        seen.update(value[1])
        modes.add(value[0])
    return modes.pop() if len(modes) == 1 else None


def acquire(model, source, box, kind, usage, *, lever_span=1.24):
    w, h = source.size
    x, y, r, b = [v * s for v, s in zip(box, (w, h, w, h))]
    if kind == "lever":
        d = max(r - x, b - y) * lever_span
        x, y, r, b = (x + r) / 2 - d, (y + b) / 2 - d, (x + r) / 2 + d, (y + b) / 2 + d
    if kind == "bank":
        dx, dy = r - x, b - y
        x, y, r, b = x - 0.18 * dx, y - 0.37 * dy, r + 0.18 * dx, b + 0.12 * dy
    if kind == "upper":
        b = y + 0.65 * (b - y)
    window = [max(0, round(x)), max(0, round(y)), min(w, round(r)), min(h, round(b))]
    im = source.crop(window)
    if min(im.size) < 16:
        return {"kind": kind, "bbox": box, "window": window, "first": {}}
    if max(im.size) < 480:
        scale = min(3, 480 / max(im.size))
        im = im.resize(tuple(round(s * scale) for s in im.size), Image.Resampling.LANCZOS)
    prompt = {"lever": LEVER, "bank": BANK, "panel": LIGHTS, "upper": LIGHTS}[kind]
    result = ask(model, detail_content(im, prompt), usage)
    data = {"kind": kind, "bbox": box, "window": window, "first": result}
    if kind == "lever" and result.get("kind") == "lever" and result.get("clear") is True:
        rotated = im.transpose(Image.Transpose.ROTATE_270)
        data["rotated"] = ask(model, detail_content(rotated, prompt), usage)
        data["pose"] = lever_pair(result, data["rotated"])
    return data
