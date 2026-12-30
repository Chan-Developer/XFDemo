from flask import Blueprint, g, jsonify, request

from backend.modules.dataset.service import as_int
from backend.modules.history.inspection_history import (
    clear_history,
    create_review,
    delete_history_record,
    delete_review,
    get_history_record,
    list_history,
    review_state,
    send_history_image,
)
from backend.modules.history.report_revision import (
    RevisionConflictError,
    history_write,
    save_report_revision,
)

history_bp = Blueprint("history", __name__)


@history_bp.after_request
def no_cached_answers(response):
    if request.endpoint != "history.history_image":
        response.headers["Cache-Control"] = "private, no-store"
    return response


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
@history_write()
def clear_inspection_history():
    return jsonify(clear_history())


@history_bp.delete("/history/inspections/<record_id>")
@history_write()
def delete_inspection_history(record_id):
    try:
        return jsonify(delete_history_record(record_id))
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.get("/history/inspections/<record_id>/reviews")
def inspection_reviews(record_id):
    try:
        state = review_state(get_history_record(record_id))
        return jsonify(records=state["reviews"], total=len(state["reviews"]), **state)
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.get("/history/inspections/<record_id>/revisions")
def inspection_report_revisions(record_id):
    try:
        record = get_history_record(record_id)
        return jsonify(review_state(record))
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.post("/history/inspections/<record_id>/revisions")
@history_write()
def create_inspection_report_revision(record_id):
    return _save_revision(record_id, request.get_json(silent=True))


def _save_revision(record_id, payload):
    try:
        record = get_history_record(record_id)
        revision, created = save_report_revision(
            record,
            payload,
            g.current_user,
        )
        return jsonify({
            "revision": revision,
            "replayed": not created,
            **review_state(record),
        }), 201 if created else 200
    except RevisionConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.post("/history/inspections/<record_id>/reviews")
@history_write()
def create_inspection_review(record_id):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "复核请求格式错误"}), 400
    if "document" in payload:
        return _save_revision(record_id, payload)
    user = g.current_user
    payload["reviewer"] = user.get("displayName") or user.get("username") or user.get("id")
    payload["recordId"] = record_id
    try:
        return jsonify(create_review(payload, user.get("id")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except KeyError:
        return jsonify({"error": "history record not found"}), 404


@history_bp.delete("/history/reviews/<review_id>")
@history_write()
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
