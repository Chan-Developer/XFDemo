"""隔离在视觉解释器中读支管四点。只返回原图上的位置和外观，不返回阀位。"""
import base64
import io
import json
from pathlib import Path
import sys

from PIL import Image, ImageOps
import torch

from . import handle_geometry, spatial
from .appearance import roi, roi_window, signature


BACKBONE = "03b71d65fb2c73bb0de079a1781009f27a782ec481d2f64ab3bde9b1cdec3000"
PROJECTION = "71eed3cf06478b92b52f4488192c4c89ee0b2dae95136f445a2d62c2753799d8"
CENTERS = "4e73b1f29db477af000f4be88e7dc3ed3b5aeef8197b848fcaa70b5f1e471612"


def measure(root, request):
    weights = (root / "projection.pt").read_bytes()
    centers = (root / "centers.json").read_bytes()
    if signature(weights) != PROJECTION or signature(centers) != CENTERS:
        raise ValueError("支管定位模型摘要不符")
    coef = torch.load(io.BytesIO(weights), weights_only=True, map_location="cpu")
    net = spatial.load_backbone(root / "model.safetensors", BACKBONE)
    raw = base64.b64decode(request["image"].split(",", 1)[1], validate=True)
    with Image.open(io.BytesIO(raw)) as image:
        rgb = ImageOps.exif_transpose(image).convert("RGB")
    records = {}
    # 各阀单独取特征，固定原实验的镜像配对，不受同图其他阀门数量影响。
    for ref, box in request["boxes"].items():
        points = spatial.decode(spatial.features(net, [roi(rgb, box)]) @ coef).tolist()
        left, top, right, bottom = roi_window(rgb, box)
        source = [[left + u * (right-left), top + v * (bottom-top)] for u, v in points[0]]
        records[ref] = dict(bbox=box, window=[left, top, right, bottom], source=source,
                            shape=handle_geometry.predict(json.loads(centers), points)[0])
    return dict(sha=signature(raw), size=rgb.size, records=records)


if __name__ == "__main__":
    torch.set_num_threads(2)
    json.dump(measure(Path(sys.argv[1]), json.load(sys.stdin)), sys.stdout, allow_nan=False)
