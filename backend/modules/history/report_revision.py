from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from backend.config.paths import INSPECTION_HISTORY_DIR
from backend.modules.history.report_document import (
    FIELD_LIMITS,
    VERDICT_LABELS,
    changed_report_fields,
    default_review_note,
    normalize_report_document,
    parse_report_document,
    render_report_document,
    report_document_hash,
)


REPORT_REVISION_FILE = INSPECTION_HISTORY_DIR / "report_revisions.jsonl"
_REVISION_LOCK = threading.RLock()


class RevisionConflictError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def _editor_payload(user: dict[str, Any] | None) -> dict[str, str]:
    payload = user or {}
    return {
        "id": str(payload.get("id") or ""),
        "name": str(
            payload.get("displayName")
            or payload.get("username")
            or "当前用户"
        )[:80],
    }


def _read_all_unlocked() -> list[dict[str, Any]]:
    if not REPORT_REVISION_FILE.exists():
        return []
    revisions: list[dict[str, Any]] = []
    with REPORT_REVISION_FILE.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                revisions.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return revisions


def read_report_revisions(record_id: str = "", reverse: bool = True) -> list[dict[str, Any]]:
    with _REVISION_LOCK:
        revisions = _read_all_unlocked()
    if record_id:
        revisions = [
            revision
            for revision in revisions
            if revision.get("recordId") == record_id
        ]
    if reverse:
        revisions.reverse()
    return revisions


def report_revisions_by_record() -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for revision in read_report_revisions():
        grouped.setdefault(str(revision.get("recordId") or ""), []).append(revision)
    return grouped


def _model_document(record: dict[str, Any]) -> dict[str, Any]:
    document = record.get("modelReportDocument")
    if isinstance(document, dict):
        try:
            return normalize_report_document(document)
        except ValueError:
            pass
    return parse_report_document(record.get("response") or "")


def _screening_view(record: dict[str, Any], verdict: str) -> dict[str, Any] | None:
    """从最终核验记录提取只读展示字段。旧报告没有逐项数据时仍按原文展示。"""
    stages = (record.get("trace") or {}).get("stages") or []
    for stage in reversed(stages):
        if stage.get("superseded"):
            continue
        data = (stage.get("evidenceReview") or {}).get("screening")
        if not data:
            continue
        if not data.get("facility") or data.get("result") != VERDICT_LABELS[verdict]:
            return None
        linked = "valvePositions" in (stage.get("evidenceReview") or {})
        items = data.get("findings") or []
        fields = ("category", "description", "detail", "action")
        if not isinstance(items, list) or (verdict == "suspected") != bool(items):
            return None
        if any(not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in fields)
               for item in items):
            return None
        return {
            "facility": data["facility"],
            "findings": [{**{k: item[k] for k in fields},
                          **({"level": item["level"]} if item.get("level") == "suspected" or (linked and item.get("level") == "confirmed") else {})}
                         for item in items],
            "notes": data.get("notes", []),
            **({"scene": data["scene"]} if linked and items and isinstance(data.get("scene"), str) and data["scene"] else {}),
            **({"basis": data["basis"]} if isinstance(data.get("basis"), str) and data["basis"] else {}),
        }
    return None


