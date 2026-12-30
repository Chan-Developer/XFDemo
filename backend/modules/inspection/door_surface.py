"""只认可同一门框内两扇门共同的外观观察，不合并分属两侧的五金。"""
import re

from backend.modules.inspection.image_evidence import candidate_regions, owns_region

SURFACE = "防火门门扇或门框可见破损"
_CLEAR = re.compile(
    r"(?:双扇|两扇|左右两扇)?门扇[和及与、]门框(?:表面|外观|本体)?(?:均)?"
    r"(?:平整|完整|完好|清晰可见|可见)?[，,。；]?"
    r"(?:未见|未发现|没有|无)(?:明显|可见)?(?:破洞[、或及]断裂|断裂[、或及]破洞|破损)[。.]?"
)


def paired_surface(text, box, detections):
    if not _CLEAR.fullmatch(text):
        return False
    regions = candidate_regions(detections, limit=None)
    frames = [r["bbox"] for r in regions if r["name"] == "防火门/门框" and r["confidence"] >= .60]
    leaves = sorted(r["bbox"] for r in regions if r["name"] == "防火门/门扇" and r["confidence"] >= .65)
    if len(frames) != 1 or len(leaves) != 2:
        return False
    frame = frames[0]
    x, y, r, b = frame
    w, h = r - x, b - y
    left, right = leaves
    # 两扇必须在同一框内相邻、基本等高；外开的门、横梁、邻门或只拍了一扇均不合并。
    if (abs(left[2] - right[0]) > .08*w or left[0] - x > .15*w or r - right[2] > .15*w
            or any(not owns_region(leaf, frame) or leaf[2]-leaf[0] < .2*w
                   or abs(leaf[1]-y) > .15*h or abs(leaf[3]-b) > .15*h for leaf in leaves)):
        return False
    # 容许定位误差，不允许整幅场景替代两扇门的局部核验。
    return (box != [0., 0., 1., 1.] and owns_region(box, frame) and all(
        abs(v - t) <= .12*scale for v, t, scale in zip(box, frame, (w, h, w, h))
    ) and all(
        min(box[2], c)-max(box[0], a) >= .9*(c-a) and min(box[3], d)-max(box[1], t) >= .9*(d-t)
        for a, t, c, d in leaves
    ))
