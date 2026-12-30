"""历史缩略图、组件候选和主体确认应各自独立，不改写历史原文。"""
import io
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask
from PIL import Image
import pytest

from backend.api.routes.history import history_bp
from backend.modules.history import inspection_history as history
from backend.modules.inspection import pipeline
from backend.modules.inspection.intent import IntentResult


def conflict():
    return {"name": "image_type_review", "error": "unresolved_facility_conflict",
            "conflict": {"candidateType": "fire_detector", "initialType": "sprinkler",
                         "reviewedType": "sprinkler"}}


def test_conflict_explains_candidates_without_picking_a_winner(monkeypatch):
    raw = {"detections": [{"className": "火灾自动报警系统/点型火灾探测器", "confidence": .933}]}
    unknown = IntentResult("unknown", 0, "unknown", "", "fallback")
    monkeypatch.setattr(pipeline, "resolve_yolo_route", lambda *a, **k: (
        unknown, raw, {"unifiedResult": raw, "probes": []}))
    monkeypatch.setattr(pipeline, "resolve_intent", lambda *a, **k: (unknown, conflict()))
    agent = object.__new__(pipeline.InspectionAgent)
    agent.settings = SimpleNamespace(max_output_chars=2000)
    agent.local_review = True
    agent.evidence_model = Mock()
    result = agent.invoke({"image": "data:image/jpeg;base64,test"})
    assert result["task"] == "unknown" and result["yolo"] == raw
    assert all(s in result["report"] for s in ["无法判断", "点型火灾探测器", "洒水喷头", "斜侧面"])
    assert "模型" not in result["report"] and "YOLO" not in result["report"]
    assert "totalDurationMs" in result["trace"]["summary"]


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(history, "INSPECTION_HISTORY_IMAGE_DIR", tmp_path)
    app = Flask(__name__)
    app.register_blueprint(history_bp, url_prefix="/api")
    return app.test_client()


def test_preview_keeps_original_and_tracks_replacement_and_deletion(client, tmp_path):
    path = tmp_path / "sample.jpg"
    Image.new("RGB", (2000, 1500), "orange").save(path)
    url = "/api/history/image/sample.jpg"
    headers = {"If-None-Match": '"old"'}
    preview = client.get(url + "?preview=1")
    assert Image.open(io.BytesIO(preview.data)).size == (768, 576)
    assert "private" in preview.headers["Cache-Control"]
    assert client.get(url).data == path.read_bytes()
    headers["If-None-Match"] = preview.headers["ETag"]
    assert client.get(url + "?preview=1", headers=headers).status_code == 304
    Image.new("RGB", (300, 500), "white").save(path)
    replaced = client.get(url + "?preview=1", headers=headers)
    assert Image.open(io.BytesIO(replaced.data)).size == (300, 500)
    path.unlink()
    assert client.get(url + "?preview=1").status_code == 404
    assert client.get("/api/history/image/../outside.jpg?preview=1").status_code == 403


@pytest.mark.parametrize("query", ["", "sample"])
def test_old_history_keeps_original_and_pages_correctly(client, monkeypatch, query):
    items = [{"id": str(n), "imageName": f"sample{n}.jpg", "response": pipeline.UNKNOWN_REPORT,
              "trace": {"inspectionType": "unknown", "stages": [conflict()]}} for n in range(3)]
    monkeypatch.setattr(history, "read_history_records", lambda: items)
    monkeypatch.setattr(history, "reviews_by_record", dict)
    monkeypatch.setattr(history, "report_revisions_by_record", dict)
    page = client.get(f"/api/history/inspections?page=2&page_size=2&q={query}").json
    assert (page["total"], page["pages"]) == (3, 2)
    record, = page["records"]
    assert record["id"] == "2" and "洒水喷头" in record["identityNote"]["reason"]
    assert record["response"] == pipeline.UNKNOWN_REPORT and "identityNote" not in items[2]
    assert "preview=1" in record["previewImageUrl"] and "preview" not in record["imageUrl"]
