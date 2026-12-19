"""HTML 文本处理核心。

翻译质量的关键设计：
1. 按“段落”翻译，而不是孤立文本节点——同一段落内的内联标签用 {{n}}
   占位符保护，模型能看到完整句子上下文。
2. <script>/<style>/<pre>/<textarea> 等内容原样保留。
3. 只替换文本与 alt/title/value 属性，文档结构（标签、样式、链接）零改动。
4. 严格校验占位符；不符合要求时整段回退原文，绝不让页面结构损坏。
"""

from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field

PROTECTED_TAGS = {"script", "style", "pre", "textarea", "xmp", "plaintext"}

# 这些标签内的文本与上下文连成一个翻译单元；其余标签视为段落边界
# INLINE_TAGS：块级标签（如 div/p/table/tr/td/li/h1）打开时结束当前段落；
# 块级标签内的文本会被拆分出来作为独立段落翻译，不整表翻译。
INLINE_TAGS = {
    "a", "abbr", "acronym", "b", "bdi", "bdo", "big", "blink", "br", "cite",
    "code", "del", "dfn", "em", "font", "i", "img", "input", "ins", "kbd",
    "label", "mark", "nobr", "q", "s", "samp", "small", "span", "strike",
    "strong", "sub", "sup", "time", "tt", "u", "var", "wbr",
}

# 只提取 alt/title/value 三个可译属性，其余属性（href/style/class 等）原样保留
ATTR_RE = re.compile(
    r"""(?is)(\b(alt|title|value)\s*=\s*)(?:"([^"]*)"|'([^']*)')"""
)
# 占位符格式：{{n}}，n 为内联标签在段落中的序号（从 1 开始）
PLACEHOLDER_RE = re.compile(r"\{\{\s*(\d+)\s*\}\}")
PARAM_TAG_RE = re.compile(r"(?is)<param\b[^>]*>")
PARAM_NAME_RE = re.compile(r"""(?is)\bname\s*=\s*(?:"([^"]*)"|'([^']*)')""")
PARAM_VALUE_RE = re.compile(r"""(?is)\bvalue\s*=\s*(?:"([^"]*)"|'([^']*)')""")

# meta charset 声明的编码名 -> 实际使用的等效编码（如 gb2312/gbk/cp936 都统一到 gb18030）
CHARSET_RE = re.compile(r"""(?is)(charset\s*=\s*["']?)([A-Za-z0-9_\-]+)""")
# XML 声明里的 encoding 也要同步，避免页面被 XML 声明按旧编码解码
XML_ENC_RE = re.compile(r"""(?is)(<\?xml[^>]*encoding\s*=\s*["'])([^"']+)(["'])""")
CODEC_FIX = {
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "x-gbk": "gb18030",
    "cp936": "gb18030",
    "utf8": "utf-8",
    "unicode": "utf-8",
}


class Token:
    """一个词元：text（文本）/ tag（标签）/ comment（注释/CDATA）/ decl（声明）。

    raw 保留原始字节内容（未做 HTML 反转义），name 为标签名（小写）。
    """

    __slots__ = ("kind", "raw", "name", "is_close", "self_close")

    def __init__(self, kind, raw, name="", is_close=False, self_close=False):
        self.kind = kind
        self.raw = raw
        self.name = name
        self.is_close = is_close
        self.self_close = self_close


@dataclass
class Unit:
    """一个翻译单元：para（段落）、attr（属性）或 param（.hhc/.hhk 的 sitemap 参数）。

    para 单元：start/end 为词元区间；source 为压平的段落文本（内联标签被
    {{n}} 占位符替换）；tags 为与占位符一一对应的内联标签原始文本。
    attr/param 单元：span 为该单元在词元 raw 中的 (起, 止) 区间，
    prefix 为属性名前缀（如 "alt="），quote 为属性引号字符。
    """

    kind: str
    start: int
    end: int
    source: str
    tags: list = field(default_factory=list)
    span: tuple = None
    quote: str = '"'
    prefix: str = ""


def has_letters(text):
    """判断文本是否含字母（用于过滤纯数字/符号的不可译内容，如代码示例）。"""
    return any(ch.isalpha() for ch in text)


