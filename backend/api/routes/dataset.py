import re

from flask import Blueprint, abort, g, jsonify, request, send_from_directory

from backend.config.paths import RESOURCE_ROOT

from backend.modules.dataset.service import as_int, list_ultra_strict_samples, send_dataset_image

dataset_bp = Blueprint("dataset", __name__)
CATALOG = RESOURCE_ROOT / "catalog"


@dataset_bp.before_request
def require_dataset_admin():
    # 登录由全站守卫校验；数据集内所有版本、样图和原图还需要管理员权限。
    if request.method != "OPTIONS" and (g.get("current_user") or {}).get("role") != "admin":
        return jsonify({"error": "仅管理员可查看数据集"}), 403


@dataset_bp.after_request
def protect_dataset_cache(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.vary.add("Cookie")
    return response


@dataset_bp.get("/dataset/catalog")
def dataset_catalog():
    return send_from_directory(CATALOG, "snapshot.json", conditional=True)


@dataset_bp.get("/dataset/examples/<digest>.webp")
def dataset_example(digest):
    # 只提供按缩略图摘要寻址的样例，拒绝原图路径。复用全站登录校验。
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        abort(404)
    return send_from_directory(CATALOG / "examples", digest + ".webp", conditional=True)


@dataset_bp.get("/dataset/ultra-strict/overview")
def legacy_overview():
    return send_from_directory(CATALOG, "legacy.json", conditional=True)


@dataset_bp.get("/dataset/ultra-strict/samples")
def ultra_strict_samples():
    split = request.args.get("split", "train")
    if split not in {"train", "val", "all", "quarantine"}:
        split = "train"
    page = as_int(request.args.get("page"), 1, 1, 100000)
    page_size = as_int(request.args.get("page_size"), 24, 1, 80)
    verdict_filter = request.args.get("verdict", "")
    scope_filter = request.args.get("scope", "")
    defect_filter = request.args.get("defect", "")
    query = request.args.get("q", "")
    return jsonify(list_ultra_strict_samples(split, page, page_size, verdict_filter, scope_filter, defect_filter, query))


@dataset_bp.get("/dataset/image")
def dataset_image():
    raw_path = request.args.get("path", "")
    if not raw_path:
        return jsonify({"error": "missing image path"}), 400
    try:
        return send_dataset_image(raw_path)
    except ValueError:
        return jsonify({"error": "image path is outside allowed dataset root"}), 403
    except FileNotFoundError:
        return jsonify({"error": "image not found"}), 404
