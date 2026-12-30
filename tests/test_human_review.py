from concurrent.futures import ThreadPoolExecutor
import time

import pytest
from flask import Flask, g

from backend.api.routes.history import history_bp
from backend.api.routes.inspection import inspection_bp
from backend.api.routes.monitor import monitor_bp
from backend.modules.history import inspection_history as history, report_revision
from backend.modules.history.report_document import render_report_document
from backend.modules.inspection import jobs


LIST = "/api/history/inspections"
REVISIONS = LIST + "/example/revisions"
MODEL = {
    "schemaVersion": 1,
    "verdict": "suspected",
    "conclusion": "阀柄疑似处于关闭位置。\n判断依据：阀柄方向。",
    "recommendations": "核对阀位。",
    "regulations": "未引用具体条款。",
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "DB", tmp_path / "jobs.sqlite")
    for module in (history, report_revision):
        monkeypatch.setattr(module, "INSPECTION_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(history, "INSPECTION_HISTORY_FILE", tmp_path / "records.jsonl")
    monkeypatch.setattr(history, "INSPECTION_REVIEW_FILE", tmp_path / "reviews.jsonl")
    monkeypatch.setattr(report_revision, "REPORT_REVISION_FILE", tmp_path / "report_revisions.jsonl")
    history.write_history_records([
        {"id": "example", "response": render_report_document(MODEL), "labels": ["原标签"],
         "suspectedLabels": ["阀门关闭"], "modelReportDocument": MODEL},
        {"id": "other", "response": render_report_document(MODEL)},
    ])
    app = Flask(__name__)
    app.register_blueprint(history_bp, url_prefix="/api")
    app.register_blueprint(inspection_bp, url_prefix="/api")
    app.register_blueprint(monitor_bp, url_prefix="/api")

    @app.before_request
    def logged_in():
        g.current_user = {"id": "u1", "displayName": "复核员"}

    return app.test_client()


def test_human_review_lifecycle(client):
    def submit(action, doc, base="", note=""):
        payload = dict(action=action, document=doc, baseRevisionId=base,
                       reviewNote=note, editor={"name": "冒用"})
        response = client.post(REVISIONS, json=payload)
        assert response.status_code == 201, response.json
        assert response.json["revision"]["editor"] == {"id": "u1", "name": "复核员"}
        assert client.get(REVISIONS).json["effectiveReportDocument"] == doc
        return response.json

    def filtered(status, **params):
        return client.get(LIST, query_string=dict(review_status=status, page_size=1, **params)).json

    assert filtered("pending")["total"] == 2
    first = submit("confirm", MODEL)
    assert filtered("confirmed")["total"] == 1
    assert not first["reportRevisionSummary"]["hasCorrection"]
    assert first["revision"]["changedFields"] == []
    assert filtered("reviewed", verdict="疑似隐患")["records"][0]["id"] == "example"
    assert filtered("pending")["total"] == 1
    assert client.post(REVISIONS, json=dict(action="confirm", document=MODEL)).status_code == 409

    law = {**MODEL, "regulations": "补充条款。"}
    second = submit("correct", law, first["revision"]["id"])
    assert filtered("confirmed")["total"] == 0
    assert filtered("edited")["total"] == 1
    assert filtered("rejudged")["total"] == 0
    assert second["labels"] == ["原标签"]
    assert second["suspectedLabels"] == ["阀门关闭"]
    assert filtered("corrected", q="阀门关闭")["total"] == 1
    assert second["revision"]["changedFields"] == ["regulations"]

    fixed = {**law, "verdict": "screened", "conclusion": "阀位指示为开。", "recommendations": "保持巡查。"}
    third = submit("correct", fixed, second["revision"]["id"])
    assert filtered("edited")["total"] == 0
    assert filtered("rejudged")["total"] == 1
    assert "上一版结论为疑似隐患" in third["reviewNote"]
    assert third["revision"]["changedFields"] == ["verdict", "conclusion", "recommendations"]
    assert not third["labels"] and not third["suspectedLabels"]
    assert not filtered("corrected", q="阀门关闭")["total"]
    assert not filtered("corrected", verdict="疑似隐患")["total"]
    fourth = submit("confirm", fixed, third["revision"]["id"], "再次确认")
    assert filtered("rejudged", verdict="未发现明显隐患")["total"] == 1
    assert filtered("confirmed")["total"] == 0
    assert fourth["revision"]["changedFields"] == []
    assert fourth["reportRevisionSummary"]["hasCorrection"]
    row = filtered("corrected", verdict="未发现明显隐患", q="再次确认")["records"][0]
    assert row["effectiveReportDocument"] == fixed
    assert row["modelVerdict"] == "疑似隐患"
    assert "阀位指示为开" in row["responseExcerpt"]
    assert row["reportRevisionSummary"]["count"] == 4

    fifth = submit("restore", MODEL, fourth["revision"]["id"])
    assert filtered("restored")["total"] == 1
    assert filtered("rejudged")["total"] == 0
    assert filtered("confirmed")["total"] == 0
    assert fifth["revision"]["changedFromModel"] == []
    assert fifth["reportRevisionSummary"]["status"] == "reviewed"
    assert fifth["suspectedLabels"] == ["阀门关闭"]
    assert fifth["revision"]["afterHash"] == first["revision"]["beforeHash"]
    assert [item["version"] for item in fifth["reportRevisions"]] == [5, 4, 3, 2, 1]
    assert history.get_history_record("example")["modelReportDocument"] == MODEL


def test_legacy_feedback_is_not_a_revision(client):
    url = LIST + "/example/reviews"
    for invalid in [
        ["bad"], {}, {"comment": "旧意见", "useForTraining": "false"},
        {"acceptModelResult": True, "correctedVerdict": "合格"},
        {"correctedLabels": 123},
    ]:
        assert client.post(url, json=invalid).status_code == 400
    assert client.get(url).json["total"] == 0
    feedback = client.post(url, json={
        "reviewer": "冒用", "correctedVerdict": "合格", "comment": "旧意见", "useForTraining": False,
    }).json
    assert feedback["reviewer"] == "复核员"
    assert feedback["useForTraining"] is False
    row = client.get(LIST, query_string={"review_status": "pending", "q": "example"}).json["records"][0]
    assert row["reviews"][0]["comment"] == "旧意见"
    assert not row["reviewNote"]
    assert row["verdict"] == "疑似隐患"


def test_invalid_review_does_not_create_revision(client):
    modified = {**MODEL, "conclusion": "改写。"}
    for payload in [
        {"action": "unknown", "document": MODEL},
        {"action": "correct", "document": MODEL},
        {"action": "confirm", "document": modified},
        {"action": "restore", "document": modified},
        {"action": "restore", "document": MODEL},
        {"action": "correct", "document": {**MODEL, "conclusion": " "}},
        {"action": "correct", "document": {**MODEL, "recommendations": "长" * 6001}},
        {"action": "confirm", "document": MODEL, "reviewNote": "长" * 2001},
        {"action": "correct", "document": {"verdict": "qualified"}},
        ["bad"],
    ]:
        assert client.post(REVISIONS, json=payload).status_code == 400
    assert client.get(REVISIONS).json["reportRevisions"] == []
    assert client.get(LIST, query_string={"review_status": "bad"}).status_code == 400


def test_answer_sources_and_retry_across_all_views(client):
    with jobs.database() as db:
        db.execute("""INSERT INTO jobs(id,owner,token,digest,name,state,updated,record)
                      VALUES('task','u1','token','digest','photo','done',?,'example')""", (time.time(),))
    feedback = LIST + "/example/reviews"
    original = history.INSPECTION_HISTORY_FILE.read_bytes()
    fixed = {**MODEL, "verdict": "screened", "conclusion": "现场确认阀门开启。"}

    def assert_views(source, answer, count):
        state = client.get(REVISIONS).json
        for item in [
            client.get(feedback).json,
            client.get(LIST + "?q=example").json["records"][0],
            client.get("/api/inspection/tasks/current").json["task"]["history"],
            client.get("/api/inspection/tasks/task").json["task"]["history"],
            next(r for r in client.get("/api/monitor/inspection-stats").json["recent"] if r["id"] == "example"),
        ]:
            assert {key: item[key] for key in state} == state
        assert state["reportRevisionSummary"]["count"] == count
        assert state["reportRevisionSummary"]["effectiveSource"] == source
        assert state["modelReportDocument"] == MODEL
        assert state["modelResponse"] == render_report_document(MODEL)
        assert state["modelSuspectedLabels"] == ["阀门关闭"]
        assert state["reviewReportDocument"] == answer
        assert state["reviewResponse"] == (render_report_document(answer) if answer else None)
        assert state["effectiveReportDocument"] == (MODEL if source == "model" else answer)
        assert history.INSPECTION_HISTORY_FILE.read_bytes() == original
        return state

    assert_views("model", None, 0)
    request = dict(action="correct", document=fixed, requestId="attempt-1", baseRevisionId="")
    result = client.post(REVISIONS, json=request)
    assert result.status_code == 201 and not result.json["replayed"]
    first = result.json["revision"]
    assert_views("review", fixed, 1)
    for url in [REVISIONS, feedback]:
        retry = client.post(url, json=request)
        assert retry.status_code == 200 and retry.json["replayed"]
        assert retry.json["revision"] == first
    assert client.post(REVISIONS, json={**request, "reviewNote": "改用同一编号"}).status_code == 409
    assert client.post(REVISIONS, json={**request, "requestId": "another", "reviewNote": "过期"}).status_code == 409
    back = dict(action="restore", document=MODEL, requestId="attempt-2", baseRevisionId=first["id"])
    restored = client.post(feedback, json=back)
    assert restored.status_code == 201
    for payload in [back, request]:
        retry = client.post(REVISIONS, json=payload)
        assert retry.status_code == 200 and retry.json["effectiveReportDocument"] == MODEL
    state = assert_views("model", fixed, 2)
    assert state["reportRevisionSummary"]["reviewRevisionId"] == first["id"]
    assert state["suspectedLabels"] == ["阀门关闭"]
    confirm = dict(action="confirm", document=MODEL, baseRevisionId=restored.json["revision"]["id"])
    third = client.post(REVISIONS, json=confirm).json["revision"]
    assert client.post(REVISIONS, json={**confirm, "baseRevisionId": third["id"]}).status_code == 200
    state = assert_views("review", MODEL, 3)
    assert state["reportRevisions"][-1]["document"] == fixed


def test_concurrent_same_intent_and_distinct_edits(client):
    def submit(payload):
        with client.application.test_client() as tab:
            res = tab.post(REVISIONS, json=payload)
            return res.status_code, res.json.get("revision", {}).get("id")

    with ThreadPoolExecutor(max_workers=4) as pool:
        requests = [dict(action="confirm", baseRevisionId="", document=MODEL, requestId=f"tab-{i}")
                    for i in range(4)]
        results = list(pool.map(submit, requests))
        assert sorted(status for status, _ in results) == [200, 200, 200, 201]
        assert len({key for _, key in results}) == 1
        edits = [dict(action="correct", document={**MODEL, "conclusion": text},
                      baseRevisionId=results[0][1]) for text in ("第一人修改", "第二人修改")]
        assert sorted(s for s, _ in pool.map(submit, edits)) == [201, 409]
    assert len(client.get(REVISIONS).json["reportRevisions"]) == 2


def test_retries_scoped_by_user_and_record(client):
    request = dict(action="confirm", baseRevisionId="", document=MODEL, requestId="attempt")
    current = client.post(REVISIONS, json=request).json["revision"]
    other = client.post(LIST + "/other/revisions", json=request)
    assert other.status_code == 201 and other.json["revision"]["id"] != current["id"]
    with pytest.raises(report_revision.RevisionConflictError):
        report_revision.create_report_revision(history.get_history_record("example"), request, {"id": "u2"})
    for invalid in ({"requestId": " "}, {"requestId": []}, {"baseRevisionId": False}):
        assert client.post(REVISIONS, json={**request, **invalid}).status_code == 400
    url = LIST + "/example/reviews"
    feedback = {"comment": "仅留旧意见"}
    assert client.post(url, json=feedback).json == client.post(url, json=feedback).json
    assert client.get(url).json["total"] == 1
    assert client.get(REVISIONS).json["reportRevisionSummary"]["count"] == 1