def cjk_ratio(text):
    """统计字母中中文（CJK）占比，用于判断页面是否已是中文。"""
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    cjk = sum(1 for ch in letters if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff")
    return cjk / len(letters)


def looks_already_target(text, target_lang):
    """若目标语言是中文且文本已是中文占比过半，则认为无需重复翻译（防重复翻译）。"""
    if target_lang.startswith("zh"):
        return cjk_ratio(text) >= 0.5
    return False


def escape_text(text):
    """把译文文本按 HTML 转义，保证翻译结果不会注入/破坏标签结构。"""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\xa0", "&nbsp;")
    )


def escape_attr(text, quote='"'):
    """按属性引号方式转义译文（alt/title 等属性值）。"""
    out = escape_text(text)
    if quote == '"':
        out = out.replace('"', "&quot;")
    else:
        out = out.replace("'", "&#39;")
    return out


# ---------------------------------------------------------------- 分词

def tokenize(html):
    """把 HTML 切成 text/tag/comment/decl 词元，保留原始字节内容。

    切分算法（单遍扫描，状态机）：
      1. 从当前位置找下一个 '<'，之前的文本即一个 text 词元（原始内容不变）；
      2. '<' 之后分四种情况：
         a. '<!--' 注释或 '<![CDATA['：找对应的 '-->' / ']]>' 结束，切 comment 词元；
            CDATA 与注释对翻译无意义（脚本/样式内容），按 comment 处理；
         b. '<!' / '<?' 声明：找第一个 '>' 结束，切 decl 词元（如 <!DOCTYPE>、<?xml?>）；
         c. '<字母' 或 '</' 开头的标签：进入引号感知的扫描——
            引号内的 '>' 不算标签结束，避免 <a href="a>b"> 之类被截断；
            结束位置回溯整个标签原文，切 tag 词元并解析出 name/is_close/self_close；
         d. 否则视为孤立 '<'（未转义的小于号），并入文本。
    """

    tokens = []
    i, n = 0, len(html)
    while i < n:
        j = html.find("<", i)
        if j < 0:
            tokens.append(Token("text", html[i:]))
            break
        if j > i:
            tokens.append(Token("text", html[i:j]))
        rest = html[j:]
        if rest.startswith("<!--"):
            k = html.find("-->", j + 4)
            k = n if k < 0 else k + 3
            tokens.append(Token("comment", html[j:k]))
            i = k
            continue
        if rest.startswith("<![CDATA["):
            k = html.find("]]>", j + 9)
            k = n if k < 0 else k + 3
            tokens.append(Token("comment", html[j:k]))
            i = k
            continue
        if rest.startswith("<!") or rest.startswith("<?"):
            k = html.find(">", j)
            k = n if k < 0 else k + 1
            tokens.append(Token("decl", html[j:k]))
            i = k
            continue
        # 标签开始：'<字母' 或 '</'；标签体内可能含引号字符串，不能简单切到第一个 '>'
        nxt = html[j + 1 : j + 2]
        if nxt.isalpha() or nxt == "/":
            k = j + 1
            quote = None
            while k < n:
                c = html[k]
                if quote:
                    # 处于引号内：只有引号自身能退出引号状态
                    if c == quote:
                        quote = None
                elif c in "\"'":
                    quote = c
                elif c == ">":
                    break
                k += 1
            if k >= n:
                # 扫描到末尾仍未闭合：整个尾部按文本处理（畸形 HTML 兜底）
                tokens.append(Token("text", html[j:]))
                break
            raw = html[j : k + 1]
            m = re.match(r"</?\s*([A-Za-z][A-Za-z0-9:_-]*)", raw)
            name = m.group(1).lower() if m else ""
            tokens.append(
                Token(
                    "tag",
                    raw,
                    name,
                    is_close=bool(re.match(r"<\s*/", raw)),
                    self_close=raw.rstrip().endswith("/>"),
                )
            )
            i = k + 1
            continue
        # 孤立的 '<'（常见于未转义的小于号）
        tokens.append(Token("text", "<"))
        i = j + 1
    return tokens


# ---------------------------------------------------------------- 构建翻译单元

