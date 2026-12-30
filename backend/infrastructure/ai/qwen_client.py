import base64
import io
from typing import Any
from urllib.parse import urljoin
from urllib.request import ProxyHandler, build_opener

from PIL import Image, ImageOps

from openai import OpenAI

from backend.common.types import ModelDelta, ModelResult, Settings


def _fit_image(part: dict, max_pixels: int) -> dict:
    # 只缩放发往本机推理服务的副本；保留定位原图、裁剪坐标和历史记录。
    if part.get("type") != "image_url":
        return part
    spec = part["image_url"]
    url = spec["url"]
    if not url.startswith("data:image/") or ";base64," not in url:
        return part
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as source:
        scale = min(4096 / max(source.size), (max_pixels / (source.width * source.height)) ** 0.5)
        if scale >= 1:
            return part
        source.thumbnail(tuple(max(1, int(n * scale)) for n in source.size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        ImageOps.exif_transpose(source).convert("RGB").save(buf, "JPEG", quality=95)
    scaled = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    return {**part, "image_url": {**spec, "url": scaled}}


class QwenClient:
    def __init__(self, settings: Settings, *, api_key: str | None = None, base_url: str | None = None, model: str | None = None) -> None:
        self.settings = settings
        self.api_key = api_key or settings.api_key
        self.base_url = base_url or settings.base_url
        self.model = model or settings.model
        if not self.api_key:
            raise RuntimeError("缺少 API Key，请在 .env 中配置模型 API Key")
        self.client = OpenAI(api_key=self.api_key, base_url=self.base_url)

    def is_ready(self) -> bool:
        client = self.client.with_options(timeout=2.5, max_retries=0)
        if getattr(getattr(self, "settings", None), "local_review", False):
            # 模型清单可能仍有缓存，同时检查 SGLang 引擎健康，不发生成请求。
            with build_opener(ProxyHandler({})).open(urljoin(self.base_url, "/health"), timeout=2) as r:
                if r.status != 200:
                    return False
        return any(item.id == self.model for item in client.models.list().data)

    def _params(self, messages: list[dict[str, Any]], stream: bool) -> dict[str, Any]:
        qwen4 = self.settings.local_review and self.model in ("Qwen4-35B-A3B", "Qwen/Qwen4-35B-A3B")
        if self.settings.local_review:
            # Qwen4 的隔离试验先用 16K 上下文。只调整推理副本，不动原图与测量坐标。
            count = sum(p.get("type") == "image_url" for m in messages
                        if isinstance(m.get("content"), list) for p in m["content"])
            budget = 8_000_000 if qwen4 else 20_000_000
            pixels = min(4096 * 3072, budget // max(1, count))
            messages = [
                {**m, "content": [_fit_image(p, pixels) for p in m["content"]]}
                if isinstance(m.get("content"), list) else m for m in messages
            ]
        params: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "temperature": self.settings.temperature,
            "top_p": self.settings.top_p,
            "max_tokens": self.settings.max_tokens,
        }
        if qwen4:
            params["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        elif any(key in self.base_url for key in ("dashscope", "aliyun", "maas.aliyuncs")):
            params["extra_body"] = {
                "enable_thinking": self.settings.enable_thinking,
                "thinking_budget": self.settings.thinking_budget,
            }
        return params

    def invoke(self, messages: list[dict[str, Any]], *, response_format=None) -> ModelResult:
        params = self._params(messages, stream=False)
        if response_format is not None:
            params["response_format"] = response_format
        completion = self.client.chat.completions.create(**params)
        message = completion.choices[0].message if completion.choices else None
        return ModelResult(
            content=(getattr(message, "content", "") if message else "") or "",
            usage=extract_usage(getattr(completion, "usage", None)),
        )

    def stream(self, messages: list[dict[str, Any]]):
        for chunk in self.client.chat.completions.create(**self._params(messages, stream=True)):
            usage = extract_usage(getattr(chunk, "usage", None))
            if not getattr(chunk, "choices", None):
                if usage:
                    yield ModelDelta(usage=usage)
                continue
            delta = chunk.choices[0].delta
            yield ModelDelta(
                content=getattr(delta, "content", None) or "",
                reasoning_content=getattr(delta, "reasoning_content", None) or "",
                usage=usage,
            )


def extract_usage(usage: Any) -> dict[str, int]:
    if not usage:
        return {}
    fields = ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens")
    if isinstance(usage, dict):
        return {key: usage[key] for key in fields if isinstance(usage.get(key), int)}
    return {key: value for key in fields if isinstance(value := getattr(usage, key, None), int)}
