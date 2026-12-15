"""翻译引擎：本地 Ollama 与在线 OpenAI 兼容 API。"""

from .base import BaseEngine, Cancelled, TranslationError
from .ollama import OllamaEngine
from .openai_compat import OpenAICompatEngine


def create_engine(settings, cancel_event=None):
    """按配置创建引擎；可能抛出 TranslationError（如缺少 API Key）。"""
    if settings["engine"] == "openai":
        return OpenAICompatEngine(settings["openai"], cancel_event)
    return OllamaEngine(settings["ollama"], cancel_event)
