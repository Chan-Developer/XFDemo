"""普通与流式接口必须同时阻止故障任务写入检测历史。"""
import json
from dataclasses import replace
from unittest.mock import Mock

import pytest
from flask import Flask

from backend.api.routes import inspection
from backend.common.types import ModelResult
from backend.config.settings import get_settings
from backend.infrastructure.ai.qwen_client import QwenClient
from backend.infrastructure.vision import yolo_detector
from backend.modules.inspection import availability, pipeline, router


IMAGE = {"image": "data:image/jpeg;base64,dGVzdA=="}


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("YOLO_MODE", "unified")
    monkeypatch.setattr(availability, "_recent_errors", {})
    settings = replace(get_settings(), local_review=False, api_key="test", judge_api_key="test",
                       base_url="http://localhost:9300/v1", judge_base_url="https://cloud.invalid/v1")
    agent = object.__new__(pipeline.InspectionAgent)
    agent.settings = settings
    agent.model = Mock()
    agent.evidence_model = Mock()
    agent.model.is_ready.return_value = agent.evidence_model.is_ready.return_value = True
    monkeypatch.setattr(pipeline, "get_settings", lambda: settings)
    monkeypatch.setattr(pipeline, "_agent_cache", (settings, agent))
    monkeypatch.setattr(availability, "detector_ready", lambda: True)
    detector = Mock(return_value={"enabled": True, "detections": []})
    monkeypatch.setattr(router, "run_yolo_detection", detector)
    history = Mock(return_value={"id": "saved"})
    monkeypatch.setattr(inspection, "append_history", history)
    app = Flask(__name__)
    app.register_blueprint(inspection.inspection_bp)
    return app.test_client(), agent, detector, history


