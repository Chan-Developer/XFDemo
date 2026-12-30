"""湿式报警阀局部定位。提供取景和外观线索，开闭仍由专项模型读图。"""
import base64
from collections import Counter
import hashlib
import json
from math import atan2, ceil, degrees, isfinite
import os
import subprocess
from time import perf_counter

from backend.config.paths import ARTIFACT_ROOT, PROJECT_ROOT
from backend.infrastructure.vision import yolo_detector
from .availability import ComponentError
from .image_evidence import candidate_regions, review_box, same_subject
from .valve_context import PARTS, PREFIX, ROLES


def main_locations(batch, size):
    """只给同组主阀提供查找起点，框心连线既不是管轴也不是操作柄方向。"""
    bodies = [p for p in batch if p["name"] == PARTS[0]]
    if not size or len(bodies) != 1:
        return ""
    body = bodies[0]
    x, y, r, b = body["bbox"]
    links = []
    for p in batch:
        if p["name"] not in ROLES[:2] or p.get("group") != body.get("group"):
            continue
        left, top, right, bottom = p["bbox"]
        dx = (left + right - x - r) * size[0] / 2
        dy = (top + bottom - y - b) * size[1] / 2
        if not (round(dx) or round(dy)):
            continue
        angle = round(degrees(atan2(abs(dx), abs(dy))))
        links.append(f"{p['id']}{p['name']}在{body['id']}湿式报警阀的"
                     f"{('左' if dx < 0 else '右') if round(dx) else ''}"
                     f"{('上' if dy < 0 else '下') if round(dy) else ''}方，框心连线偏离画面竖直约{angle}°")
    if not links:
        return ""
    return ("\n主管定位：" + "；".join(links) + "。沿两者之间的粗管追到主阀两侧法兰，"
            "再从该阀转轴看操作件。框心连线仅用于找位置，实际接管以画面为准。")


def local_projection(result, target, window, size):
    if result["id"] != target["id"] or result["bbox"] != target["bbox"] or result["size"] != list(size):
        raise ComponentError("支管位置来源不匹配")
    name = {"along": "沿管", "cross": "横跨接管", "short": "只见较短投影，可能是朝向镜头的柄端"}
    if result["shape"] is None:
        return ""
    x, y, r, b = window
    if not all(x <= u < r and y <= v < b for u, v in result["source"]):
        return ""
    local = [[round(1000*(u-x)/(r-x)), round(1000*(v-y)/(b-y))] for u, v in result["source"]]
    hub, tip, a, c = local
    return (f"\n{target['id']}局部图千分坐标：候选转轴{hub}、柄端{tip}、接管两点{a}和{c}。"
            f"局部外观候选：{name[result['shape']]}。点位可能不准，结合照片核实。")


def missing_branches(targets):
    """只在已有报警管线且未找到该组阀门时补检，不将管线框直接作为阀门。"""
    fixed = {p.get("group") for p in targets if p.get("name") == ROLES[2]}
    cores = {p.get("group") for p in targets if p.get("name") == PARTS[0]}
    pipes = [p for p in targets if p.get("name") == "报警管路"]
    return [p for p in pipes if p.get("group") in cores - fixed]


def detail_window(box, size):
    """新附件按自身位置向外取整，不从已放大的邻域图二次裁切。"""
    x, y, r, b = box
    w, h = size
    return [int(x*w), int(y*h), ceil(r*w), ceil(b*h)]


def neighbourhood(box, size):
    """按实物大小取上下文，既保留候选，也让模型能找到旁边未出框的同类附件。"""
    w, h = size
    x, y, r, b = box
    pad = max(1, round(2 * max((r - x) * w, (b - y) * h)))
    return [max(0, round(x*w) - pad), max(0, round(y*h) - pad),
            min(w, round(r*w) + pad), min(h, round(b*h) + pad)]


def original_box(local, window, size):
    """局部图千分制坐标还原到原图；不把越界、倒置或空框裁成有效证据。"""
    box = review_box(local, "norm1000")
    if not box:
        return None
    x, y, r, b = window
    return [(offset + fraction * span) / side for fraction, offset, span, side in zip(
        box, (x, y, x, y), (r-x, b-y, r-x, b-y), size * 2)]


def review_candidates(targets, extra, valve_names):
    pipes = [p for p in targets if p["name"] == "报警管路"]
    missing = missing_branches(targets)
    proposed = []
    for row in candidate_regions(extra, include_review=True, limit=None):
        if row["name"] != PREFIX + ROLES[2]:
            continue
        box = row["bbox"]
        owners = [p for p in pipes if same_subject(box, p["bbox"]) or same_subject(p["bbox"], box)]
        if len(owners) != 1 or owners[0] not in missing:
            continue
        if any(p["name"] in valve_names and same_subject(box, p["bbox"]) for p in targets):
            continue
        pipe = owners[0]
        target = dict(row, name=ROLES[2], id=pipe["id"] + "V", parent=pipe["id"], reviewOnly=True)
        if "group" in pipe:
            target["group"] = pipe["group"]
        proposed.append(target)
    counts = Counter(p.get("group") for p in proposed)
    return [p for p in proposed if counts[p.get("group")] == 1]


def supplement(image, targets, valve_names):
    if not missing_branches(targets):
        return [], None
    started = perf_counter()
    extra = yolo_detector.run_yolo_detection(image, task="unified", review_size=1536)
    if extra.get("reason") or extra.get("imgsz") != 1536:
        raise ComponentError("支管局部定位失败，请稍后重试")
    return review_candidates(targets, extra, valve_names), dict(
        imgsz=extra["imgsz"], seconds=round(perf_counter()-started, 3), readings=[])


def projections(image, targets):
    """可选视觉资产。每次读图只启动一次 CPU 定位，执行器不接触历史答案。"""
    root = ARTIFACT_ROOT / "valve_pose"
    boxes = {p["id"]: p["bbox"] for p in targets if p.get("name") == ROLES[2]}
    if not boxes or not root.is_dir():
        return {}
    try:
        digest = hashlib.sha256(base64.b64decode(image.split(",", 1)[1], validate=True)).hexdigest()
        python = os.getenv("XF_POSE_PYTHON") or str(yolo_detector.YOLO_PYTHON)
        # 视觉环境也有一个名为 tools 的包，从项目的训练目录启动以消除同名歧义。
        proc = subprocess.run(
            [python, "-B", "-m", "valve_keypoints.measure", str(root)],
            cwd=PROJECT_ROOT / "tools" / "training", env={**os.environ, "CUDA_VISIBLE_DEVICES": ""},
            input=json.dumps(dict(image=image, boxes=boxes)), text=True, capture_output=True,
            check=True, timeout=40)
        reply = json.loads(proc.stdout)
        records = reply["records"]
        if reply["sha"] != digest or set(records) != set(boxes):
            raise ValueError("图片或编号不匹配")
        for ref, item in records.items():
            pts = item["source"]
            if (item["bbox"] != boxes[ref] or item["shape"] not in (None, "along", "cross", "short")
                    or len(pts) != 4 or not all(len(p) == 2 and all(map(isfinite, p)) for p in pts)):
                raise ValueError("定位结果无效")
            item.update(id=ref, size=reply["size"], sha=digest)
        return records
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, IndexError) as exc:
        raise ComponentError("支管四点定位失败，请检查视觉模型服务") from exc
