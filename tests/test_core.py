"""核心逻辑自检：python tests\\test_core.py

覆盖：分词往返、段落占位符、属性翻译、pre 保护、hhc 目录、编码回退、
提示词解析、术语表、缓存、hhp 生成。
"""

import os
import re
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chm_translator import textproc
from chm_translator.cache import TranslationCache, make_key
from chm_translator.config import Settings
from chm_translator.pipeline import Pipeline
from chm_translator import pipeline as pipeline_mod
from chm_translator.engines.base import (
    BaseEngine,
    parse_numbered,
    placeholder_ok,
    swap_placeholders,
    unswap_placeholders,
)
from chm_translator.glossary import Glossary, load_glossary
from chm_translator import chm_ops
from chm_translator.langs import code_from_label, combo_labels, hhp_language

try:  # 界面模块依赖 tkinter；缺该组件的环境跳过对应的纯函数测试
    import tkinter  # noqa: F401
except ImportError:  # pragma: no cover - 仅在无 tkinter 的环境触发
    app_mod = None
else:
    # 先确认 tkinter 可用再导入 app：app 自身的导入错误不应被当成“无 tkinter”静默跳过
    from chm_translator import app as app_mod


class TokenizeTests(unittest.TestCase):
    def test_roundtrip(self):
        html = '<html><head><title>T</title></head><body><p class="a">Hello</p><!-- c --></body></html>'
        tokens = textproc.tokenize(html)
        self.assertEqual("".join(t.raw for t in tokens), html)

    def test_attr_with_gt_inside(self):
        html = '<img alt="a > b" src="x.png">'
        tokens = textproc.tokenize(html)
        self.assertEqual("".join(t.raw for t in tokens), html)
        self.assertEqual(tokens[0].name, "img")

    def test_raw_text_lt_does_not_swallow_close(self):
        # script/pre 内的无空格 <（如 i<n、a<b）不能把闭合标签吞掉，
        # 否则该页后面的正文会整体漏翻
        for html in (
            "<script>for(var i=0;i<n;i++){}</script><p>Hello world</p>",
            "<pre>if (a<b) {}</pre><p>Hello world</p>",
        ):
            tokens = textproc.tokenize(html)
            self.assertEqual("".join(t.raw for t in tokens), html)
            units = textproc.build_units(tokens)
            self.assertEqual([u.source for u in units], ["Hello world"])


class UnitTests(unittest.TestCase):
    def test_paragraph_placeholders(self):
        html = "<p>Hello <b>world</b>!</p>"
        tokens = textproc.tokenize(html)
        units = textproc.build_units(tokens)
        paras = [u for u in units if u.kind == "para"]
        self.assertEqual(len(paras), 1)
        self.assertEqual(paras[0].source, "Hello {{1}}world{{2}}!")

        translated = "您好 {{1}}世界{{2}}！"
        out, failed = textproc.render(tokens, units, [translated])
        self.assertEqual(out, "<p>您好 <b>世界</b>！</p>")
        self.assertEqual(failed, 0)

    def test_placeholder_mismatch_falls_back(self):
        html = "<p>Hello <b>world</b>!</p>"
        tokens = textproc.tokenize(html)
        units = textproc.build_units(tokens)
        out, failed = textproc.render(tokens, units, ["您好世界！"])
        self.assertEqual(out, html)
        self.assertEqual(failed, 1)

    def test_pre_protected(self):
        html = "<pre>keep <b>this</b></pre><p>translate me</p>"
        tokens = textproc.tokenize(html)
        units = textproc.build_units(tokens)
        sources = [u.source for u in units]
        self.assertFalse(any("keep" in s for s in sources))
        self.assertIn("translate me", sources)

    def test_attribute_translation(self):
        html = '<img alt="Logo here" src="logo.png">'
        tokens = textproc.tokenize(html)
        units = textproc.build_units(tokens)
        attrs = [u for u in units if u.kind == "attr"]
        self.assertEqual(len(attrs), 1)
        self.assertEqual(attrs[0].source, "Logo here")
        out, failed = textproc.render(tokens, units, ["站点徽标"])
        self.assertEqual(out, '<img alt="站点徽标" src="logo.png">')
        self.assertEqual(failed, 0)

    def test_entities_decoded(self):
        html = "<p>Tom &amp; Jerry &lt;3</p>"
        tokens = textproc.tokenize(html)
        units = textproc.build_units(tokens)
        self.assertEqual(units[0].source, "Tom & Jerry <3")
        out, _ = textproc.render(tokens, units, ["汤姆 & 杰瑞 <3"])
        self.assertIn("汤姆 &amp; 杰瑞 &lt;3", out)

    def test_skip_already_target(self):
        self.assertTrue(textproc.looks_already_target("这是一个中文段落", "zh-CN"))
        self.assertFalse(textproc.looks_already_target("This is English", "zh-CN"))

    def test_skip_already_target_script_variant(self):
        # 简体/繁体互转时不能把对方字形当成“已是目标语言”整篇跳过
        self.assertFalse(textproc.looks_already_target("这是一个中文段落", "zh-TW"))
        self.assertFalse(textproc.looks_already_target("這是一個中文段落", "zh-CN"))
        self.assertTrue(textproc.looks_already_target("這是一個中文段落", "zh-TW"))
        self.assertTrue(textproc.looks_already_target("这是一个中文段落", "zh-CN"))