@pytest.mark.parametrize("url", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("down", [("模型 1",), ("模型 2",), ("模型 3",),
                                  ("模型 1", "模型 2", "模型 3")])
def test_preflight_does_not_start_inference(api, monkeypatch, url, down):
    client, agent, detector, history = api
    monkeypatch.setattr(availability, "detector_ready", lambda: "模型 1" not in down)
    agent.model.is_ready.return_value = "模型 2" not in down
    if "模型 3" in down:
        agent.evidence_model.is_ready.side_effect = TimeoutError("private upstream")
    response = client.post(url, json=IMAGE)
    assert response.status_code == 503
    assert response.get_json() == {"error": f"后台组件「{'、'.join(down)}」未启动"}
    detector.assert_not_called()
    agent.model.invoke.assert_not_called()
    agent.evidence_model.invoke.assert_not_called()
    history.assert_not_called()


def identity(branch):
    return ModelResult(content=json.dumps({
        "inspection_type": branch, "confidence": 0.98, "identity_status": "confirmed",
        "evidence": "可见设备", "evidence_bbox": [0.1, 0.1, 0.9, 0.9],
        "distinguishing_evidence": "设备形态明确",
    }), usage={})


@pytest.mark.parametrize("url", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("stage,name", [
    ("detector", "模型 1"), ("route", "模型 3"), ("local", "模型 2"),
    ("review", "模型 3"), ("extended", "模型 3"),
])
def test_failure_during_inference_is_terminal(api, url, stage, name):
    client, agent, detector, history = api
    failure = ConnectionError("sensitive upstream URL")
    agent.model.invoke.return_value = ModelResult(content="临时初检内容", usage={})
    if stage == "detector":
        detector.return_value = {"enabled": True, "reason": "failed", "detections": []}
    elif stage == "route":
        agent.evidence_model.invoke.side_effect = failure
    else:
        branch = "fire_door" if stage == "extended" else "fire_extinguisher"
        agent.evidence_model.invoke.side_effect = [identity(branch), failure]
        if stage == "local":
            agent.model.invoke.side_effect = failure

    response = client.post(url, json=IMAGE)
    expected = f"后台组件「{name}」未启动"
    if url == "/chat/stream":
        events = [json.loads(line) for line in response.data.splitlines()]
        assert events[-1] == {"type": "error", "error": expected}
        assert all(e["type"] in {"state", "progress"} for e in events[:-1])
    else:
        assert response.status_code == 503
        assert response.get_json() == {"error": expected}
    history.assert_not_called()


def test_empty_detections_are_not_a_service_failure(api):
    client, agent, _, history = api
    agent.evidence_model.invoke.return_value = identity("unknown")
    agent.model.is_ready.side_effect = [False, True]
    assert client.post("/chat", json=IMAGE).status_code == 503
    result = client.post("/chat", json=IMAGE)
    assert result.status_code == 200
    assert "无法判断" in result.get_json()["response"]
    history.assert_called_once()


def test_oversized_input_is_not_an_outage(api):
    client, agent, _, history = api
    exc = RuntimeError("input exceeds context length, private details")
    exc.status_code = 400
    agent.evidence_model.invoke.return_value = identity("indoor_hydrant")
    agent.model.invoke.side_effect = exc
    response = client.post("/chat", json=IMAGE)
    assert response.status_code == 502
    assert response.get_json() == {"error": "图片超出后台组件「模型 2」的输入上限，请缩小图片后重试"}
    history.assert_not_called()


def test_missing_configuration_does_not_reuse_the_other_model(api, monkeypatch):
    client, agent, detector, history = api
    monkeypatch.setattr(pipeline, "get_settings", lambda: replace(
        agent.settings, base_url=agent.settings.judge_base_url, judge_api_key=None))
    result = client.post("/chat/stream", json=IMAGE)
    assert result.status_code == 503
    assert result.get_json() == {"error": "后台组件「模型 2、模型 3」未启动"}
    detector.assert_not_called()
    history.assert_not_called()


def test_empty_model_response_is_not_an_inspection_result(api):
    client, agent, _, history = api
    agent.evidence_model.invoke.return_value = ModelResult(content="", usage={})
    response = client.post("/chat", json=IMAGE)
    assert response.status_code == 502
    assert response.get_json() == {"error": "后台组件「模型 3」未返回有效内容，请重试"}
    history.assert_not_called()


def test_model_must_actually_be_served():
    model = object.__new__(QwenClient)
    model.model = "expected"
    model.client = Mock()
    models = model.client.with_options.return_value.models.list.return_value
    models.data = [Mock(id="other")]
    assert not model.is_ready()
    models.data = [Mock(id="expected")]
    assert model.is_ready()


def test_missing_weights_are_not_ready(monkeypatch):
    monkeypatch.setenv("YOLO_MODE", "unified")
    monkeypatch.delenv("YOLO_UNIFIED_WEIGHTS", raising=False)
    assert not yolo_detector.detector_ready()


def test_shared_heartbeat_does_not_run_inference(api, monkeypatch):
    client, agent, detector, history = api
    settings = replace(agent.settings, local_review=True, judge_base_url=agent.settings.base_url,
                       judge_model=agent.settings.model)
    monkeypatch.setattr(pipeline, "get_settings", lambda: settings)
    monkeypatch.setattr(pipeline, "_agent_cache", (settings, agent))
    agent.model.is_ready.side_effect = [False, True]
    response = client.get("/inspection/status")
    assert response.headers["Cache-Control"] == "no-store"
    body = response.get_json()
    assert set(body) == {"models", "shared", "checkedAt"} and body["shared"]
    assert body["models"] == [{"id": 1, "state": "ready"}, {"id": 2, "state": "offline"},
                               {"id": 3, "state": "offline"}]
    assert all(m["state"] == "ready" for m in client.get("/inspection/status").get_json()["models"])
    agent.evidence_model.is_ready.assert_not_called()
    agent.model.invoke.assert_not_called()
    detector.assert_not_called()
    history.assert_not_called()


def test_invocation_error_is_visible_until_recovery(api):
    client, agent, _, history = api
    agent.evidence_model.invoke.side_effect = RuntimeError("Arrearage: private details")
    response = client.post("/chat", json=IMAGE)
    assert response.status_code == 502
    assert response.get_json() == {"error": "后台组件「模型 3」服务暂不可用，请联系管理员"}
    assert client.get("/inspection/status").get_json()["models"][2]["state"] == "degraded"
    history.assert_not_called()
    agent.evidence_model.invoke.side_effect = None
    agent.evidence_model.invoke.return_value = identity("unknown")
    assert client.post("/chat", json=IMAGE).status_code == 200
    assert client.get("/inspection/status").get_json()["models"][2]["state"] == "ready"


def test_local_review_never_falls_back_to_cloud(monkeypatch):
    monkeypatch.setenv("XF_LOCAL_REVIEW", "1")
    monkeypatch.setenv("FIRST_VL_API_BASE", "https://cloud.invalid:443/v1")
    assert availability.missing_configuration(get_settings()) == ["模型 2", "模型 3"]
    monkeypatch.setenv("FIRST_VL_API_BASE", "http://127.0.0.1:9300/v1")
    monkeypatch.setenv("FIRST_VL_API_KEY", "local-test")
    monkeypatch.setenv("FIRST_VL_MODEL", "local-test")
    cfg = get_settings()
    assert not availability.missing_configuration(cfg)
    assert cfg.base_url == cfg.judge_base_url == cfg.direction_review_base_url
    assert cfg.model == cfg.judge_model == cfg.direction_review_model == "local-test"
