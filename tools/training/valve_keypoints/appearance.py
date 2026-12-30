"""训练池内的单阀外观探针。只比较图级风险线索，不把标签当成机械开度。"""
import argparse
from collections import Counter
import hashlib
import io
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps


def signature(raw):
    return hashlib.sha256(raw).hexdigest()


def read_image(path, digest):
    raw = path.read_bytes()
    if signature(raw) != digest:
        raise ValueError("图像来源已变化")
    with Image.open(io.BytesIO(raw)) as im:
        return ImageOps.exif_transpose(im).convert("RGB")


def fingerprints(image):
    """16x16 水平差分指纹，合并镜像；仅用于分组，不作为模型特征。"""
    gray = image.convert("L").resize((17, 16), Image.Resampling.LANCZOS)
    a = np.asarray(gray)
    return [int.from_bytes(np.packbits(x[:, 1:] > x[:, :-1]).tobytes(), "big") for x in (a, a[:, ::-1])]


def near(a, b):
    return min((v ^ b[0]).bit_count() for v in a) <= 16


def group_ids(items, events):
    # 合并相似画面的连通分量，不能把同组拆到拟合和验证两边。
    groups = list(range(len(items)))
    for i, row in enumerate(items):
        for j in range(i):
            if groups[i] != groups[j] and (events[i] == events[j] or near(row, items[j])):
                source, dest = sorted((groups[i], groups[j]), reverse=True)
                groups = [dest if g == source else g for g in groups]
    return np.array(groups)


def split(groups, held, blocked):
    exclude = set(groups[blocked])
    hold = set(groups[held]) - exclude
    fold = {}
    for g in sorted(set(groups) - exclude - hold):
        fold[g] = len(fold) % 5
    return np.array([-2 if g in exclude else -1 if g in hold else fold[g] for g in groups])


def roi_window(image, xyxy):
    x, y, r, b = np.asarray(xyxy, dtype=float) * (image.size * 2)
    if not (0 <= x < r <= image.width and 0 <= y < b <= image.height):
        raise ValueError("无效阀门框")
    d = max(r-x, b-y) * .92
    cx, cy = (x+r)/2, (y+b)/2
    return round(cx-d), round(cy-d), round(cx+d), round(cy+d)


def roi(image, xyxy):
    return np.asarray(image.crop(roi_window(image, xyxy)).resize((224, 224), Image.Resampling.LANCZOS))


def training(data, images, digest, eligible):
    raw = (data/"candidates.json").read_bytes()
    rough = json.loads((data/"rough.json").read_bytes())
    if not digest == signature(raw) == rough["manifest"]:
        raise ValueError("未匹配冻结清单")
    held = {r["id"] for r in rough["rows"] if r["split"] == "hold"}
    items = json.loads(raw)
    if len({r["sha256"] for r in items}) != len(items) or not held <= set(range(len(items))):
        raise ValueError("候选重复或划分越界")
    labels, features, prints, indices = [], [], [], []
    for i, row in enumerate(items):
        if row["sha256"] not in eligible:
            continue
        indices.append(i)
        if Path(row["image"]).name != row["image"]:
            raise ValueError("非训练清单文件名")
        im = read_image(images/row["image"], row["sha256"])
        if list(im.size) != row["size"]:
            raise ValueError("图像朝向不匹配")
        cx, cy, w, h = row["box"]
        labels.append({"有隐患": 1, "无隐患": 0}[row["image_tag"]])
        features.append(roi(im, [cx-w/2, cy-h/2, cx+w/2, cy+h/2]))
        prints.append(fingerprints(im))
    return np.array(labels), features, prints, np.array([i in held for i in indices]), indices


def descriptors(crops, weights, method="both"):
    if method in ("hog", "both"):
        hog = cv2.HOGDescriptor((64, 64), (16, 16), (8, 8), (8, 8), 9)
        yield "hog", np.stack([hog.compute(cv2.resize(cv2.cvtColor(x, cv2.COLOR_RGB2GRAY),
                                                      (64, 64))).ravel() for x in crops])
    if method == "hog":
        return
    # 只用通用预训练骨干；不装载可能见过评测图的消防微调权重。
    from ultralytics import YOLO
    if not weights.is_file():
        raise FileNotFoundError(weights)
    model = YOLO(str(weights))
    vectors = []
    for start in range(0, len(crops), 8):
        frames = [np.ascontiguousarray(x[:, :, ::-1]) for x in crops[start:start+8]]
        vectors.extend(v.detach().cpu().numpy().ravel() for v in model.embed(
            frames, imgsz=224, embed=[4, 6, 9], device="cpu", verbose=False))
    yield "yolo", np.stack(vectors)