class TocTests(unittest.TestCase):
    def test_param_units(self):
        hhc = (
            '<LI><OBJECT type="text/sitemap">\n'
            '<param name="Name" value="Getting started">\n'
            '<param name="Local" value="start.html">\n'
            "</OBJECT>"
        )
        units = textproc.extract_param_units(hhc)
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0].source, "Getting started")
        new, failed = textproc.render_params(hhc, units, ["快速开始"])
        self.assertIn('value="快速开始"', new)
        self.assertIn('value="start.html"', new)
        self.assertEqual(failed, 0)


class ParseTests(unittest.TestCase):
    def test_numbered(self):
        raw = "【1】你好\n【2】世界"
        self.assertEqual(parse_numbered(raw, 2), ["你好", "世界"])
    def test_numbered_with_code_fence(self):
        raw = "```\n【1】你好\n【2】世界\n```"
        self.assertEqual(parse_numbered(raw, 2), ["你好", "世界"])

    def test_json_fallback(self):
        raw = '["你好", "世界"]'
        self.assertEqual(parse_numbered(raw, 2), ["你好", "世界"])

    def test_json_dict_fallback(self):
        raw = '{"1": "你好", "2": "世界"}'
        self.assertEqual(parse_numbered(raw, 2), ["你好", "世界"])

    def test_line_number_fallback(self):
        raw = "1. 你好\n2. 世界"
        self.assertEqual(parse_numbered(raw, 2), ["你好", "世界"])


