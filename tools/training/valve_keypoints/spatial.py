"""支管阀四点定位：冻结视觉骨干，按空间位置学习四张热图。仅用于离线评测。"""
from pathlib import Path

import numpy as np
import torch
from torch.nn import functional as F

from .appearance import signature

GRID = 28
SWAP = [0, 1, 3, 2]


def points(values, scale=1):
    """旧标注使用百分制，新粗标为相对坐标；必须显式给出量纲。"""
    p = torch.as_tensor(values, dtype=torch.float32).clone() / scale
    if (scale not in (1, 100) or p.shape != (4, 2) or not torch.isfinite(p).all()
            or (p < 0).any() or (p > 1).any() or p[2, 0] >= p[3, 0]
            or torch.equal(p[0], p[1])):
        raise ValueError("四点标注坐标、手柄或左右管点无效")
    return p


def mirror(xy):
    flipped = xy[:, SWAP].clone()
    flipped[..., 0] = 1 - flipped[..., 0]
    return flipped


def _grid(side):
    v = (torch.arange(side) + .5) / side
    return torch.stack(torch.meshgrid(v, v, indexing="xy"), dim=-1)


def maps(xy, side=GRID):
    d = _grid(side)[None, :, :, None, :] - xy[:, None, None, :, :]
    return (-d.square().sum(-1) / (2 * .043**2)).exp()


def decode(values):
    """原图与镜像在同一空间内融合，手柄根尖不交换。"""
    if (values.ndim != 5 or values.size(1) != 2 or values.size(-1) != 4
            or values.size(2) != values.size(3) or not torch.isfinite(values).all()):
        raise ValueError("镜像热图维度或数值无效")
    combined = values[:, 0] + values[:, 1].flip(2)[..., SWAP]
    side = combined.size(1)
    peaks = combined.flatten(1, 2).argmax(1)
    return _grid(side).reshape(-1, 2)[peaks]


def load_backbone(path: Path, digest):
    from safetensors.torch import load_file
    from torchvision.models import wide_resnet50_2

    if signature(path.read_bytes()) != digest:
        raise ValueError("预训练权重不匹配")
    net = wide_resnet50_2(weights=None)
    net.load_state_dict(load_file(str(path), device="cpu"), strict=True)
    # 丢弃图级池化与最深层，保留分辨率不同的手柄边缘和部件上下文。
    return torch.nn.Sequential(*list(net.children())[:7]).requires_grad_(False).eval()


@torch.no_grad()
def features(net, crops):
    rgb = torch.from_numpy(np.stack(crops))
    if rgb.dtype != torch.uint8 or rgb.shape[1:] != (224, 224, 3) or net.training:
        raise ValueError("需使用 224 RGB 裁图及冻结的评估模式骨干")
    x = rgb.float().permute(0, 3, 1, 2) / 255
    x = (x - torch.tensor([.485, .456, .406])[:, None, None]) / torch.tensor([.229, .224, .225])[:, None, None]
    x = torch.stack([x, x.flip(-1)], 1).flatten(0, 1)
    layers = []
    for i, layer in enumerate(net):
        x = layer(x)
        if i >= 4:
            m = F.interpolate(x, size=(GRID, GRID), mode="bilinear", align_corners=False)
            layers.append(F.normalize(m, dim=1).permute(0, 2, 3, 1))
    # 位置基和视觉特征同样交给训练折拟合，不固定阀轴在画面中心。
    delta = _grid(GRID)[:, :, None, :] - _grid(5).reshape(-1, 2)
    radial = (-delta.square().sum(-1) / (2 * .15**2)).exp()
    layers.append(F.normalize(radial, dim=-1).expand(len(x), -1, -1, -1))
    return torch.cat(layers, dim=-1).reshape(len(crops), 2, GRID, GRID, -1)


def moments(x, xy):
    """按训练折累积二阶量，留出图无需进入该函数。"""
    if x.shape[:4] != (len(xy), 2, GRID, GRID) or xy.shape[1:] != (4, 2):
        raise ValueError("图与标注数或尺寸不匹配")
    y = maps(torch.stack((xy, mirror(xy)), 1).flatten(0, 1))
    z = x.flatten(0, 3)
    return z.T @ z, z.T @ y.reshape(-1, 4)


def fit(stats, exclude=None):
    use = [pair for fold, pair in stats.items() if fold != exclude]
    if not use or any(fold < 0 for fold in stats) or (exclude is not None and exclude not in stats):
        raise ValueError("仅可拟合已划分的训练折")
    gram = sum(a.double() for a, _ in use)
    rhs = sum(b.double() for _, b in use)
    penalty = .1 * gram.diagonal().mean()
    gram.diagonal().add_(penalty)
    return torch.linalg.solve(gram, rhs).float()


def projection(xy):
    arm, pipe = (xy[:, k+1] - xy[:, k] for k in (0, 2))
    mag = arm.norm(dim=-1) * pipe.norm(dim=-1)
    dot = (arm * pipe).sum(-1).abs()
    angle = torch.rad2deg(torch.acos((dot / mag.clamp_min(1e-12)).clamp(0, 1)))
    return angle.masked_fill(mag == 0, float("nan"))


def compare(pred, truth):
    if pred.shape != truth.shape or pred.shape[1:] != (4, 2) or not torch.isfinite(pred).all():
        raise ValueError("关键点预测不匹配")
    hits = (pred - truth).norm(dim=-1) <= .10
    angle = (projection(pred) - projection(truth)).abs()
    return dict(hub=hits[:, 0], tip=hits[:, 1], left=hits[:, 2], right=hits[:, 3],
                handle=hits[:, :2].all(1), pipe=hits[:, 2:].all(1), all4=hits.all(1),
                angle=angle <= 15, joint=hits.all(1) & (angle <= 15))
