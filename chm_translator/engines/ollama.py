"""本地 Ollama 引擎。"""

from __future__ import annotations

from .base import BaseEngine, TranslationError, http_json


class OllamaEngine(BaseEngine):
    """本地 Ollama 引擎：调用 /api/chat，自动回退 /api/generate。"""

    label = "ollama"

    def __init__(self, conf, cancel_event=None):
        super().__init__(conf, cancel_event)
        self.base = (self.conf.get("base_url") or "http://localhost:11434").rstrip("/")
        self.model = self.conf.get("model") or "qwen3.5:9b"

    def _chat(self, system, user):
        """走 Ollama 的聊天接口；遇到兼容性问题自动降级。

        主路径 /api/chat；失败时按错误特征处理：
        - 400 且信息提到 think：老版本 Ollama 不认识 think 字段，去掉后重试；
        - 400 / template / does not support：模型没有 chat 模板，退回 /api/generate
          （这是 translategemma 等纯 MT 模型常见的坑，prompt 直接拼接即可）。
        """
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {"temperature": 0.2},
        }
        # 模型常驻显存，避免批次间/短时间内再次运行时重新加载模型
        # （旧版 Ollama 会忽略未知字段，无兼容风险）
        keep_alive = self.conf.get("keep_alive") or "2h"
        if keep_alive:
            payload["keep_alive"] = keep_alive
        # 翻译任务不需要“思考过程”，默认关闭以免巨型延迟；
        # 老版本 Ollama 或非思考模型可能拒绝该字段，出错时自动去掉重试
        think = self.conf.get("think")
        if think is not None:
            payload["think"] = bool(think)
        try:
            try:
                data = http_json(
                    self.base + "/api/chat", payload, timeout=600, cancel=self.cancel
                )
            except TranslationError as e:
                msg = str(e).lower()
                if "http 400" in msg and "think" in msg and "think" in payload:
                    # 老版本不认识 think 字段：剔除后重发一次
                    payload.pop("think", None)
                    data = http_json(
                        self.base + "/api/chat", payload, timeout=600, cancel=self.cancel
                    )
                else:
                    raise
            return ((data.get("message") or {}).get("content") or "").strip()
        except TranslationError as e:
            msg = str(e).lower()
            # 部分纯翻译模型没有 chat 模板，自动退回 generate 接口
            if "http 400" in msg or "template" in msg or "does not support" in msg:
                gen_payload = {
                    "model": self.model,
                    "prompt": system + "\n\n" + user,
                    "stream": False,
                    "options": {"temperature": 0.2},
                }
                # 两个兼容开关原样带到 generate 请求
                if "keep_alive" in payload:
                    gen_payload["keep_alive"] = payload["keep_alive"]
                if "think" in payload:
                    gen_payload["think"] = payload["think"]
                data = http_json(
                    self.base + "/api/generate", gen_payload, timeout=600, cancel=self.cancel
                )
                return (data.get("response") or "").strip()
            raise

    def test_connection(self):
        """GET /api/tags 列出本地模型，据此判断配置的模型是否可用。"""
        data = http_json(self.base + "/api/tags", timeout=10, retries=1, cancel=self.cancel)
        names = [m.get("name", "") for m in (data.get("models") or [])]
        if self.model in names:
            return f"Ollama 连接成功，模型 {self.model} 可用（共 {len(names)} 个模型）。"
        preview = "、".join(names[:8]) if names else "（空）"
        return (
            f"Ollama 已连接（共 {len(names)} 个模型），但未找到“{self.model}”。\n"
            f"可用模型：{preview}"
        )