class PlaceholderRetryTests(unittest.TestCase):
    """纯 MT 模型丢 {{n}} 时，自动用 [n]/圈码重试并还原。"""

    class DropCurlyEngine(BaseEngine):
        """模拟 translategemma：丢弃 {{n}}，但保留 [n] 与 ①②。"""

        label = "fake"

        def __init__(self):
            super().__init__({})
            self.calls = 0

        def _chat(self, system, user):
            self.calls += 1
            out = []
            for line in user.splitlines():
                m = re.match(r"^【(\d+)】(.*)$", line)
                if m:
                    text = re.sub(r"\{\{\d+\}\}", "", m.group(2))
                    out.append(f"【{m.group(1)}】译：{text}")
            return "\n".join(out)

    class LoseAllEngine(BaseEngine):
        label = "fake2"

        def __init__(self):
            super().__init__({})
            self.calls = 0

        def _chat(self, system, user):
            self.calls += 1
            return "【1】完全丢掉标记的译文"

    def test_swap_helpers(self):
        swapped, style = swap_placeholders("Click {{1}}OK{{2}}.")
        self.assertEqual(style, "square")
        self.assertEqual(swapped, "Click [1]OK[2].")
        self.assertEqual(unswap_placeholders(swapped, style), "Click {{1}}OK{{2}}.")
        swapped, style = swap_placeholders("See [1] for {{1}}x{{2}}.")
        self.assertEqual(style, "circled")
        self.assertEqual(unswap_placeholders(swapped, style), "See [1] for {{1}}x{{2}}.")

    def test_placeholder_ok(self):
        self.assertTrue(placeholder_ok("Click {{1}}OK{{2}}.", "点击 {{2}}确定{{1}}。"))
        self.assertFalse(placeholder_ok("Click {{1}}OK{{2}}.", "点击确定。"))
        self.assertFalse(placeholder_ok("Click {{1}}OK{{2}}.", "点击 {{1}}确定。"))
        self.assertTrue(placeholder_ok("Plain text.", "纯文本。"))

    def test_retry_recovers_square(self):
        eng = self.DropCurlyEngine()
        values = eng.translate_batch(["Click {{1}}OK{{2}} to apply."], "简体中文")
        self.assertIn("{{1}}", values[0])
        self.assertIn("{{2}}", values[0])
        self.assertEqual(eng.calls, 2)

    def test_preswap_learned_after_systemic_drop(self):
        # 首批发现系统性丢 {{n}}：重试一次并记住；下一批直接预交换，只发一次请求
        eng = self.DropCurlyEngine()
        first = eng.translate_batch(["Click {{1}}OK{{2}} to apply."], "简体中文")
        self.assertTrue(eng._ph_preswap)
        self.assertIn("{{1}}", first[0])
        self.assertEqual(eng.calls, 2)
        second = eng.translate_batch(["Press {{1}}Enter{{2}} to confirm."], "简体中文")
        self.assertEqual(eng.calls, 3)
        self.assertIn("{{1}}", second[0])
        self.assertIn("{{2}}", second[0])

    def test_preswap_not_triggered_on_partial_drop(self):
        # 偶发丢少数占位符的通用模型不切换风格，只重试丢失段
        class PartialDropEngine(BaseEngine):
            label = "partial"

            def __init__(self):
                super().__init__({})
                self.calls = 0

            def _chat(self, system, user):
                self.calls += 1
                out = []
                for line in user.splitlines():
                    m = re.match(r"^【(\d+)】(.*)$", line)
                    if m:
                        text = m.group(2)
                        if m.group(1) == "1":
                            text = re.sub(r"\{\{\d+\}\}", "", text)
                        out.append(f"【{m.group(1)}】译：{text}")
                return "\n".join(out)

        eng = PartialDropEngine()
        values = eng.translate_batch(
            ["Click {{1}}OK{{2}}.", "Press {{1}}Enter{{2}}.", "See {{1}}more{{2}}."],
            "简体中文",
        )
        self.assertFalse(eng._ph_preswap)
        self.assertEqual(eng.calls, 2)
        for v in values:
            self.assertIn("{{1}}", v)
            self.assertIn("{{2}}", v)

    def test_preswap_keeps_plain_segments_untouched(self):
        # 无占位符段落不参与 [n]→{{n}} 还原，避免把译文里自然的 [1] 改成 {{1}}
        eng = self.DropCurlyEngine()
        eng._ph_preswap = True
        values = eng.translate_batch(
            ["Click {{1}}OK{{2}}.", "See [1] for details."], "简体中文"
        )
        self.assertIn("{{1}}", values[0])
        self.assertEqual(values[1], "译：See [1] for details.")

    def test_no_retry_when_ok(self):
        class GoodEngine(BaseEngine):
            label = "good"

            def __init__(self):
                super().__init__({})
                self.calls = 0

            def _chat(self, system, user):
                self.calls += 1
                return "【1】点击 {{1}}确定{{2}}。"

        eng = GoodEngine()
        values = eng.translate_batch(["Click {{1}}OK{{2}}."], "简体中文")
        self.assertEqual(values[0], "点击 {{1}}确定{{2}}。")
        self.assertEqual(eng.calls, 1)

    def test_retry_gives_up_keeps_first(self):
        eng = self.LoseAllEngine()
        values = eng.translate_batch(["Click {{1}}OK{{2}}."], "简体中文")
        self.assertFalse(placeholder_ok("Click {{1}}OK{{2}}.", values[0]))
        self.assertGreaterEqual(eng.calls, 2)

    def test_single_fallback_strips_number_prefix(self):
        # 逐段兜底请求仍按【1】编号协议发送，避免模型输出的【1】残留在译文里
        class NumberedEngine(BaseEngine):
            label = "numbered"

            def __init__(self):
                super().__init__({})
                self.calls = 0

            def _chat(self, system, user):
                self.calls += 1
                if self.calls == 1:
                    return "【1】点击 [1]确定"  # 丢了 {{1}}
                if self.calls == 2:
                    return "【1】点击确定"  # 重试仍丢标记
                return "【1】点击 [1]确定"

        eng = NumberedEngine()
        values = eng.translate_batch(["Click {{1}}OK."], "简体中文")
        self.assertEqual(values[0], "点击 {{1}}确定")
        self.assertNotIn("【1】", values[0])


class BatchRecoveryTests(unittest.TestCase):
    """批量协议漏段补救：先拆半/小批重试，请求数远少于逐段。"""

    class LongBatchDropEngine(BaseEngine):
        """模拟长批次丢编号的模型：超过 limit 段就完全不按编号输出。"""

        label = "longdrop"

        def __init__(self, limit=8):
            super().__init__({})
            self.limit = limit
            self.sizes = []

        def _chat(self, system, user):
            lines = [ln for ln in user.splitlines() if ln.strip()]
            self.sizes.append(len(lines))
            if len(lines) > self.limit:
                return "完全不符合编号协议的输出"
            out = []
            for i, ln in enumerate(lines):
                text = re.sub(r"^【\d+】", "", ln)
                out.append(f"【{i + 1}】译：{text}")
            return "\n".join(out)

    class PartialDropEngine(BaseEngine):
        """首次漏掉指定下标段落的编号，之后正常输出。"""

        label = "partialnum"

        def __init__(self):
            super().__init__({})
            self.calls = 0

        def _chat(self, system, user):
            self.calls += 1
            lines = [ln for ln in user.splitlines() if ln.strip()]
            out = []
            for i, ln in enumerate(lines):
                if self.calls == 1 and i in (2, 6, 8):
                    continue
                text = re.sub(r"^【\d+】", "", ln)
                out.append(f"【{i + 1}】译：{text}")
            return "\n".join(out)

    def test_long_batch_splits_instead_of_per_segment(self):
        eng = self.LongBatchDropEngine(limit=8)
        texts = [f"segment {i}" for i in range(14)]
        values = eng.translate_batch(texts, "简体中文")
        # 1 次整批 + 2 次半批，而不是 1 次整批 + 14 次逐段
        self.assertEqual(eng.sizes, [14, 7, 7])
        self.assertEqual(len(values), 14)
        self.assertTrue(all(v is not None for v in values))

    def test_partial_drop_retries_missing_as_one_batch(self):
        eng = self.PartialDropEngine()
        texts = [f"segment {i}" for i in range(10)]
        values = eng.translate_batch(texts, "简体中文")
        self.assertEqual(eng.calls, 2)
        self.assertEqual(len(values), 10)
        self.assertTrue(all(v is not None for v in values))


