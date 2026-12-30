"""投影提示后的第二证据链。数据不足保留提示，不得凭短柄或墙影确定开闭。"""

from math import dist

from PIL import Image, ImageOps

from backend.modules.inspection.detail_reads import ask, record
from backend.modules.inspection.image_evidence import detail_content
from backend.modules.inspection.instrument_reads import LEVER, lever_pair, point

INDICATOR = "只抄录中心支管阀门本身的实物结构，不判开闭。不能用切断的管道、柄身长短、墙上影子、标牌、箭头或相邻阀门猜测。能否看清扁柄与阀杆实物连接并有独立的开度指示、阀轴凹槽或机械限位？只返回JSON：joint 为是否看清阀杆与扁柄连接，inlet 和 outlet 为是否看到本阀前后两侧管道，indicator 为刻字指针、阀轴槽线、机械止挡、无、未知之一，position 为该标志明确显示的开、关、未知之一，tip 为阀柄自由端方向（朝镜头、背镜头、向左、向右、未知），note 为依据。前三项用布尔值，看不清填false。"


def marked_closed(rows):
    # 不采用运行要求的挂牌，也不把没有刻字的限位、槽线直接译为关。
    return len(rows) == 2 and all(
        all(r.get(k) is True for k in ("joint", "inlet", "outlet"))
        and r.get("indicator") == "刻字指针"
        and r.get("position") == "关"
        for r in rows
    )


def confirmed_cross(signs, coords, pipe_axis):
    if not marked_closed(signs) or len(coords) != 3 or pipe_axis not in ("horizontal", "vertical"):
        return False
    a, b, c = coords
    if a.get("axis") != pipe_axis or lever_pair(a, c) != "closed":
        return False
    if b.get("kind") != "lever" or b.get("axis") != pipe_axis or b.get("clear") is not True:
        return False
    # 镜像必须同时对齐轴心和自由端，不能把邻阀或同一个点当作两端。
    if any(not point(b.get(k)) or dist(a[k], (1000 - b[k][0], b[k][1])) > 85 for k in ("hub", "tip")):
        return False
    dx, dy = [abs(x - y) for x, y in zip(b["hub"], b["tip"])]
    along, cross = (dx, dy) if pipe_axis == "horizontal" else (dy, dx)
    return cross >= max(125, 2.3 * along)


def inspect_witness(model, image, review, check, audit, usage):
    if check.get("evidenceBasis") != "projection_risk":
        return
    line = audit["lines"][audit["selected"]]
    box = line["valve"]
    x, y, e, f = [n * s for n, s in zip(box, image.size * 2)]
    l, t = (x + e) / 2, (y + f) / 2
    length = max(e - x, f - y)
    witness = audit["directWitness"] = {"size": [round(e - x), round(f - y)], "reason": "clipped"}
    if min(l, t, image.width - l, image.height - t) < length * 0.92:
        return

    def crop(factor):
        d = length * factor
        return image.crop([round(z) for z in (l - d, t - d, l + d, t + d)]).resize(
            (512, 512), Image.Resampling.LANCZOS
        )

    tile = crop(0.72)
    rows = [
        ask(model, detail_content(tt, INDICATOR), usage)
        for tt in (tile, ImageOps.mirror(ImageOps.autocontrast(tile, cutoff=1)))
    ]
    witness["marks"] = rows
    if not marked_closed(rows):
        witness["reason"] = (
            "unverified_joint" if any(r.get("joint") is not True for r in rows) else "no_closed_indicator"
        )
        return
    # 拐弯处大框长边不能当作局部阀管轴向；需另有直接管段证据。
    if audit["projection"] == "riser_crossing":
        witness["reason"] = "bent_pipe"
        return
    a, b, c, d = [n * s for n, s in zip(line["pipe"], image.size * 2)]
    if not (a < l < c and c - a >= 3 * (d - b)):
        witness["reason"] = "pipe_axis"
        return
    tile = crop(0.92)
    coords = [
        ask(model, detail_content(tt, LEVER), usage)
        for tt in (tile, ImageOps.mirror(tile), tile.transpose(Image.Transpose.ROTATE_270))
    ]
    witness["coords"] = coords
    if not confirmed_cross(rows, coords, "horizontal"):
        witness["reason"] = "pose_disagreement"
        return
    witness["reason"] = None
    witness["priorEvidenceIds"] = list(check["evidence_ids"])
    check["evidenceBasis"] = "direct_indicator"
    line["state"] = "closed"
    record(review, check, box, "报警支管阀门刻字指针指向关位，手柄与接管垂直。")