def _collect_attr_units(token_index, tokens, units):
    """从单个标签词元中收集可翻译的属性单元（alt/title/value）。

    value 属性只对 input/button 收集——input 的 value 是表单提交值，
    普通标签（如 <option value="x">）的值多为技术码，翻译会破坏功能。
    """
    t = tokens[token_index]
    for m in ATTR_RE.finditer(t.raw):
        attr = m.group(2).lower()
        if attr == "value" and t.name not in ("input", "button"):
            continue
        dq, sq = m.group(3), m.group(4)
        value = dq if dq is not None else sq
        if value is None:
            continue
        plain = _html.unescape(value)
        if len(plain) > 4000 or not has_letters(plain):
            continue
        source = " ".join(plain.split())
        if not source:
            continue
        quote = '"' if dq is not None else "'"
        units.append(
            Unit(
                kind="attr",
                start=token_index,
                end=token_index + 1,
                source=source,
                span=(m.start(0), m.end(0)),
                quote=quote,
                prefix=m.group(1),
            )
        )


def build_units(tokens, translate_attrs=True):
    """扫描词元序列，产出段落与属性翻译单元（保持文档其余部分不变）。

    段落收集机制：
      - buf 缓冲词元索引，遇到"段落边界"时调用 flush() 产出 para 单元；
      - 边界 = 块级标签（不在 INLINE_TAGS 中的标签）打开/闭合、注释/声明、
        protected 标签（script/style/pre 等整体跳过，其内部文本原样保留）；
      - 内联标签（a/span/img 等）不切段，其原文压入 buf_tags，段落文本里
        以 {{n}} 占位符引用（n 与 tags 列表下标对应，从 1 开始）；
      - 产出时把段落文本压平（HTML 实体反转义 + 折叠空白），让模型看到
        连续句子上下文；tags 列表与占位符一一对应，渲染时按序插回。

    占位符保护：内联标签原文原样进入 tags，模型只能翻译 {{n}} 之外的
    文本，无法改动标签本身；渲染端还会严格校验译文中的占位符集合，
    缺失或新增都会触发整段回退（见 _render_para）。
    """
    units = []
    buf = []
    buf_tags = []
    protected = []

    def flush(end):
        """把缓冲区内的词元折叠成一个 para 单元（内联标签以 {{n}} 占位符表示）。"""
        nonlocal buf, buf_tags
        if not buf:
            return
        parts = []
        for idx in buf:
            tok = tokens[idx]
            if tok.kind == "text":
                parts.append(_html.unescape(tok.raw))
            else:
                # 内联标签原文存入 tags 列表，段落文本中只放占位符序号
                buf_tags.append(tok.raw)
                parts.append("{{%d}}" % len(buf_tags))
        source = " ".join("".join(parts).split())
        if source and has_letters(source):
            units.append(
                Unit(
                    kind="para",
                    start=buf[0],
                    end=end,
                    source=source,
                    tags=list(buf_tags),
                )
            )
        buf = []
        buf_tags = []

    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if protected:
            # 处于 script/style 等保护区内：只等对应的闭合标签出现，不做任何翻译处理
            if tok.kind == "tag" and tok.is_close and tok.name == protected[-1]:
                protected.pop()
            i += 1
            continue
        if tok.kind == "text":
            buf.append(i)
            i += 1
            continue
        if tok.kind in ("comment", "decl"):
            # 注释/声明结束当前段落（其内部内容不参与翻译）
            flush(i)
            i += 1
            continue
        if tok.is_close:
            if tok.name in INLINE_TAGS:
                buf.append(i)
            else:
                # 块级标签闭合：结束当前段落
                flush(i)
            i += 1
            continue
        # 打开标签
        if translate_attrs and tok.name not in PROTECTED_TAGS:
            _collect_attr_units(i, tokens, units)
        if tok.name in PROTECTED_TAGS and not tok.self_close:
            # 进入 script/style/pre 等保护区：先结束当前段落，再整体跳过其内容
            flush(i)
            protected.append(tok.name)
            i += 1
            continue
        if tok.name in INLINE_TAGS:
            buf.append(i)
            i += 1
            continue
        # 块级标签：结束当前段落（标签本身不进 buf，段落由纯文本 + 内联标签组成）
        flush(i)
        i += 1
    flush(n)
    return units


# ---------------------------------------------------------------- 渲染

