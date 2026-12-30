"""单只报警管路阀的外观分型，不输出实际开度或是否有隐患。"""
import numpy as np

POSES = ("along", "short", "cross")


def descriptor(features, cells):
    """空间骨干输出 [图片, 原/镜像, y, x, 通道]；不使用固定网格的位置编码。"""
    a = np.asarray(features)
    if (a.ndim != 5 or a.shape[1] != 2 or a.shape[2] != a.shape[3] or
            not len(a) or not a.shape[-1] or cells < 1 or a.shape[2] % cells or
            not np.isfinite(a).all()):
        raise ValueError("镜像或网格尺寸无效")
    step = a.shape[2] // cells
    grid = a.reshape(len(a), 2, cells, step, cells, step, a.shape[-1])
    return grid.mean(axis=(3, 5)).reshape(len(a), 2, -1)


def _unit(matrix):
    return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-9)


def fit(x, labels, classes=POSES, *, detail=None):
    """按指定类别均衡的岭回归。镜像与原图必须在划分后才展开。"""
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(labels)
    if (x.ndim != 3 or x.shape[1] != 2 or not x.shape[2] or not np.isfinite(x).all()
            or len(classes) < 2 or len(set(classes)) != len(classes)
            or y.shape != (len(x),) or set(y.tolist()) != set(classes)):
        raise ValueError("训练输入须成对且各类齐全")
    if detail is not None:
        detail = np.asarray(detail, dtype=np.float64)
        if detail.shape != x.shape or not np.isfinite(detail).all():
            raise ValueError("局部特征须与原框逐实例配对")
        x = np.concatenate((x, detail), axis=1)
    views = x.shape[1]
    center = np.stack([x[y == k].mean(axis=(0, 1)) for k in classes]).mean(axis=0)
    z = _unit(x.reshape(len(x) * views, -1) - center)
    target = (np.repeat(y, views)[:, None] == np.asarray(classes)).astype(float)
    counts = target.sum(axis=0)
    # 同一实例的多组视野平分原权重，重复原框时正则强度不变。
    penalty = len(classes) * (target @ counts) / len(z) * (views / 2)
    dual = np.linalg.solve(z @ z.T + np.diag(penalty), target)
    return center, z.T @ dual


def predict(model, x):
    """返回拟合时类别顺序的相对分数，不把分差解释为置信度。"""
    center, weights = model
    x = np.asarray(x, dtype=np.float64)
    if x.shape != (len(x), 2, len(center)) or not len(x) or not np.isfinite(x).all():
        raise ValueError("待测特征尺寸或数值无效")
    pair = _unit(x.reshape(len(x) * 2, -1) - center) @ weights
    return pair.reshape(len(x), 2, weights.shape[1]).mean(axis=1)


def out_of_fold(x, labels, folds, groups, classes=POSES, *, detail=None):
    folds = np.asarray(folds)
    labels = np.asarray(labels)
    if (folds.shape != (len(x),) or labels.shape != folds.shape or len(groups) != len(x)
            or not np.issubdtype(folds.dtype, np.integer) or (folds < 0).any()
            or len(set(folds)) < 2):
        raise ValueError("只接受已分组的拟合样本")
    if detail is not None:
        detail = np.asarray(detail)
        if detail.shape != x.shape:
            raise ValueError("局部特征须与原框逐实例配对")
    seen = {}
    for group, fold in zip(groups, folds):
        if group is None or seen.setdefault(group, fold) != fold:
            raise ValueError("同一组不能跨折")
    scores = np.empty((len(x), len(classes)))
    for fold in np.unique(folds):
        valid = folds == fold
        support = None if detail is None else detail[~valid]
        model = fit(x[~valid], labels[~valid], classes, detail=support)
        scores[valid] = predict(model, x[valid])
    return scores


def confusion(truth, scores, classes=POSES):
    if (scores.shape != (len(truth), len(classes)) or not np.isfinite(scores).all()
            or len(set(classes)) != len(classes) or not set(truth) <= set(classes)):
        raise ValueError("标签或预测分数无效")
    rows = np.zeros((len(classes), len(classes)), dtype=int)
    np.add.at(rows, ([classes.index(k) for k in truth], scores.argmax(axis=1)), 1)
    return rows
