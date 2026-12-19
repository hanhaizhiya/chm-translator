"""配置与数据目录。

绿色化：配置、缓存默认放在程序目录；目录不可写时回退到用户主目录。
"""

from __future__ import annotations

import copy
import json
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "engine": "ollama",  # ollama | openai
    "ollama": {
        "base_url": "http://localhost:11434",
        "model": "qwen3.5:9b",
        # 翻译无需“思考过程”：默认关闭，显著降低延迟；设为 true 可提高部分模型的质量
        "think": False,
        # 模型常驻时长（Ollama keep_alive），避免再次运行/批次间重新加载模型
        "keep_alive": "2h",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "api_key": "",
        "model": "gpt-4o-mini",
    },
    "target_lang": "zh-CN",
    "glossary_path": "",
    "batch_chars": 1800,
    "use_cache": True,
    "translate_attrs": True,
    "compiler_path": "",
    # 搜索模式：embedded=纯前端嵌入搜索页（默认，跨平台零依赖）；
    # native=Windows 原生全文搜索（需 32 位 ITIR/ITCC，同目录多 CHM 可联合搜索）
    "search_mode": "embedded",
    # 翻译并发路数：0=自动（本地 Ollama 2 路，在线 API 4 路），可设 1..16
    "parallel_workers": 0,
}


def _merge(base, override):
    """深合并配置：override 里的 dict 递归合并到 base 的对应层。

    用户配置文件只覆盖写过的键，没写的键继续沿用 DEFAULTS——
    以后新增默认项时，老配置文件无需迁移也能生效。
    override 不是 dict（比如被写成数组/字符串）时直接返回默认副本。
    """
    out = copy.deepcopy(base)
    if not isinstance(override, dict):
        return out
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _writable(directory):
    """探测目录是否可写：真的建文件写一下再删，比权限位判断可靠。"""
    try:
        os.makedirs(directory, exist_ok=True)
        probe = os.path.join(directory, ".write_test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("x")
        os.remove(probe)
        return True
    except OSError:
        return False


def data_dir():
    """可写的数据目录（绿色优先：程序目录）。

    程序目录可写时配置/缓存都放程序目录（绿色便携）；不可写
    （如装在 Program Files）才回退到用户主目录 ~/.chm_translator。
    """
    if _writable(BASE_DIR):
        return BASE_DIR
    fallback = os.path.join(os.path.expanduser("~"), ".chm_translator")
    os.makedirs(fallback, exist_ok=True)
    return fallback


def config_path():
    """用户配置文件 config.json 的路径。"""
    return os.path.join(data_dir(), "config.json")


def cache_path():
    """翻译缓存 SQLite 文件的路径。"""
    return os.path.join(data_dir(), "translation_cache.sqlite3")


class Settings:
    """dict 风格的配置容器。

    持有合并后的完整配置（DEFAULTS 的深拷贝 + 用户覆盖项）；
    写回 json 时保存完整配置，修改只作用于 data，不会污染 DEFAULTS。
    """

    def __init__(self, data=None):
        self.data = _merge(DEFAULTS, data)

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    def get(self, key, default=None):
        return self.data.get(key, default)

    def save(self):
        """把完整配置写回 config.json（ensure_ascii=False 保留中文可读）。"""
        with open(config_path(), "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    @classmethod
    def load(cls):
        """读配置；文件缺失、损坏或不是 JSON 对象时静默回退到全默认值，不让程序起不来。"""
        try:
            with open(config_path(), encoding="utf-8") as f:
                return cls(json.load(f))
        except (OSError, ValueError):
            return cls()