def _render_para(unit, translation, tok_raw):
    """把一段译文渲染回 HTML。

    输出 = 译文中的纯文本（经 escape_text 转义）+ tags[i-1]（按占位符序号插回
    原始内联标签）。安全回退：若译文中的 {{n}} 集合不等于 {1..len(tags)}
    （缺失、重复、乱序、新增），则整段丢弃译文返回原文，并返回 ok=False。
    """
    raw_original = "".join(tok_raw(j) for j in range(unit.start, unit.end))
    if translation is None:
        return raw_original, True
    found = [int(m.group(1)) for m in PLACEHOLDER_RE.finditer(translation)]
    if sorted(found) != list(range(1, len(unit.tags) + 1)):
        # 占位符缺失/重复/新增：整段回退，避免破坏页面
        return raw_original, False
    out = []
    last = 0
    for m in PLACEHOLDER_RE.finditer(translation):
        chunk = translation[last : m.start()]
        if chunk:
            out.append(escape_text(chunk))
        out.append(unit.tags[int(m.group(1)) - 1])
        last = m.end()
    tail = translation[last:]
    if tail:
        out.append(escape_text(tail))
    return "".join(out), True


def render(tokens, units, translations):
    """返回 (新 HTML, 结构校验失败的段落数)。translation 为 None 的单元保留原文。

    流程：
      1. para 单元按起始词元索引建表；attr 单元按所在标签的索引建表；
      2. tok_raw(i) 先替换该标签内所有属性译文（span 区间替换，倒序执行
         以免前面的替换移动后续 span 的位置），再返回标签原文；
      3. 主循环逐词元拼接：命中 para 单元时用 _render_para 渲染整段并跳到
         unit.end；其余词元原样（或经属性替换）输出；
      4. 段落渲染失败（翻译结构不合法）时保留原文并计数 failed，
         上层可据此提示用户哪些段落未能翻译。
    """
    para_map = {}
    attr_map = {}
    for unit, tr in zip(units, translations):
        if unit.kind == "para":
            para_map[unit.start] = (unit, tr)
        else:
            attr_map.setdefault(unit.start, []).append((unit, tr))

    def tok_raw(i):
        raw = tokens[i].raw
        replacements = attr_map.get(i)
        if not replacements:
            return raw
        for unit, tr in sorted(replacements, key=lambda x: x[0].span[0], reverse=True):
            if not tr:
                continue
            s, e = unit.span
            raw = raw[:s] + unit.prefix + unit.quote + escape_attr(tr, unit.quote) + unit.quote + raw[e:]
        return raw

    out = []
    failed = 0
    i, n = 0, len(tokens)
    while i < n:
        if i in para_map:
            unit, tr = para_map[i]
            rendered, ok = _render_para(unit, tr, tok_raw)
            if tr is not None and not ok:
                failed += 1
            out.append(rendered)
            i = unit.end
            continue
        out.append(tok_raw(i))
        i += 1
    return "".join(out), failed


# ---------------------------------------------------------------- .hhc / .hhk 目录

def extract_param_units(text):
    """提取 hhc/hhk 中 sitemap 的 Name/Keyword 显示文本。"""
    units = []
    for m in PARAM_TAG_RE.finditer(text):
        tag = m.group(0)
        nm = PARAM_NAME_RE.search(tag)
        if not nm:
            continue
        name = (nm.group(1) or nm.group(2) or "").strip().lower()
        if name not in ("name", "keyword"):
            continue
        vm = PARAM_VALUE_RE.search(tag)
        if not vm:
            continue
        value = vm.group(1) if vm.group(1) is not None else vm.group(2)
        if not value or not has_letters(value):
            continue
        quote = '"' if vm.group(1) is not None else "'"
        units.append(
            Unit(
                kind="param",
                start=m.start() + vm.start(0),
                end=m.start() + vm.end(0),
                source=" ".join(_html.unescape(value).split()),
                quote=quote,
                prefix="value=",
            )
        )
    return units


def render_params(text, units, translations):
    """把 hhc/hhk 中 Name/Keyword 参数的译文按位置插回原文（span 区间替换）。"""
    pieces = []
    last = 0
    failed = 0
    for unit, tr in zip(units, translations):
        if tr is None:
            continue
        pieces.append(text[last : unit.start])
        pieces.append(unit.prefix + unit.quote + escape_attr(tr, unit.quote) + unit.quote)
        last = unit.end
    pieces.append(text[last:])
    return "".join(pieces), failed


