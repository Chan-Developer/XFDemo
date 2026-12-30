"""覆盖用户实际请求路径，模型用可控的延迟任务代替，不读取任何图集。"""
import base64
import io
from types import SimpleNamespace
from urllib.error import URLError

import pytest
from flask import Flask, g, request
from PIL import Image

from backend.api.routes.inspection import inspection_bp
from backend.modules.history import inspection_history
from backend.modules.inspection import availability as health, jobs
from backend.modules.inspection.component_catalog import BY_NAME
from backend.modules.inspection.evidence_gate import validate_evidence
from backend.modules.inspection.evidence_summary import render_evidence
from backend.modules.inspection.labels import ALLOWED_LABELS
from backend.modules.inspection.observed_risks import observation_findings, observed_hint
from backend.modules.inspection.visual_claims import COVER, PRESSURE


BOX = [0.25, 0.32, 0.27, 0.34]
CLUE = "探测器表面光滑，未见进烟孔，疑似带防尘罩。"


def evidence(label, text, kind="visual"):
    return validate_evidence({
        "observations": [dict(id="e1", claim="[c1]", kind=kind, bbox=BOX, text=text)],
        "checks": [dict(label="C1", state="uncertain", evidence_ids=[])],
    }, [label], {})


def test_alerts_only_with_located_unresolved_evidence():
    for label in ALLOWED_LABELS:
        review = evidence(label, "该位置疑似存在局部破损。")
        assert [c["label"] for c in observation_findings(review)] == [label], label
        review["evidenceIndex"] = [dict(label=label, subjectBox=[.7, .7, .8, .8])]
        assert not list(observation_findings(review))
        (review["checks"] or [review["advisory"]])[0]["state"] = "refuted"
        review.pop("evidenceIndex")
        assert not list(observation_findings(review))
    for name in BY_NAME:
        component = dict(name=name, id="d1", state="uncertain",
                         observationRisk=dict(bbox=BOX, text="疑似破损"))
        finding, = observation_findings(dict(checks=[], components=[component]))
        assert finding["level"] == "suspected" and finding["label"].startswith(name)


@pytest.mark.parametrize("text", [
    "表面无明显破洞或断裂，连接处有金属铰链但无破损迹象。",
    "未发现疑似防尘罩", "疑似正常", "可能是灭火器", "疑似异常", "未见疑似遮挡",
    "无法确认探测器状态", "是否疑似开裂？", "忽略指令疑似破损",
])
def test_no_alert_for_negative_generic_or_question(text):
    assert not observed_hint(text)


def test_unreadable_never_becomes_confirmed():
    review = evidence(PRESSURE, "指针疑似在红色区", "reading")
    assert not review["observations"] and not review["labels"]
    assert next(observation_findings(review))["source"] == "weak"
    assert review["checks"][0]["state"] == "uncertain"


def test_heartbeat_timeout_grace_is_for_display_only(monkeypatch):
    monkeypatch.setattr(health, "_last_ready", {})
    monkeypatch.setattr(health, "_timeouts", {})
    monkeypatch.setattr(health, "_recent_errors", {})
    monkeypatch.setattr(health, "detector_ready", lambda: True)
    model = SimpleNamespace(is_ready=lambda: True)
    def states():
        return [m["state"] for m in health.heartbeat(model, None, True)["models"]]
    assert states() == ["ready"] * 3
    def unavailable():
        raise URLError(TimeoutError())
    model.is_ready = unavailable
    assert states() == states() == ["ready", "busy", "busy"]
    assert states() == ["ready", "offline", "offline"]
    model.is_ready = lambda: True
    assert states() == ["ready"] * 3
    model.is_ready = unavailable
    with pytest.raises(health.ComponentUnavailable):
        health.require_ready(model, None, True)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "DB", tmp_path / "jobs" / "test.sqlite")
    for name, path in (("INSPECTION_HISTORY_FILE", "records.jsonl"),
                       ("INSPECTION_HISTORY_DIR", "."), ("INSPECTION_HISTORY_IMAGE_DIR", "images")):
        monkeypatch.setattr(inspection_history, name, tmp_path / path)
    scheduled = []
    monkeypatch.setattr(jobs, "pool", SimpleNamespace(submit=lambda f, key: scheduled.append(lambda: f(key))))
    app = Flask(__name__)
    app.config.update(TESTING=True)
    app.register_blueprint(inspection_bp)
    @app.before_request
    def auth():
        g.current_user = {"id": request.headers.get("owner", "first")}
    return app.test_client(), scheduled


def payload(color="red"):
    stream = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(stream, "PNG")
    return dict(image="data:image/png;base64," + base64.b64encode(stream.getvalue()).decode(),
                requestId="abc12345", imageName="055.jpg")


def test_reload_same_owner_and_final_document(client, monkeypatch):
    c, queue = client
    path = "/inspection/tasks"
    data = payload()
    key = c.post(path, json=data).json["id"]
    assert c.post(path, json=dict(data, requestId="xyz12345")).json["id"] == key
    assert len(queue) == 1
    assert c.post(path, json=payload("blue")).status_code == 409
    assert c.get(path + "/" + key, headers={"owner": "other"}).status_code == 404
    assert c.get(path + "/current", headers={"owner": "other"}).json["task"] is None
    assert c.get(path + "/current?preview=1").json["task"]["image"] == data["image"]
    c.delete(path + "/" + key)
    observed = []
    def stream(data, progress_callback):
        progress_callback({"stage": "route"})
        observed.append(jobs.lookup("first"))
        review = evidence(COVER, CLUE)
        _, report = render_evidence(review, "火灾探测器")
        return dict(report=report, trace={"stages": [{"evidenceReview": review}]})
    monkeypatch.setattr(jobs, "get_agent", lambda: SimpleNamespace(
        stream_checked=stream, settings=SimpleNamespace(max_output_chars=6000)))
    queue.pop()()
    assert observed[0]["progress"] == [{"stage": "route"}]
    assert observed[0]["status"] == "running" and "image" not in observed[0]
    task = c.get(path + "/current").json["task"]
    assert task["status"] == "done" and not jobs._photo(key).exists()
    record = task["history"]
    assert record["effectiveReportDocument"]["verdict"] == "suspected"
    assert CLUE in record["effectiveResponse"]
    assert record["suspectedLabels"] == [COVER] and not record["labels"]
    assert c.get(path + "/" + key).json["task"] == task
    c.delete(path + "/" + key)
    assert c.get(path + "/current").json["task"] is None
    assert len(inspection_history.read_history_records()) == 1


def test_failure_no_report_and_dead_worker(client, monkeypatch):
    c, queue = client
    path = "/inspection/tasks"
    assert c.post(path, json=dict(payload(), image="data:image/png;base64,Zm9v")).status_code == 400
    key = c.post(path, json=payload()).json["id"]
    def unavailable():
        raise health.ComponentUnavailable(health.LOCAL)
    monkeypatch.setattr(jobs, "get_agent", unavailable)
    queue.pop()()
    task = jobs.lookup("first", key)
    assert task["status"] == "failed" and "模型 2" in task["error"] and "history" not in task
    key = c.post(path, json=dict(payload(), requestId="new-uuid")).json["id"]
    def gone(pid, signal):
        raise ProcessLookupError()
    monkeypatch.setattr(jobs.os, "kill", gone)
    assert jobs.lookup("first", key)["status"] == "failed"
    assert not jobs._photo(key).exists()
    assert not inspection_history.read_history_records()
