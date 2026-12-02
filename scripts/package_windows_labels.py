"""Build an offline X-AnyLabeling kit from verified local release artifacts."""
import argparse
import ast
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import onnxruntime as ort
import yaml


ENCODER = "model/sam2.1_hiera_base_plus.encoder.onnx"
DECODER = "model/sam2.1_hiera_base_plus.decoder.onnx"
ASSETS = (
    "software/X-AnyLabeling-v4.1.1-CPU.exe",
    "software/XAnyLabeling_LICENSE.txt",
    "software/SOURCE_AND_HASH.txt",
    ENCODER, DECODER,
)


def build(old, weights, benchmark, output, sample):
    result = json.loads(benchmark.read_text())
    session = ort.InferenceSession(str(weights), providers=["CPUExecutionProvider"])
    meta = ast.literal_eval(session.get_modelmeta().custom_metadata_map["names"])
    names = [meta[i] for i in range(64)]
    if len(meta) != 64 or names != result["names"] or session.get_outputs()[0].shape[1] != 68:
        raise ValueError("Class order or detector dimensions do not match benchmark")
    if "test" not in result["splits"]:
        raise ValueError("Incomplete benchmark")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        candidate = Path(tmp) / "kit.zip"
        with ZipFile(old) as source, ZipFile(candidate, "w", ZIP_DEFLATED, compresslevel=1) as dest:
            root = "Fire64/"
            for asset in ASSETS:
                key, = [k for k in source.namelist() if k.endswith("/" + asset)]
                with source.open(key) as inp, dest.open(root + asset, "w") as out:
                    shutil.copyfileobj(inp, out, 1 << 20)
            dest.write(weights, root + "model/best.onnx")
            dest.write(benchmark, root + "benchmark.json")
            dest.write(sample, root + "sample/" + sample.name)
            dest.writestr(root + "classes.txt", "\n".join(names) + "\n")
            dest.writestr(root + "START.bat", '@echo off\r\nstart "" "%~dp0software\\X-AnyLabeling-v4.1.1-CPU.exe"\r\n')
            for mode, conf in (("balanced", result["balanced"]), ("recall", 0.1)):
                config = dict(type="yolov8_sam2", name="_custom_fire64_" + mode,
                              display_name="消防组件64类 " + mode, model_path="../model/best.onnx",
                              encoder_model_path="../" + ENCODER,
                              decoder_model_path="../" + DECODER, iou_threshold=0.45,
                              conf_threshold=conf, classes=names)
                dest.writestr(root + f"config/fire64_{mode}.yaml", yaml.safe_dump(config, allow_unicode=True, sort_keys=False))
            dest.writestr(root + "README_CN.txt", (
                "消防组件 64 类离线自动标注（Windows x64 CPU）\n"
                "先解压整个目录，再双击 START.bat，打开 sample 中的图片或自己的图片。\n"
                "在自动标注面板加载自定义模型 config/fire64_balanced.yaml，运行后检查并保存多边形。\n"
                "要尽量找全可切换 fire64_recall.yaml，需要人工删除更多误框。\n"
                "classes.txt 每行一个类别，从第 1 行对应模型 ID 0 到第 64 行对应 ID 63。\n"
                "YOLO 提议组件位置，SAM 根据位置生成轮廓；有候选不代表合规，也不保证轮廓准确。\n"
                "benchmark.json 评估的是组件框，不是分割精度。检测权重 SHA256："
                + hashlib.sha256(weights.read_bytes()).hexdigest() + "\n"
            ).encode("utf-8-sig"))
        with ZipFile(candidate) as archive:
            if bad := archive.testzip():
                raise ValueError("Archive verification failed: " + bad)
        candidate.replace(output)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("old", "weights", "benchmark", "output", "sample"):
        p.add_argument("--" + name, type=Path, required=True)
    build(**vars(p.parse_args()))