def report_revision_state(
    record: dict[str, Any],
    revisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    model_document = _model_document(record)
    record_revisions = (
        revisions
        if revisions is not None
        else read_report_revisions(str(record.get("id") or ""))
    )
    latest = record_revisions[0] if record_revisions else None
    effective_document = normalize_report_document(
        latest.get("document") if latest else model_document
    )
    changed_from_model = changed_report_fields(model_document, effective_document)
    status = "pending" if not latest else ("corrected" if changed_from_model else "reviewed")
    # 本次操作与生效稿的来源是两回事：确认已修订的版本，不会把它变回模型原稿。
    if not latest:
        kind = "pending"
    elif "verdict" in changed_from_model:
        kind = "rejudged"
    elif changed_from_model:
        kind = "edited"
    elif latest.get("action") == "restore" or latest.get("changedFields"):
        kind = "restored"
    else:
        kind = "confirmed"
    findings_changed = bool({"verdict", "conclusion"}.intersection(changed_from_model))
    effective_response = render_report_document(effective_document)
    # 展示数据不写回修订稿、不参与哈希。改判、改正文或改建议后以人工原文为准。
    screening = _screening_view(record, model_document["verdict"])
    if screening:
        model_document["screening"] = screening
        if set(changed_from_model) <= {"regulations"}:
            effective_document["screening"] = screening
    return {
        "modelReportDocument": model_document,
        "modelVerdict": VERDICT_LABELS[model_document["verdict"]],
        "verdict": VERDICT_LABELS[effective_document["verdict"]],
        "labels": [] if findings_changed else record.get("labels") or [],
        "suspectedLabels": [] if findings_changed else record.get("suspectedLabels") or [],
        "modelResponse": record.get("response") or render_report_document(model_document),
        "effectiveReportDocument": effective_document,
        "effectiveResponse": effective_response,
        "responseExcerpt": effective_response[:500],
        "reportRevisions": record_revisions,
        "reportRevisionSummary": {
            "status": status,
            "kind": kind,
            "count": len(record_revisions),
            "latest": latest,
            "hasReview": bool(record_revisions),
            "hasCorrection": bool(changed_from_model),
            "findingsChanged": findings_changed,
        },
        "reviewNote": str((latest or {}).get("reviewNote") or ""),
    }


def create_report_revision(
    record: dict[str, Any],
    payload: dict[str, Any] | None,
    editor: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("复核请求格式错误")
    request_data = payload
    record_id = str(record.get("id") or "")
    if not record_id:
        raise ValueError("检测记录 ID 不能为空")

    model_document = _model_document(record)
    action = request_data.get("action")
    if action not in (None, "confirm", "correct", "restore"):
        raise ValueError("复核操作无效")
    document = request_data.get("document")
    if not isinstance(document, dict) or not isinstance(document.get("verdict"), str):
        raise ValueError("请提交完整的复核报告")
    for field, limit in FIELD_LIMITS.items():
        text = document.get(field)
        if not isinstance(text, str) or len(text.replace("\r\n", "\n").strip()) > limit:
            raise ValueError(f"报告各项应为不超过 {limit} 字的文本")
    revised_document = normalize_report_document(document)
    review_note = request_data.get("reviewNote", "")
    if not isinstance(review_note, str) or len(review_note.strip()) > 2000:
        raise ValueError("复核说明应为不超过 2000 字的文本")
    review_note = review_note.strip()
    requested_base = str(request_data.get("baseRevisionId") or "")

    with _REVISION_LOCK:
        all_revisions = _read_all_unlocked()
        record_revisions = [
            revision
            for revision in all_revisions
            if revision.get("recordId") == record_id
        ]
        latest = record_revisions[-1] if record_revisions else None
        latest_id = str((latest or {}).get("id") or "")
        if requested_base != latest_id:
            raise RevisionConflictError("报告已被其他操作更新，请刷新后重新修改")

        previous_document = normalize_report_document(
            latest.get("document") if latest else model_document
        )
        changed_fields = changed_report_fields(previous_document, revised_document)
        changed_from_model = changed_report_fields(model_document, revised_document)
        if action is None:  # 兼容旧版只传文档和说明的客户端。
            if not changed_fields and not review_note:
                raise ValueError("报告内容没有变化，请填写复核说明或修改报告")
            action = "confirm" if not changed_fields else "correct"
        if action == "confirm" and changed_fields:
            raise ValueError("确认当前报告不能修改正文或结论")
        if action == "correct" and not changed_fields:
            raise ValueError("未修改报告，请选择确认当前报告")
        if action == "restore" and (changed_from_model or not changed_fields):
            raise ValueError("恢复操作必须还原模型原始报告")
        if action == "correct" and not changed_from_model:
            action = "restore"
        if not review_note:
            review_note = "已恢复模型原始报告。" if action == "restore" else default_review_note(
                previous_document, revised_document, changed_fields, first=latest is None,
            )

        created_at = _now()
        revision = {
            "id": uuid.uuid4().hex[:12],
            "recordId": record_id,
            "version": len(record_revisions) + 1,
            "baseRevisionId": latest_id,
            "createdAt": created_at.isoformat(),
            "createdText": created_at.strftime("%Y-%m-%d %H:%M:%S"),
            "editor": _editor_payload(editor),
            "action": action,
            "changedFields": changed_fields,
            "changedFromModel": changed_from_model,
            "reviewNote": review_note,
            "document": revised_document,
            "beforeHash": report_document_hash(previous_document),
            "afterHash": report_document_hash(revised_document),
        }
        INSPECTION_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        with REPORT_REVISION_FILE.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(revision, ensure_ascii=False) + "\n")
    return revision


def _write_revisions(revisions: list[dict[str, Any]]) -> None:
    INSPECTION_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    temp_file = REPORT_REVISION_FILE.with_suffix(".tmp")
    with temp_file.open("w", encoding="utf-8") as handle:
        for revision in revisions:
            handle.write(json.dumps(revision, ensure_ascii=False) + "\n")
    temp_file.replace(REPORT_REVISION_FILE)


def delete_report_revisions_for_record(record_id: str) -> None:
    with _REVISION_LOCK:
        revisions = _read_all_unlocked()
        kept = [
            revision
            for revision in revisions
            if revision.get("recordId") != record_id
        ]
        if len(kept) != len(revisions):
            _write_revisions(kept)


def clear_report_revisions() -> int:
    with _REVISION_LOCK:
        count = len(_read_all_unlocked())
        if REPORT_REVISION_FILE.exists():
            REPORT_REVISION_FILE.unlink()
    return count