class GlossaryTests(unittest.TestCase):
    def test_load_and_exact(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "g.csv")
            with open(path, "w", encoding="utf-8") as f:
                f.write("# 注释\ntag\t标签\nchannel => 通道\n")
            table = load_glossary(path)
            self.assertEqual(table["tag"], "标签")
            self.assertEqual(table["channel"], "通道")
            g = Glossary(table)
            self.assertEqual(g.fast_lookup("  TAG "), "标签")
            self.assertTrue(g.hash())

    def test_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = TranslationCache(os.path.join(tmp, "c.db"))
            key = make_key("ollama:m", "zh-CN", "none", "hello")
            self.assertIsNone(cache.get(key))
            cache.put(key, "你好")
            cache.commit()
            self.assertEqual(cache.get(key), "你好")
            cache.close()


class HhpTests(unittest.TestCase):
    @staticmethod
    def _decode(data):
        for enc in ("mbcs", "utf-8"):
            try:
                return data.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return data.decode("utf-8", "replace")

    @staticmethod
    def _read(path):
        with open(path, "rb") as f:
            return f.read()

    def _make_project(self, tmp):
        with open(os.path.join(tmp, "index.html"), "w", encoding="utf-8") as f:
            f.write("<html><title>t</title></html>")
        hhc = os.path.join(tmp, "toc.hhc")
        with open(hhc, "w", encoding="utf-8") as f:
            f.write(
                '<OBJECT type="text/sitemap"><param name="Name" value="Home">'
                '<param name="Local" value="index.html"></OBJECT>'
            )

    def test_generate(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_project(tmp)
            hhp = chm_ops.generate_hhp(tmp, "测试帮助", "zh-CN")
            data = self._read(hhp)
            self.assertTrue(data)
            decoded = self._decode(data)
            self.assertIn("Default topic=index.html", decoded)
            self.assertIn("[FILES]", decoded)
            self.assertIn("Language=0x804", decoded)

    def test_generate_default_embedded(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_project(tmp)
            # 默认嵌入模式：即使传入 merge_files 也不应输出原生合并段
            hhp = chm_ops.generate_hhp(
                tmp, "测试帮助", "zh-CN", merge_files=["child1.chm"]
            )
            decoded = self._decode(self._read(hhp))
            self.assertIn("Full-text search=No", decoded)
            self.assertNotIn("[MERGE FILES]", decoded)
            self.assertNotIn("child1.chm", decoded)

    def test_search_entry_keeps_original_default_topic(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "index.html"), "w", encoding="utf-8") as f:
                f.write("<html><title>t</title></html>")
            with open(os.path.join(tmp, "search.html"), "w", encoding="utf-8") as f:
                f.write("<html></html>")
            hhc = os.path.join(tmp, "toc.hhc")
            toc = (
                "<html><body><UL>"
                '<LI><OBJECT type="text/sitemap">'
                '<param name="Name" value="Home">'
                '<param name="Local" value="index.html"></OBJECT>'
                "</UL></body></html>"
            )
            with open(hhc, "w", encoding="utf-8") as f:
                f.write(toc)
            self.assertTrue(chm_ops.add_search_to_toc(tmp))
            hhp = chm_ops.generate_hhp(tmp, "测试帮助", "zh-CN")
            decoded = self._decode(self._read(hhp))
            self.assertIn("Default topic=index.html", decoded)
            self.assertNotIn("Default topic=search.html", decoded)

    def test_generate_native_fulltext_and_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_project(tmp)
            hhp = chm_ops.generate_hhp(
                tmp,
                "测试帮助",
                "zh-CN",
                fulltext=True,
                merge_files=[
                    "child1.chm",
                    "child2.chm",
                    "out.chm",
                    "bad.txt",
                    "../evil.chm",
                    "CHILD1.chm",
                ],
            )
            decoded = self._decode(self._read(hhp))
            self.assertIn("Full-text search=Yes", decoded)
            self.assertIn("[MERGE FILES]", decoded)
            before, after = decoded.split("[MERGE FILES]", 1)
            files_part = before.split("[FILES]", 1)[1]
            self.assertNotIn(".chm", files_part)  # 关联 CHM 不进 [FILES]
            names = [ln.strip() for ln in after.splitlines() if ln.strip()]
            self.assertEqual(names, ["child1.chm", "child2.chm"])

    def test_lang_helpers(self):
        self.assertEqual(hhp_language("zh-CN")[0], "0x804")
        label = combo_labels()[0]
        self.assertEqual(code_from_label(label), "zh-CN")


class NativeSearchTests(unittest.TestCase):
    def test_status_shape(self):
        ok, detail = chm_ops.native_search_status()
        self.assertIsInstance(ok, bool)
        self.assertTrue(detail)

    @staticmethod
    def _mini_chm(index_len):
        import struct

        def encint(v):
            # CHM 目录条目整数：base-128 大端变长编码
            parts = [v & 0x7F]
            v >>= 7
            while v:
                parts.append((v & 0x7F) | 0x80)
                v >>= 7
            return bytes(reversed(parts))

        block_len = 0x1000
        itp_off = 0x60
        itp_hdr_len = 0x54
        itp = b"ITSP" + struct.pack("<IIII", 1, itp_hdr_len, 0, block_len)
        itp = itp.ljust(itp_hdr_len, b"\x00")
        entries = (
            encint(11) + b"/$FIftiMain" + encint(1) + encint(0) + encint(index_len)
        )
        pmgl = bytearray(block_len)
        pmgl[:4] = b"PMGL"
        used = 20 + len(entries)
        struct.pack_into("<I", pmgl, 4, block_len - used)
        pmgl[8:20] = b"\x00" * 4 + b"\xff" * 8
        pmgl[20:used] = entries
        content_off = itp_off + itp_hdr_len + block_len
        header = bytearray(0x60)
        header[:4] = b"ITSF"
        struct.pack_into("<Q", header, 0x48, itp_off)  # ITSP 目录偏移
        struct.pack_into("<Q", header, 0x50, itp_hdr_len + block_len)
        struct.pack_into("<Q", header, 0x58, content_off)
        return bytes(header) + itp + bytes(pmgl)

    def test_fulltext_index_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            full = os.path.join(tmp, "full.chm")
            with open(full, "wb") as f:
                f.write(self._mini_chm(5128))
            self.assertTrue(chm_ops.chm_has_fulltext_index(full))

            # Full-text search=No 时 /$FIftiMain 条目长度为 0，必须判为无索引
            empty = os.path.join(tmp, "empty.chm")
            with open(empty, "wb") as f:
                f.write(self._mini_chm(0))
            self.assertFalse(chm_ops.chm_has_fulltext_index(empty))

            bad = os.path.join(tmp, "bad.chm")
            with open(bad, "wb") as f:
                f.write(b"not a chm")
            self.assertFalse(chm_ops.chm_has_fulltext_index(bad))


class SearchModeTests(unittest.TestCase):
    def setUp(self):
        self._orig_win = chm_ops.IS_WIN
        self._orig_status = chm_ops.native_search_status

    def tearDown(self):
        chm_ops.IS_WIN = self._orig_win
        chm_ops.native_search_status = self._orig_status

    def test_embedded_by_default(self):
        self.assertEqual(Settings({})["search_mode"], "embedded")
        self.assertEqual(
            pipeline_mod.resolve_search_mode(Settings({}), "hhc"), ("embedded", "")
        )

    def test_native_available(self):
        chm_ops.IS_WIN = True
        chm_ops.native_search_status = lambda: (True, "ok")
        self.assertEqual(
            pipeline_mod.resolve_search_mode(
                Settings({"search_mode": "native"}), "hhc"
            ),
            ("native", ""),
        )

    def test_fallback_non_windows(self):
        chm_ops.IS_WIN = False
        mode, note = pipeline_mod.resolve_search_mode(
            Settings({"search_mode": "native"}), "hhc"
        )
        self.assertEqual(mode, "embedded")
        self.assertIn("Windows", note)

    def test_fallback_non_hhc(self):
        chm_ops.IS_WIN = True
        chm_ops.native_search_status = lambda: (True, "ok")
        for kind in ("chmcmd", None):
            mode, note = pipeline_mod.resolve_search_mode(
                Settings({"search_mode": "native"}), kind
            )
            self.assertEqual(mode, "embedded")
            self.assertIn("hhc", note)

    def test_fallback_missing_itir(self):
        chm_ops.IS_WIN = True
        chm_ops.native_search_status = lambda: (False, "未注册 32 位 ITIR 组件")
        mode, note = pipeline_mod.resolve_search_mode(
            Settings({"search_mode": "native"}), "hhc"
        )
        self.assertEqual(mode, "embedded")
        self.assertIn("未注册 32 位 ITIR 组件", note)

    def test_group_search_merges(self):
        with tempfile.TemporaryDirectory() as tmp:
            d1 = os.path.join(tmp, "a")
            d2 = os.path.join(tmp, "b")
            x = os.path.join(d1, "x_zh-CN.chm")
            y = os.path.join(d1, "y_zh-CN.chm")
            z = os.path.join(d2, "z_zh-CN.chm")
            groups = pipeline_mod.group_search_merges([x, y, z])
            self.assertEqual(groups[x], ["y_zh-CN.chm"])
            self.assertEqual(groups[y], ["x_zh-CN.chm"])
            self.assertEqual(groups[z], [])


class CharsetTests(unittest.TestCase):
    def test_gbk(self):
        raw = '<html><head><meta http-equiv="Content-Type" content="text/html; charset=gb2312"></head><body>中文</body></html>'
        data = raw.encode("gbk")
        text, codec = textproc.decode_html(data)
        self.assertIn("中文", text)
        self.assertEqual(codec, "gb18030")

    def test_encode_fallback_utf8(self):
        text = '<html><head><meta charset="iso-8859-1"></head><body>中文</body></html>'
        out, codec = textproc.encode_html(text, "iso-8859-1")
        self.assertEqual(codec, "utf-8")
        self.assertIn('charset="utf-8"', out.decode("utf-8"))

    def test_encode_html_ansi_for_native_search(self):
        # 原生全文搜索要求页面按系统 ANSI 写回，否则 hhc 的索引按 ANSI
        # 解释 UTF-8 字节，中文标题/正文会变成乱码。
        if sys.platform != "win32":
            self.skipTest("原生全文搜索仅 Windows")
        name, _candidates = textproc.ansi_encoding()
        if name != "gbk":
            self.skipTest("当前系统 ANSI 不是中文代码页")
        text = (
            '<html><head><meta http-equiv="Content-Type" '
            'content="text/html; charset=utf-8"><title>确认规则</title>'
            "</head><body>告警条件</body></html>"
        )
        out, codec, ok = textproc.encode_html_ansi(text, "utf-8")
        self.assertTrue(ok)
        self.assertIn(codec, ("mbcs", "gb18030"))
        decoded = out.decode("gb18030")
        self.assertIn("确认规则", decoded)
        self.assertIn("告警条件", decoded)
        self.assertIn("charset=gbk", decoded)
        self.assertNotIn("charset=utf-8", decoded)

    def test_encode_html_ansi_xml_decl_synced(self):
        text = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html><head><meta charset="utf-8"></head>'
            '<body>确认</body></html>'
        )
        synced = textproc._set_charset(text, "gbk")
        self.assertIn('encoding="gbk"', synced)
        self.assertIn('charset="gbk"', synced)

    def test_encode_html_ansi_fallback_utf8(self):
        # 没有任何可用 ANSI 编码时退回 UTF-8，并告知调用方 ansi_ok=False
        orig = textproc.ansi_encoding
        textproc.ansi_encoding = lambda: ("gbk", ("no-such-codec",))
        try:
            text = (
                '<html><head><meta charset="utf-8"></head>'
                "<body>确认</body></html>"
            )
            out, codec, ok = textproc.encode_html_ansi(text, "utf-8")
        finally:
            textproc.ansi_encoding = orig
        self.assertFalse(ok)
        self.assertEqual(codec, "utf-8")
        self.assertIn('charset="utf-8"', out.decode("utf-8"))

    def test_utf16_bom_decode(self):
        raw = '<html><body>目录</body></html>'
        data = raw.encode("utf-16")
        text, codec = textproc.decode_html(data)
        self.assertIn("目录", text)
        self.assertEqual(codec, "utf-16")

    def test_toc_encode_prefers_gbk(self):
        # 英文 CHM 的 hhc 是纯 ASCII；翻译成中文后必须写成 GBK，
        # 否则 hhc.exe 按 ANSI 解析会得到乱码目录
        toc = '<param name="Name" value="快速开始">'
        out, codec = textproc.encode_toc(toc, "utf-8")
        self.assertIn(codec, ("mbcs", "gb18030"))
        self.assertIn("快速开始", out.decode("gb18030"))
        self.assertNotEqual(out, toc.encode("utf-8"))

    def test_toc_keeps_original_gbk(self):
        toc = '<param name="Name" value="快速开始">'
        out, codec = textproc.encode_toc(toc, "gb18030")
        self.assertEqual(codec, "gb18030")
        self.assertIn("快速开始", out.decode("gb18030"))

    def test_toc_ascii_unchanged(self):
        toc = '<param name="Name" value="Home">'
        out, _ = textproc.encode_toc(toc, "utf-8")
        self.assertEqual(out, toc.encode("ascii"))

    def test_decode_toc_gbk_despite_latin1_meta(self):
        # 目录文件常残留 charset=iso-8859-1 声明，但实际已按 GBK 回写；
        # 二次读取必须识别真实字节，不能盲信 meta 造成双编码乱码。
        toc = (
            '<html><head><meta http-equiv="Content-Type" '
            'content="text/html; charset=iso-8859-1"></head>'
            '<body><param name="Name" value="介绍"></body></html>'
        )
        text, _codec = textproc.decode_toc(toc.encode("gb18030"))
        self.assertIn("介绍", text)
        self.assertNotIn("½éÉÜ", text)


