"""在线 OpenAI 兼容 API 引擎（OpenAI、DeepSeek、硅基流动、Moonshot 等均可）。"""

from __future__ import annotations

from .base import BaseEngine, TranslationError, http_json


class OpenAICompatEngine(BaseEngine):
    """任何 OpenAI 兼容网关通用：/chat/completions + Bearer Key。

    由于统一走标准 chat completions 协议，本引擎可透明适配
    OpenAI、DeepSeek、硅基流动、Moonshot 等各家服务。
    """

    label = "openai"

    def __init__(self, conf, cancel_event=None):
        super().__init__(conf, cancel_event)
        self.base = (self.conf.get("base_url") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = (self.conf.get("api_key") or "").strip()
        self.model = self.conf.get("model") or "gpt-4o-mini"
        if not self.api_key:
            # 缺少 Key 会在所有服务端返回 401，这里提前拦住给出本地提示
            raise TranslationError("在线引擎需要 API Key，请在设置中填写。")

    def _headers(self):
        """标准 Bearer 认证头，所有 OpenAI 兼容服务通用。"""
        return {"Authorization": f"Bearer {self.api_key}"}

    def _chat(self, system, user):
        """调用 /chat/completions，取 choices[0].message.content 作为译文。"""
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
        }
        # 在线 API 网络波动多于本地服务：超时 180s，且由 http_json 统一重试
        data = http_json(
            self.base + "/chat/completions",
            payload,
            headers=self._headers(),
            timeout=180,
            cancel=self.cancel,
        )
        choices = data.get("choices") or [{}]
        # 容错：服务端若返回空 choices，不抛 KeyError，按空译文处理
        return ((choices[0].get("message") or {}).get("content") or "").strip()

    def test_connection(self):
        """GET /models 列出网关模型列表，用于连通性自检。"""
        data = http_json(
            self.base + "/models",
            headers=self._headers(),
            timeout=15,
            retries=1,
            cancel=self.cancel,
        )
        names = [m.get("id", "") for m in (data.get("data") or [])]
        if self.model in names:
            return f"API 连接成功，模型 {self.model} 可用（接口共 {len(names)} 个模型）。"
        preview = "、".join(names[:8]) if names else "（未返回列表）"
        return f"API 已连接，但列表中没有“{self.model}”。接口返回：{preview}"
