"""区分上框中部的双矩形固定件和独立摆臂。只有原判未获佐证时才核对。"""

from statistics import median

from PIL import Image, ImageOps

from backend.modules.inspection.detail_reads import ask
from backend.modules.inspection.image_evidence import detail_content, normalized_box, owns_region, review_box

FACE = "只读门框金属构件，不判断合格。观察左右两根闭门器连杆在上框的连接点之间，中央上框正面和下沿是否从左到右完整可见？有无遮挡？核查中央长方形件本身是两个对称固定的扁长矩形（无悬空杆），还是能看到独立的摆动臂接在固定座上且有悬空端？若看不清绝不猜。仅返回 JSON：sides 为是否可见左右两侧各自的连杆及与上框连接点，face 为两连接点之间整个上框中央安装面是否可见，edge 为其下沿是否完整可见，occluded 为有无遮挡，center 为双矩形固定件、摆臂、其他、未知之一，base 和 arm 分别指除两侧闭门器外有无短臂支座、有无独立悬空摆臂。除 center 以外均用布尔值，未知填 null。"


def fixed_pair(tile):
    """上方安装面无突出的暗线；下方有两组左右对称的竖边和横边。"""
    if tile.width < 80 or tile.height < 36:
        return False
    plane = tile.convert("L").resize((120, 60))
    white = median(plane.crop((5, 8, 115, 32)).getdata())
    if white < 150:
        return False
    p = plane.point(lambda value: value * 210 / white).load()
    for y in range(8, 32):
        band = [p[x, y] for x in range(5, 115)]
        if min(band) < 115 or median(band) - min(band) > 70:
            return False

    def rectangle(lo):
        posts = [
            x
            for x in range(lo, lo + 60)
            if any(max(p[x, v] for v in range(y, y + 6)) < 100 for y in range(35, 54))
        ]
        if len(posts) < 4:
            return None
        left, right = min(posts), max(posts)
        if not 26 <= right - left <= 50:
            return None
        if any(min(abs(x - left), abs(x - right)) > 9 for x in posts):
            return None
        if sum(min(p[x, y] for y in range(35, 59)) < 130 for x in range(left, right)) < 0.7 * (right - left):
            return None
        return left, right

    a, b = rectangle(0), rectangle(60)
    return bool(
        a
        and b
        and abs((a[1] - a[0]) - (b[1] - b[0])) <= 10
        and abs(a[1] + b[0] - 119) <= 10
        and b[0] - a[1] >= 8
    )


def empty_mount(rows):
    return len(rows) == 2 and all(
        r.get("center") == "双矩形固定件"
        and all(r.get(k) is True for k in ("sides", "face", "edge"))
        and all(r.get(k) is False for k in ("base", "arm", "occluded"))
        for r in rows
    )


def fixture_windows(image, regions, box):
    """候选物只用于定位，两侧连接点和上框实物共同约束取景。"""
    sides = sorted(r["bbox"] for r in regions if r["name"].endswith("闭门器") and r["confidence"] >= 0.8)
    if len(sides) != 2:
        return False
    left, right = sides
    if not normalized_box(box):
        return False
    x, y, e, f = box
    w = right[2] - left[0]
    mid = (right[2] + left[0]) / 2
    if not (
        left[2] < x < mid < e < right[0]
        and 0 < f - y < (e - x) * 0.5
        and abs(left[3] - right[3]) < 0.1 * w
        and abs(y - max(left[3], right[3])) < 0.06 * w
    ):
        return False
    # 原读数框必须确实落在双矩形件上；不能仅凭没有检出顺序器推断缺失。
    test = [x, y - 1.5 * (f - y), e, f]
    margin = 0.12 * w * image.width / image.height
    coords = [
        left[0] - 0.06 * w,
        min(left[1], right[1]) - margin,
        right[2] + 0.06 * w,
        max(left[3], right[3]) + margin,
    ]
    if min(test + coords) < 0 or max(test + coords) > 1:
        return False

    if not fixed_pair(_crop(image, test)):
        return False
    return test, coords


def _crop(image, box):
    return image.crop([round(z * s) for z, s in zip(box, image.size * 2)])


def inspect_fixture(model, image, regions, header, usage, *, disputed=None):
    """未取景返回 None；已取景但未获双视图确认返回 False，避免重复调用。"""
    old = header.get("reading") or {}
    if (old.get("leaves") != "double" or old.get("header_complete") is not True
            or old.get("joint_visible") is not True):
        return
    if header.get("reason") == "hardware_not_confirmed" and old.get("bbox_format") == "norm1000":
        box = review_box(old.get("bbox"), "norm1000")
    elif header.get("reason") == "requires_independent_detail" and disputed and old.get("mount") == "empty":
        # 空上框通常是宽框；用发生冲突的“在位”读数定位可能被误认的实物。
        box = normalized_box(disputed.get("bbox"))
        upper = normalized_box(header.get("anchor"))
        mount = review_box(old.get("bbox"), old.get("bbox_format", "norm1000"))
        if not box or not upper or not mount or not owns_region(box, upper) or not owns_region(box, mount):
            return
    else:
        return
    windows = fixture_windows(image, regions, box)
    if not windows:
        return
    test, coords = windows
    tile = _crop(image, coords)
    tile = tile.resize((960, round(960 * tile.height / tile.width)), Image.Resampling.LANCZOS)
    rows = [
        ask(model, detail_content(t, FACE), usage)
        for t in (tile, ImageOps.mirror(ImageOps.autocontrast(tile, cutoff=1)))
    ]
    header["fixtureReview"] = {"window": coords, "fixture": test, "views": rows}
    if header.get("reason") == "requires_independent_detail":
        header["fixtureReview"]["disputedBox"] = box
    return empty_mount(rows)