class TocInjectTests(unittest.TestCase):
    def test_add_search_preserves_gbk_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "search.html"), "w", encoding="utf-8") as f:
                f.write("<html></html>")
            hhc = os.path.join(tmp, "toc.hhc")
            toc = (
                '<html><head><meta http-equiv="Content-Type" '
                'content="text/html; charset=iso-8859-1"></head><body><UL>'
                '<LI><OBJECT type="text/sitemap">'
                '<param name="Name" value="介绍">'
                '<param name="Local" value="a.html"></OBJECT></LI>'
                "</UL></body></html>"
            )
            with open(hhc, "wb") as f:
                f.write(toc.encode("gb18030"))
            self.assertTrue(chm_ops.add_search_to_toc(tmp))
            with open(hhc, "rb") as f:
                decoded = f.read().decode("gb18030")
            self.assertIn("介绍", decoded)
            self.assertNotIn("½éÉÜ", decoded)
            self.assertIn("全文搜索", decoded)
            self.assertIn("search.html", decoded)


class SettingsTests(unittest.TestCase):
    def test_load_non_dict_json_falls_back(self):
        from chm_translator import config as config_mod

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            orig = config_mod.config_path
            config_mod.config_path = lambda: path
            try:
                for content in ("[1]", '"text"', "{bad json", "null"):
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(content)
                    s = Settings.load()
                    self.assertEqual(s["engine"], "ollama")
                    self.assertEqual(s["target_lang"], "zh-CN")
            finally:
                config_mod.config_path = orig


