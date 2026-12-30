"""消防检测缺少任一依赖时停止任务，不能把服务故障当作图像证据不足。"""
from __future__ import annotations

import logging
import time
from threading import Lock
from typing import Any

from backend.common.types import ModelResult, Settings
from backend.infrastructure.vision.yolo_detector import detector_ready


YOLO = "模型 1"
LOCAL = "模型 2"
REVIEW = "模型 3"
logger = logging.getLogger(__name__)
_recent_errors = {}
_lock = Lock()


def record_call(role: str, ok: bool) -> None:
    """服务可连接不等于推理成功；短暂提示最近的错误，但允许立即重试。"""
    with _lock:
        if ok:
            _recent_errors.pop(role, None)
        else:
            _recent_errors[role] = time.monotonic() + 60


class ComponentError(RuntimeError):
    """只包含可公开的错误提示，不包含模型响应或请求配置。"""

    status = 502


class ComponentUnavailable(ComponentError):
    status = 503

    def __init__(self, *components: str):
        self.components = components
        super().__init__(f"后台组件「{'、'.join(components)}」未启动")


def missing_configuration(settings: Settings) -> list[str]:
    missing = []
    shared = settings.base_url.rstrip("/") == (settings.judge_base_url or "").rstrip("/")
    if not settings.api_key or not settings.model or not settings.base_url or (shared and not settings.local_review):
        missing.append(LOCAL)
    if not settings.judge_api_key or not settings.judge_base_url or not settings.judge_model:
        missing.append(REVIEW)
    if settings.local_review and (missing or not shared or settings.model != settings.judge_model
                                  or settings.api_key != settings.judge_api_key):
        return [LOCAL, REVIEW]
    return missing


def require_configuration(settings: Settings) -> None:
    missing = missing_configuration(settings)
    if missing:
        if not detector_ready():
            missing.insert(0, YOLO)
        raise ComponentUnavailable(*missing)


_last_ready = {}
_timeouts = {}


def _ready(model, name: str, *, display=False) -> bool | None:
    try:
        ok = bool(model and model.is_ready())
    except Exception as exc:
        logger.warning("%s 预检失败: %s", name, type(exc).__name__)
        # 短暂超时只影响心跳展示。真正提交前的预检不放宽。
        if display and (isinstance(getattr(exc, "reason", exc), TimeoutError) or "timeout" in type(exc).__name__.lower()):
            with _lock:
                _timeouts[name] = _timeouts.get(name, 0) + 1
                if _timeouts[name] <= 2 and time.monotonic() - _last_ready.get(name, -1000) < 60:
                    return None
        ok = False
    with _lock:
        _timeouts.pop(name, None)
        if ok:
            _last_ready[name] = time.monotonic()
        else:
            _last_ready.pop(name, None)
    return ok


def probe_roles(local, review, shared: bool) -> dict[str, bool]:
    first = _ready(local, LOCAL)
    judge = first if shared else _ready(review, REVIEW)
    return {YOLO: detector_ready(), LOCAL: first, REVIEW: judge}


def heartbeat(local, review, shared: bool) -> dict:
    first = _ready(local, LOCAL, display=True)
    ready = {YOLO: detector_ready(), LOCAL: first, REVIEW: first if shared else _ready(review, REVIEW, display=True)}
    with _lock:
        recent = {role for role, until in _recent_errors.items() if until > time.monotonic()}
    models = []
    for i, (role, available) in enumerate(ready.items(), 1):
        state = "busy" if available is None else ("ready" if available else "offline")
        if available and role in recent:
            state = "degraded"
        models.append({"id": i, "state": state})
    return {"models": models, "shared": shared, "checkedAt": int(time.time() * 1000)}


def require_ready(local: Any, review: Any, shared: bool = False) -> None:
    missing = [name for name, ok in probe_roles(local, review, shared).items() if not ok]
    if missing:
        raise ComponentUnavailable(*missing)


def invoke_required(model: Any, messages: list, name: str = REVIEW, *, response_format=None) -> ModelResult:
    # 预检通过后仍可能断线。向前端仅返回组件名，不暴露服务地址或上游响应。
    try:
        options = {} if response_format is None else {"response_format": response_format}
        result = model.invoke(messages, **options)
    except Exception as exc:
        logger.warning("%s 请求失败: %s", name, type(exc).__name__)
        if "arrearage" in str(exc).lower() or getattr(exc, "status_code", None) in (401, 403, 429):
            record_call(name, False)
            raise ComponentError(f"后台组件「{name}」服务暂不可用，请联系管理员") from exc
        if getattr(exc, "status_code", None) in (400, 413, 422):
            if "context length" in str(exc).lower() or exc.status_code == 413:
                raise ComponentError(f"图片超出后台组件「{name}」的输入上限，请缩小图片后重试") from exc
            raise ComponentError(f"后台组件「{name}」无法处理本次输入，请检查图片后重试") from exc
        record_call(name, False)
        raise ComponentUnavailable(name) from exc
    if not (getattr(result, "content", "") or "").strip():
        record_call(name, False)
        raise ComponentError(f"后台组件「{name}」未返回有效内容，请重试")
    record_call(name, True)
    return result
