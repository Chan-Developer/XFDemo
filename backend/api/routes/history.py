from flask import Blueprint, g, jsonify, request

from backend.modules.dataset.service import as_int
from backend.modules.history.inspection_history import (
    clear_history,
    create_review,
    delete_history_record,
    delete_review,
    get_history_record,
    list_history,
    list_reviews,
    send_history_image,
)
from backend.modules.history.report_revision import (
    RevisionConflictError,
    create_report_revision,
    report_revision_state,
)

history_bp = Blueprint("history", __name__)


@history_bp.get("/history/inspections")
def inspection_history():
    page = as_int(request.args.get("page"), 1, 1, 100000)
    page_size = as_int(request.args.get("page_size"), 12, 1, 80)
    verdict_filter = request.args.get("verdict", "")
    query = request.args.get("q", "")
    review_status = request.args.get("review_status", "")
    if review_status not in ("", "pending", "confirmed", "edited", "rejudged", "restored",
                             "reviewed", "corrected"):
        return jsonify({"error": "复核状态无效"}), 400
    return jsonify(list_history(page, page_size, verdict_filter, query, review_status))


@history_bp.delete("/history/inspections")
def clear_inspection_history():
    return jsonify(clear_history())


@history_bp.delete("/history/inspections/<record_id>")
def delete_inspection_history(record_id):
    try:
        return jsonify(delete_history_record(record_id))
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.get("/history/inspections/<record_id>/reviews")
def inspection_reviews(record_id):
    return jsonify(list_reviews(record_id))


@history_bp.get("/history/inspections/<record_id>/revisions")
def inspection_report_revisions(record_id):
    try:
        record = get_history_record(record_id)
        return jsonify(report_revision_state(record))
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.post("/history/inspections/<record_id>/revisions")
def create_inspection_report_revision(record_id):
    try:
        record = get_history_record(record_id)
        revision = create_report_revision(
            record,
            request.get_json(silent=True) or {},
            g.current_user,
        )
        return jsonify({
            "revision": revision,
            **report_revision_state(record),
        }), 201
    except RevisionConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.post("/history/inspections/<record_id>/reviews")
def create_inspection_review(record_id):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "复核请求格式错误"}), 400
    user = g.current_user
    payload["reviewer"] = user.get("displayName") or user.get("username") or user.get("id")
    payload["recordId"] = record_id
    try:
        return jsonify(create_review(payload))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.delete("/history/reviews/<review_id>")
def delete_inspection_review(review_id):
    try:
        return jsonify(delete_review(review_id))
    except KeyError:
        return jsonify({"error": "review not found"}), 404


@history_bp.get("/history/image/<path:filename>")
def history_image(filename):
    try:
        return send_history_image(filename, preview=request.args.get("preview") == "1")
    except ValueError:
        return jsonify({"error": "image path is outside allowed history root"}), 403
    except FileNotFoundError:
        return jsonify({"error": "image not found"}), 404