def fit_predict(x, labels, test):
    """按类平衡的岭回归。只用当前拟合折做中心化，输出有符号间隔而非概率。"""
    if set(labels.tolist()) != {0, 1}:
        raise ValueError("拟合折须包含正反两类")
    means = np.stack([x[labels == k].mean(0) for k in (0, 1)])
    center = means.mean(0)
    def normalize(a):
        z = a.astype(np.float64) - center
        return z / np.maximum(np.linalg.norm(z, axis=1, keepdims=True), 1e-9)
    z = normalize(x)
    penalty = 2 * np.bincount(labels)[labels] / len(labels)
    coef = np.linalg.solve(z @ z.T + np.diag(penalty), 2. * labels - 1)
    return normalize(test) @ (z.T @ coef)


def metrics(labels, values):
    pos = values > 0
    tp, fp = int(sum(pos & (labels == 1))), int(sum(pos & (labels == 0)))
    fn, tn = int(sum(~pos & (labels == 1))), int(sum(~pos & (labels == 0)))
    return dict(tp=tp, fp=fp, fn=fn, tn=tn,
                balanced=(tp/(tp+fn)+tn/(tn+fp))/2 if tp+fn and tn+fp else None)


def run(data, images, digest, weights, manifest, eligible, method="both"):
    targets, test, exclude_hashes, exclude_prints = [], [], set(), []
    for item in manifest:
        image = read_image(Path(item["file"]), item["sha"])
        exclude_hashes.add(item["sha"])
        exclude_prints.append(fingerprints(image))
        for ref, box in item["boxes"].items():
            targets.append(str(item["id"])+":"+ref)
            test.append(roi(image, box))
    y, train, prints, held, indices = training(data, images, digest, eligible)
    source = json.loads((data/"candidates.json").read_bytes())
    rows = [source[i] for i in indices]
    events = [eligible[r["sha256"]] for r in rows]
    if not all(events):
        raise ValueError("缺少拍摄批次")
    groups = group_ids(prints, events)
    blocked = np.array([r["sha256"] in exclude_hashes or any(near(p, e) for e in exclude_prints)
                        for r, p in zip(rows, prints)])
    folds = split(groups, held, blocked)
    fit, hold = np.where(folds >= 0)[0], np.where(folds == -1)[0]
    selected = fit.tolist() + hold.tolist()
    result = dict(manifest=digest, weights=signature(weights.read_bytes()) if method != "hog" else None,
                  candidate_ids=indices,
                  groups=groups.tolist(), splits=folds.tolist(), blocked=np.where(blocked)[0].tolist(),
                  train=len(fit), hold=len(hold), counts=dict(Counter(map(int, y[fit]))), models={})
    for name, matrix in descriptors([train[i] for i in selected]+test, weights, method):
        scores = np.zeros(len(y))
        x = np.zeros((len(y), matrix.shape[1]))
        x[selected] = matrix[:len(selected)]
        for fold in range(5):
            ii = np.where((folds >= 0) & (folds != fold))[0]
            jj = np.where(folds == fold)[0]
            scores[jj] = fit_predict(x[ii], y[ii], x[jj])
        hold_scores = fit_predict(x[fit], y[fit], matrix[len(fit):])
        scores[hold] = hold_scores[:len(hold)]
        result["models"][name] = dict(cv=metrics(y[fit], scores[fit]), hold=metrics(y[hold], scores[hold]),
            development=dict(zip(targets, hold_scores[len(hold):].tolist())),
            scores=[dict(id=indices[i], actual=int(y[i]), score=float(scores[i])) for i in selected])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "images", "weights", "manifest", "out", "eligible"):
        parser.add_argument("--"+key, required=True, type=Path)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--method", choices=("hog", "yolo", "both"), default="both")
    args = parser.parse_args()
    result = run(args.data, args.images, args.digest, args.weights, json.loads(args.manifest.read_text()),
                 json.loads(args.eligible.read_text()), args.method)
    with args.out.open("x") as stream:
        json.dump(result, stream, indent=2)
    for name, obj in result["models"].items():
        print(name, obj["cv"], obj["hold"], obj["development"])