# ---------------------------------------------------------------- 编码

def sniff_charset(data):
    """从文件头部（前 8KB）嗅探 meta charset 声明的编码名（小写），无声明返回空串。"""
    m = re.search(rb"""charset\s*=\s*["']?([A-Za-z0-9_\-]+)""", data[:8192], re.I)
    return m.group(1).decode("ascii", "ignore").lower() if m else ""


def decode_html(data):
    """返回 (文本, 实际使用的编码)。CHM 文档常见 GBK/Big5/UTF-8 混用。"""
    # 编码探测顺序（逐级尝试，首个能无错解码的即采用）：
    #   1. UTF-16 BOM（\xff\xfe / \xfe\xff）——Windows 保存的 HTML 常带 BOM；
    #   2. 页面声明的 charset（经 CODEC_FIX 归一：gb2312/gbk/cp936 统一为 gb18030，
    #      utf8 统一为 utf-8——声明与实际字节经常不一致，归一后容错更稳）；
    #   3. utf-8-sig / utf-8（带/不带 BOM 的 UTF-8，多数现代 CHM 用此）；
    #   4. gb18030（中文 GBK 的超集，能解绝大多数 GBK 页面）；
    #   5. big5（繁体中文文档）；
    #   6. cp1252 / 最后的 latin-1 兜底（永不失败，保证总有输出）。
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    declared = sniff_charset(data)
    order = []
    if declared:
        order.append(CODEC_FIX.get(declared, declared))
    order += ["utf-8-sig", "utf-8", "gb18030", "big5", "cp1252"]
    seen = set()
    for codec in order:
        if codec in seen:
            continue
        seen.add(codec)
        try:
            return data.decode(codec), codec
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin-1"), "latin-1"


