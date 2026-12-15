"""CHM 翻译助手：解包 CHM → 逐页翻译 → 重新打包 CHM。

模块结构：
- engines/     翻译引擎层（base 批量协议 / ollama / openai_compat）
- pipeline.py  两阶段翻译流水线（解析去重 → 并行翻译 → 渲染）
- cache.py     SQLite 翻译缓存；glossary.py 术语表；langs.py 语言表
- search.py    纯前端搜索页生成器；chm_ops + config 负责打包与便携配置
"""

__version__ = "1.0.0"