@unittest.skipIf(app_mod is None, "环境缺少 tkinter，跳过界面纯函数测试")
class UiHelperTests(unittest.TestCase):
    """界面纯函数：窗口夹取与日志跟随判断（只导入模块，不创建 Tk 窗口）。"""

    def test_clamp_window_small_screen(self):
        # 1366x768 笔记本：高度按屏幕可用区（768-100=668）夹取
        self.assertEqual(app_mod._clamp_window_size(1366, 768, 640, 18), (676, 668, 668))

    def test_clamp_window_large_screen(self):
        # 1920x1080：宽度贴合内容，高度取默认 920，最小高度保持经验值 850
        self.assertEqual(app_mod._clamp_window_size(1920, 1080, 640, 18), (676, 920, 850))

    def test_clamp_window_medium_screen(self):
        # 1920x950：可用高 850 落在 850~920 之间，初始高度与最小高度同时收到 850
        win_w, win_h, min_h = app_mod._clamp_window_size(1920, 950, 640, 18)
        self.assertEqual((win_w, win_h, min_h), (676, 850, 850))
        self.assertEqual(win_h, min_h)

    def test_clamp_window_tiny_screen(self):
        # 极小屏：不低于硬下限（宽 560 / 高 480），且全部为正
        win_w, win_h, min_h = app_mod._clamp_window_size(500, 400, 640, 18)
        self.assertEqual((win_w, win_h, min_h), (560, 480, 480))
        for value in (win_w, win_h, min_h):
            self.assertGreater(value, 0)

    def test_follow_log(self):
        # 未映射（折叠/最小化）视为跟随
        self.assertTrue(app_mod._should_follow_log(False, 0.2))
        # 映射时只在真正触底才跟随
        self.assertTrue(app_mod._should_follow_log(True, 1.0))
        self.assertFalse(app_mod._should_follow_log(True, 0.999))
        self.assertFalse(app_mod._should_follow_log(True, 0.5))


