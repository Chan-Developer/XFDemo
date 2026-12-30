#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import socket
from collections import Counter
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run YOLO detection and emit JSON for XFDemo backend.")
    parser.add_argument("--weights", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image")
    source.add_argument("--worker-fd", type=int)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--device", default="0")
    parser.add_argument("--max-det", type=int, default=50)
    parser.add_argument("--dual-view", action="store_true", help="Fuse original and mirrored 64-class detections")
    return parser.parse_args()


def _family(name: str) -> str:
    # 以权重中的类别名称为准。喷头、阀组和探测器不能按系统大类混在一起。
    if name.startswith("湿式自动喷水灭火系统/洒水喷头/"):
        return "洒水喷头"
    if name.startswith("火灾自动报警系统/点型火灾探测器") or name.endswith("/火灾自动报警系统线路"):
        return "火灾探测器"
    prefix = name.partition("/")[0]
    return "消防供水设施" if prefix == "消防供配电" else prefix


def _iou(a, b):
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    size = sum((v[2] - v[0]) * (v[3] - v[1]) for v in (a, b))
    return width * height / max(1e-9, size - width * height)


def _related_component(name):
    # 只对具备成套部件的设施补查，不用零散管线和异类设备互相背书。
    return name.startswith(("室内消火栓/", "灭火器/", "防火门/", "湿式自动喷水灭火系统/湿式报警阀组/",
                            "火灾自动报警系统/火灾报警控制器")) and not name.endswith("信号线路")


def fuse_views(original, mirrored, names, threshold):
    """同类跨视角一一配对；同一视角的重复框不能互相投票。坐标均已还原到原图。"""
    groups = {}
    candidates = [(p, c, b, view) for view, rows in enumerate((original, mirrored)) for c, p, b in rows]
    for score, cls, box, view in sorted(candidates, reverse=True):
        same = groups.setdefault(cls, [])
        overlap, hit = max(((_iou(box, pair[0][1]), i) for i, pair in enumerate(same)
                            if len(pair) == 1 and pair[0][2] != view), default=(0, -1))
        if overlap >= 0.45:
            same[hit].append((score, box, view))
        else:
            same.append([(score, box, view)])

    merged, support = [], Counter()
    for cls, pairs in groups.items():
        family = _family(names[cls])
        for pair in pairs:
            total = sum(p for p, _, _ in pair)
            box = [sum(p * b[j] for p, b, _ in pair) / total for j in range(4)]
            # 单视角未复现时另一票按零计，不把两次相似预测当独立概率相乘。
            score = total / 2
            if score >= 0.30:
                support[family] += score
            merged.append((score, cls, box, family, pair[0][0], len(pair)))

    peak = max(support.values(), default=0)
    kept = []
    for score, cls, box, family, best, votes in sorted(merged, reverse=True):
        cutoff = threshold
        if peak >= 0.55:
            if support[family] >= min(0.85, peak / 2):
                cutoff = threshold * 0.85
            elif best < 0.80:
                cutoff = max(0.50, threshold)
        if score < cutoff or any(cls == c and _iou(box, b) >= 0.42 for c, _, b, _, _ in kept):
            continue
        kept.append((cls, score, box, votes, False))
    # 只在同组已有强定位时为尚未找到的部件保留一个复查候选；不能级联补框。
    anchors = {_family(names[c]) for c, score, *_ in kept if score >= 0.55}
    found = {row[0] for row in kept}
    for best, cls, box, _ in sorted(candidates, reverse=True):
        if cls in found or best < threshold * 0.60:
            continue
        if _family(names[cls]) in anchors and _related_component(names[cls]):
            kept.append((cls, best, box, 1, True))
            found.add(cls)
    return kept


def _rows(result, flip=False):
    width = result.orig_shape[1]
    for x, y, r, b, confidence, cls in result.boxes.data.cpu().tolist():
        if flip:
            x, r = width - r, width - x
        yield int(cls), confidence, [x, y, r, b]


def predict_components(model, image, args):
    options = dict(conf=min(0.045, args.conf) if args.dual_view else args.conf,
                   imgsz=args.imgsz, device=args.device,
                   max_det=max(75, args.max_det) if args.dual_view else args.max_det, verbose=False)
    result = model.predict(source=str(image), **options)[0]
    if not args.dual_view:
        return result, [(c, p, b, 1, False) for c, p, b in _rows(result)]
    mirrored = model.predict(source=result.orig_img[:, ::-1].copy(), **options)[0]
    merged = fuse_views(_rows(result), _rows(mirrored, flip=True), result.names, args.conf)
    return result, merged[:args.max_det]


def predict_image(model, args, image):
    weights = Path(args.weights)
    if not image.exists():
        raise FileNotFoundError(f"image not found: {image}")
    result, rows = predict_components(model, image, args)
    names = result.names or getattr(model, "names", {}) or {}
    height, width = result.orig_shape[:2]
    detections = []
    for class_id, conf, coords, votes, supplemental in rows:
        x1, y1, x2, y2 = coords
        detections.append({
            "classId": class_id,
            "className": str(names.get(class_id, class_id)),
            "confidence": float(conf),
            "bbox": coords,
            "bboxNorm": [x1 / width, y1 / height, x2 / width, y2 / height] if width and height else [],
            **({"viewVotes": votes, "reviewOnly": supplemental} if args.dual_view else {}),
        })
    return {
        "image": str(image),
        "weights": str(weights),
        "imgsz": args.imgsz,
        "confThreshold": args.conf,
        "device": str(args.device),
        "imageWidth": int(width),
        "imageHeight": int(height),
        "detections": detections,
    }

def main() -> int:
    args = parse_args()
    if not Path(args.weights).is_file():
        raise FileNotFoundError("weights not found")
    from ultralytics import YOLO

    model = YOLO(args.weights)
    if args.worker_fd is not None:
        # 独立通道隔离框架日志；父进程关闭连接时退出并释放显存。
        with socket.socket(fileno=args.worker_fd) as sock, sock.makefile("rb") as requests:
            for line in requests:
                seq, path = json.loads(line)
                payload = predict_image(model, args, Path(path))
                sock.sendall((json.dumps([seq, payload], ensure_ascii=False)+"\n").encode())
        return 0
    payload = predict_image(model, args, Path(args.image))
    print("YOLO_JSON_RESULT=" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
