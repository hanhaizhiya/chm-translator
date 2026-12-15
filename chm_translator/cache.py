"""翻译缓存（SQLite）：重复运行、重复页面几乎零开销。"""

from __future__ import annotations

import hashlib
import sqlite3


def make_key(engine_id, target_lang, glossary_hash, text):
    """构造缓存键：sha256(engine_id \\x1f target_lang \\x1f glossary_hash \\x1f text)。

    键的设计要点：
    - engine_id（含模型名）：同一个短语在不同模型下译文不同，必须区分；
    - target_lang：目标是简体中文 vs 英文，译文完全不同；
    - glossary_hash：术语表一改，旧译文按约定“术语优先”会失效，所以改术语表
      后整份缓存自动作废（glossary.py 的 hash() 提供该盐）；
    - 用 \\x1f（单元分隔符）拼接而不是直接串联，避免内容与字段边界混淆。
    """
    h = hashlib.sha256()
    for part in (engine_id, target_lang, glossary_hash, text):
        h.update(part.encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


class TranslationCache:
    """SQLite 翻译缓存表 kv(k, v)。

    WAL（Write-Ahead Logging）模式允许读操作与写操作并发：流水线里
    主线程每批完成即 commit，而渲染阶段可能同时查询，互不阻塞。
    """

    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        # WAL：读写不互斥，适合“多线程写 + 穿插查询”场景；也是 durable 的
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        self.conn.commit()

    def get(self, key):
        """查缓存；未命中返回 None（命中但值为空串同样算未命中）。"""
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key, value):
        """写入译文；INSERT OR REPLACE 保证幂等，重复写入不报错。"""
        self.conn.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, value))

    def commit(self):
        """显式提交：每个批次结束后调用，让缓存尽快落盘（进程崩了也不丢）。"""
        self.conn.commit()

    def close(self):
        """关闭前强制提交一次；出错也吞掉，流水线收尾不应因缓存失败报错。"""
        try:
            self.conn.commit()
            self.conn.close()
        except Exception:
            pass