class PipelineRunTests(unittest.TestCase):
    def test_cache_closed_when_engine_init_fails(self):
        from unittest import mock

        from chm_translator.engines.base import TranslationError

        with tempfile.TemporaryDirectory() as tmp:
            chm = os.path.join(tmp, "demo.chm")
            with open(chm, "wb") as f:
                f.write(b"x")
            out = os.path.join(tmp, "out", "demo_zh-CN.chm")
            pipe = Pipeline(Settings({"use_cache": True}), None, None, threading.Event())
            with mock.patch.object(
                chm_ops, "detect_extractor", return_value=("7z", "7z")
            ), mock.patch.object(
                chm_ops, "extract_chm", return_value=None
            ), mock.patch.object(
                pipeline_mod,
                "cache_path",
                return_value=os.path.join(tmp, "c.sqlite3"),
            ), mock.patch.object(
                pipeline_mod,
                "create_engine",
                side_effect=TranslationError("no key"),
            ):
                with self.assertRaises(TranslationError):
                    pipe.run(chm, out)
            self.assertIsNone(pipe.cache)


class PipelineTranslateTests(unittest.TestCase):
    """全局去重批量翻译：装批、并行、缓存/术语直取与失败归类。"""

    class FakeEngine:
        # 线程安全的假引擎：记录每次收到的批，按“译:”前缀返回译文
        label = "fake"

        def __init__(self):
            self.calls = []
            self.lock = threading.Lock()

        def engine_id(self):
            return "fake:test"

        def translate_batch(self, texts, target_name, glossary_block=""):
            with self.lock:
                self.calls.append(list(texts))
            return ["译 " + t for t in texts]

    def _make_pipe(self, **overrides):
        data = {
            "target_lang": "zh-CN",
            "batch_chars": 2000,
            "use_cache": False,
            "translate_attrs": True,
            "glossary_path": "",
            "parallel_workers": 3,
            "engine": "fake",
        }
        data.update(overrides)
        pipe = Pipeline(
            Settings(data), None, None, threading.Event()
        )
        pipe.engine = self.FakeEngine()
        return pipe

    def test_plan_batches_respects_budget_and_order(self):
        from chm_translator.pipeline import Pipeline as P

        sources = ["a" * 60, "b" * 60, "c" * 60, "d" * 60]
        batches = P._plan_batches(sources, 100)
        self.assertEqual([len(b) for b in batches], [1, 1, 1, 1])
        flat = [s for b in batches for s in b]
        self.assertEqual(flat, sources)  # 顺序不变
        batches2 = P._plan_batches(["x" * 30, "y" * 30, "z" * 30], 100)
        self.assertEqual(len(batches2), 1)  # 能装下就不拆批

    def test_parallel_unique_translation(self):
        # 每条 >400 字符（管线批预算下限）→ 每条独立成批、多线程执行
        pipe = self._make_pipe(batch_chars=800)
        sources = ["Item number %d " % i + "x" * 460 for i in range(6)]
        resolved, failed, hits, batches = pipe._translate_unique(sources)
        self.assertEqual(len(batches), 6)
        self.assertFalse(failed)
        self.assertFalse(hits)
        for src in sources:
            self.assertEqual(resolved[src], "译 " + src)
        # 每条原文恰好提交一次（批内的单段补译不应触发）
        sent = [t for call in pipe.engine.calls for t in call]
        self.assertEqual(sorted(sent), sorted(sources))

    def test_cache_glossary_skip_paths(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        tmp.close()
        cache = TranslationCache(tmp.name)
        try:
            key = make_key("fake:test", "zh-CN", "none", "Cached English text")
            cache.put(key, "缓存译文")
            cache.commit()

            pipe = self._make_pipe()
            pipe.cache = cache
            resolved, failed, hits, batches = pipe._translate_unique(
                [
                    "12345",                # 无字母：不送翻译
                    "已经是中文了",          # 已是目标语言：不送翻译
                    "Cached English text",  # 缓存命中
                    "Fresh English text",   # 需新译
                ]
            )
            self.assertEqual(resolved["Cached English text"], "缓存译文")
            self.assertIn("Cached English text", hits)
            self.assertEqual(resolved["Fresh English text"], "译 Fresh English text")
            self.assertNotIn("12345", resolved)
            self.assertNotIn("已经是中文了", resolved)
            self.assertEqual(len(batches), 1)
            sent = [t for call in pipe.engine.calls for t in call]
            self.assertEqual(sent, ["Fresh English text"])
        finally:
            cache.close()
            os.unlink(tmp.name)

    def test_all_cached_means_no_batches(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        tmp.close()
        cache = TranslationCache(tmp.name)
        try:
            src = "Everything cached already"
            cache.put(make_key("fake:test", "zh-CN", "none", src), "全缓存")
            cache.commit()
            pipe = self._make_pipe()
            pipe.cache = cache
            resolved, _failed, hits, batches = pipe._translate_unique([src])
            self.assertEqual(batches, [])  # 无待译批次
            self.assertEqual(resolved[src], "全缓存")
            self.assertEqual(hits, {src})
            self.assertEqual(pipe.engine.calls, [])
        finally:
            cache.close()
            os.unlink(tmp.name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
