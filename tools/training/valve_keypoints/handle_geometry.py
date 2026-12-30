"""在同一只阀的接管坐标系中识别手柄外观。无开度标签、角度阈值或颜色规则。"""
import numpy as np

from .actuator_shape import POSES


def projections(xy):
    """归一化正方形窗口内，手柄沿接管和垂直接管的两个投影长度。"""
    xy = np.asarray(xy, dtype=float)
    if (xy.ndim != 3 or xy.shape[1:] != (4, 2) or not np.isfinite(xy).all()
            or (xy < 0).any() or (xy > 1).any()):
        raise ValueError("四点应为同一正方形裁图的相对坐标")
    handle = xy[:, 1] - xy[:, 0]
    pipe = xy[:, 3] - xy[:, 2]
    length = np.linalg.norm(pipe, axis=1)
    valid = (length > 0) & np.any(handle != 0, axis=1)
    along = (handle * pipe).sum(axis=1)
    across = handle[:, 0] * pipe[:, 1] - handle[:, 1] * pipe[:, 0]
    result = np.full((len(xy), 2), np.nan)
    result[valid] = np.abs(np.column_stack((along, across))[valid]) / length[valid, None]
    return result


def fit(xy, labels):
    """只用训练折的粗标坐标，避免折外被测图进入自己的原型。"""
    x = projections(xy)
    y = np.asarray(labels)
    if y.shape != (len(x),) or set(y.tolist()) != set(POSES) or not np.isfinite(x).all():
        raise ValueError("训练需要有效的四点、同向、短投影和横跨标注")
    return np.stack([x[y == label].mean(axis=0) for label in POSES])


def predict(centers, xy):
    centers = np.asarray(centers, dtype=float)
    if centers.shape != (len(POSES), 2) or not np.isfinite(centers).all():
        raise ValueError("外观原型无效")
    distances = np.linalg.norm(projections(xy)[:, None] - centers, axis=2)
    # 转轴与柄端重合，或接管两点退化时，无可辨认姿态。
    return [POSES[d.argmin()] if np.isfinite(d).all() else None for d in distances]