def decode_toc(data):
    """解码 .hhc/.hhk 目录文件，返回 (文本, 实际使用的编码)。

    不能像普通 HTML 那样盲信文件头的 meta charset：目录文件常残留
    charset=iso-8859-1/ascii 的旧声明，但翻译后已按 GBK/ANSI 回写。
    add_search_to_toc 等二次读取若按 iso-8859-1 解码，会把 GBK 中文
    变成「½éÉÜ」再由 encode_toc 编码回去，形成双编码乱码。因此这里
    优先用能识别中文的编码（UTF-8 → GB18030 → Big5 → 系统 ANSI），
    单字节的 iso-8859-1/cp1252 只作最后兜底。
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    declared = sniff_charset(data)
    declared = CODEC_FIX.get(declared, declared) if declared else ""
    order = []
    if declared and declared not in (
        "iso-8859-1", "latin-1", "iso8859-1", "cp1252", "ascii", "us-ascii",
    ):
        order.append(declared)
    order += ["utf-8-sig", "utf-8", "gb18030", "big5", "mbcs", "cp1252", "latin-1"]
    seen = set()
    for codec in order:
        if codec in seen:
            continue
        seen.add(codec)
        try:
            return data.decode(codec), codec
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin-1"), "latin-1"


def _set_charset(text, name):
    """把页面声明的 charset / XML encoding 改成 name；没有声明时补一个 meta。

    只改第一处 charset（正常文档只有一处 meta 声明），避免误改正文里的
    “charset=” 字样；XML 声明单独同步，防止查看器按旧编码解码。
    """
    new = CHARSET_RE.sub(lambda m: m.group(1) + name, text, count=1)
    new = XML_ENC_RE.sub(lambda m: m.group(1) + name + m.group(3), new, count=1)
    if not CHARSET_RE.search(new):
        m = re.search(r"(?is)<head\b[^>]*>", new)
        if m:
            new = new[: m.end()] + f'<meta charset="{name}">' + new[m.end():]
    return new


# 系统 ANSI 代码页 -> (HTML charset 名, 依次尝试的 Python 编码)
# 原生全文搜索（hhc.exe/itcc.dll）按系统 ANSI 代码页解释 HTML 字节建索引，
# 不识别 UTF-8 meta；中文页面若写成 UTF-8，索引里的标题/正文会变成 GBK 乱码。
_ANSI_CODECS = {
    932: ("shift_jis", ("mbcs",)),
    936: ("gbk", ("mbcs", "gb18030")),
    949: ("euc-kr", ("mbcs",)),
    950: ("big5", ("mbcs",)),
}
for _cp in range(1250, 1259):
    _ANSI_CODECS[_cp] = (f"windows-{_cp}", ("mbcs",))


def ansi_encoding():
    """返回 (charset 名, 候选编码元组)；非 Windows 或未知代码页返回 (None, ())。

    936（中文）额外允许 gb18030 兜底：它与 GBK 对常用汉字字节相同，
    能覆盖少量 GBK 无法表示的字符，避免整页退回 UTF-8 导致搜索乱码。
    """
    try:
        import ctypes

        acp = int(ctypes.windll.kernel32.GetACP())
    except Exception:
        return None, ()
    return _ANSI_CODECS.get(acp, (None, ()))


def encode_html_ansi(text, codec):
    """原生全文搜索模式专用：按系统 ANSI 写回页面并同步 charset 声明。

    返回 (bytes, 实际编码, ansi_ok)：
    - ansi_ok=True：已按系统 ANSI（或中文环境下的 gb18030）编码，原生索引可正确读取；
    - ansi_ok=False：页面含 ANSI/gb18030 都无法表示的字符，只能退回原编码逻辑
      （通常是 UTF-8）；该页的原生搜索索引可能乱码，由调用方提示用户。
    """
    name, candidates = ansi_encoding()
    for cand in candidates:
        label = name if cand == "mbcs" else cand
        # 先同步 meta 再编码，避免同一页编码两次；只有成功才采用
        candidate = _set_charset(text, label)
        try:
            data = candidate.encode(cand)
        except (UnicodeEncodeError, LookupError):
            continue
        return data, cand, True
    out, used = encode_html(text, codec)
    return out, used, False


def encode_html(text, codec):
    """尽量保持原编码；译文超出编码范围时改用 UTF-8 并同步 meta。

    优先按原编码写回（保住 GBK/Big5 等页面声明）；若新译文含原编码
    无法表示的字符（如生僻字、俄语），则改写为 UTF-8，并同步更新
    <meta charset> 声明，避免浏览器按旧编码解码导致乱码。

    原生全文搜索模式不要直接调用本函数，改用 encode_html_ansi：
    hhc.exe 的原生索引按系统 ANSI 解释字节，UTF-8 中文会索引成乱码。
    """
    try:
        return text.encode(codec), codec
    except (UnicodeEncodeError, LookupError):
        pass
    return _set_charset(text, "utf-8").encode("utf-8", "replace"), "utf-8"


def encode_toc(text, codec):
    """hhc.exe 按系统 ANSI 代码页解析 .hhc/.hhk，编码选择与普通页面不同。

    为什么用 GBK 而不是 UTF-8：
      - Windows 版 hhc.exe（以及 hh.exe 读取目录）按当前系统 ANSI 代码页
        （中文系统为 GBK/CP936）解析 .hhc/.hhk，并不识别 UTF-8 目录文件；
      - 英文 CHM 的目录文件通常是纯 ASCII，翻译成中文后若仍写 UTF-8，
        编译出的 CHM 目录会整片乱码（目录名无法与正文匹配）；
      - 因此目录文件优先编码为系统 ANSI（mbcs，中文系统即 GBK 代码页），
        mbcs 失败或不可用时回退 gb18030（GBK 超集，覆盖所有汉字），
        最后才回退 UTF-8（仅在其他方案全部失败时采用）。
    """
    if codec in ("utf-8", "utf-8-sig", "latin-1", "cp1252", "ascii"):
        for cand in ("mbcs", "gb18030", "utf-8"):
            try:
                return text.encode(cand), cand
            except (UnicodeEncodeError, LookupError):
                continue
    try:
        return text.encode(codec), codec
    except (UnicodeEncodeError, LookupError):
        pass
    for cand in ("mbcs", "gb18030", "utf-8"):
        try:
            return text.encode(cand), cand
        except (UnicodeEncodeError, LookupError):
            continue
    return text.encode("utf-8", "replace"), "utf-8"
