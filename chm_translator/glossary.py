"""术语表：每行“原文 分隔符 译文”，分隔符支持 Tab、=>、|、逗号，支持 # 注释。"""

from __future__ import annotations

import hashlib


def load_glossary(path):
    """读取术语表文件，返回 dict[原文] = 译文。

    文件格式：每行一条“原文 分隔符 译文”。分隔符按优先级尝试
    Tab、=>、|、逗号（逗号最弱，手误率高，放在最后兜底）；
    以 # 开头的行注释，空行忽略；带 BOM 的 UTF-8 文件兼容处理。
    """
    table = {}
    if not path:
        return table
    # utf-8-sig：吃掉 Windows 记事本保存的 BOM，否则首条术语会被污染
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            pair = None
            for sep in ("\t", "=>", "|", ","):
                if sep in line:
                    left, right = line.split(sep, 1)
                    pair = (left.strip(), right.strip())
                    break
            if not pair:
                continue
            src, dst = pair
            if src and dst:
                table[src] = dst
    return table


class Glossary:
    """术语表运行时容器：提供三级使用路径。

    1. fast_lookup：整段与标准术语完全一致时直接替换，完全不经过模型；
    2. prompt_block：把术语注入系统提示词，让模型翻译时优先采用；
    3. hash：术语表内容指纹，作为缓存键盐，术语一变旧缓存自动失效。
    """

    def __init__(self, table, prompt_limit=80):
        self.table = dict(table or {})
        self.prompt_limit = prompt_limit
        # 归一化键：整段与术语完全一致时直接替换，不再走模型
        self._exact = {}
        for key, value in self.table.items():
            norm = _norm_key(key)
            if norm:
                self._exact[norm] = value

    def fast_lookup(self, text):
        """整段精确命中术语表（忽略大小写与空白）时返回固定译文，否则 None。"""
        return self._exact.get(_norm_key(text))

    def prompt_block(self):
        """生成注入系统提示词的术语块（截断到 prompt_limit 条防撑爆上下文）。"""
        if not self.table:
            return "（无）"
        items = [f"{k} => {v}" for k, v in list(self.table.items())[: self.prompt_limit]]
        extra = ""
        remain = len(self.table) - self.prompt_limit
        if remain > 0:
            # 提示词里没放全，但声明“其余同样优先”，避免截断后模型误以为只认这几条
            extra = f"\n……其余 {remain} 条同样优先采用。"
        return "\n".join(items) + extra

    def hash(self):
        """缓存键盐：术语表变化后旧缓存自动失效。

        键 = sha256 对全部 (原文, 译文) 条目排序后逐条哈希，取前 16 位十六进制。
        排序保证同一份表无论插入顺序如何，hash 都一致；
        用 \\x00/\\x01 作条目与字段分隔，避免相邻条目内容粘连。
        """
        if not self.table:
            return "none"
        h = hashlib.sha256()
        for key in sorted(self.table, key=str.lower):
            h.update(key.encode("utf-8"))
            h.update(b"\x00")
            h.update(self.table[key].encode("utf-8"))
            h.update(b"\x01")
        return h.hexdigest()[:16]


def _norm_key(text):
    """术语/文本归一化：压空白 + 转小写，用于整段精确匹配。"""
    return " ".join(text.split()).strip().lower()
