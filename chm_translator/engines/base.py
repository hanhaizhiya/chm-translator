"""引擎基类：批量翻译协议、编号解析、HTTP 工具。

批量协议：把每个待翻译段落以“【序号】内容”发给模型，要求逐行按同样的
编号返回译文。相比逐段请求，同批次段落能给模型更多上下文，译文更连贯。
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request


class TranslationError(RuntimeError):
    """引擎层所有可预期失败（HTTP 错误、请求重试耗尽）统一抛出此异常。

    上层据此区分“配置错误（4xx，即改即用）”与“临时故障（5xx/网络，自动重试）”。
    """


class Cancelled(RuntimeError):
    """用户主动取消任务（cancel 事件置位）时抛出，用于随时中止流水线。"""
    pass


def http_json(url, payload=None, headers=None, timeout=300, retries=3, cancel=None):
    """POST/GET JSON，带重试；4xx（除 429）视为配置错误不重试。

    - payload 非空时按 POST 发送，否则按 GET 请求；
    - 4xx（除 429）说明是请求本身错了（Key 无效、模型名写错等），重试没有意义，
      直接抛 TranslationError 让用户在界面看到明确报错；
    - 网络抖动、5xx、429（限流）才值得重试，退避步长线性增长（1.5s、3s、4.5s…）；
    - cancel 是 threading.Event，可随时检查以支持中途取消。
    """
    data = None
    if payload is not None:
        # ensure_ascii=False：中文直接以 UTF-8 发送，减小体积、保证可读
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    last_error = None
    for attempt in range(retries):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        # method 由 data 是否为空决定：有正文就 POST，否则 GET（如拉模型列表）
        req = urllib.request.Request(
            url, data=data, headers=hdrs, method="POST" if data else "GET"
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # 尽量取回响应体片段，便于在报错信息里带出模型服务给出的原因
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            if 400 <= e.code < 500 and e.code != 429:
                # 4xx = 客户端配置错误（如 API Key 无效、模型不存在），不重试
                raise TranslationError(f"HTTP {e.code}: {body}") from e
            last_error = TranslationError(f"HTTP {e.code}: {body}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            # 网络不可达、超时等临时故障：记下来，等本轮重试退避后再来
            last_error = e
        if attempt < retries - 1:
            # 线性退避：1.5s、3s、…，给抖动的服务一点恢复时间
            time.sleep(1.5 * (attempt + 1))
    raise TranslationError(f"请求失败：{last_error}")


SYSTEM_TEMPLATE = """你是资深的软件帮助文档翻译引擎，负责把每个编号段落翻译为{target}。
请严格遵守以下规则：
1. 每个输入段落以【序号】开头；输出必须为每个段落各输出一行，行首保留相同的【序号】。
2. 段落的数量、顺序必须与输入完全一致，不得合并、拆分、新增或遗漏。
3. 段落内出现的 {{1}}、{{2}} 等是内联标签占位符，必须原样保留、各出现一次，不得翻译或删除；位置需符合{target}语序。
4. URL、邮箱、文件路径、命令、代码标识符、变量名、产品名保持原样；纯数字或符号片段原样输出。
5. 译文准确、通顺，符合{target}技术文档的表达习惯；不要输出任何解释、注释、前言或 Markdown 代码块。
6. 术语表（与上下文冲突时以术语表为准）：
{glossary}"""


def build_system_prompt(target_name, glossary_block):
    """把模板里的 {target}、{glossary} 两处占位符替换为实际值。

    注意这里不能用 str.format：正文规则里本身含有 {{1}} 这类双花括号占位符，
    format 语法会把它们当成转义大括号吃掉。
    """
    return (
        SYSTEM_TEMPLATE.replace("{target}", target_name)
        .replace("{glossary}", glossary_block or "（无）")
    )


def build_user_prompt(texts):
    """把一批待译文本拼成“【序号】内容”的用户消息。

    序号从 1 开始连续编号，模型必须按同样的编号逐行返回译文，
    这是批量协议的可验证部分（见 parse_numbered）。
    """
    return "\n".join(f"【{i + 1}】{t}" for i, t in enumerate(texts))


MARK_RE = re.compile(r"【\s*(\d+)\s*】")
FENCE_START_RE = re.compile(r"^```[^\n]*\n?")
FENCE_END_RE = re.compile(r"\n?```\s*$")


def strip_fences(text):
    """去掉模型输出里包裹译文的 ``` 代码围栏。

    提示词要求“不要输出 Markdown 代码块”，但部分模型仍会习惯性加围栏，
    不清掉会把 ```html 之类带进译文、破坏 HTML 结构。
    """
    t = (text or "").strip()
    if t.startswith("```"):
        t = FENCE_START_RE.sub("", t)
        t = FENCE_END_RE.sub("", t)
    return t.strip()


PLACEHOLDER_RE = re.compile(r"\{\{\s*(\d+)\s*\}\}")
LITERAL_SQ_RE = re.compile(r"\[\s*\d+\s*\]")
CIRCLED_BASE = 0x2460  # ①=U+2460，最多支持 1..20


def placeholder_ok(source, translation):
    """译文占位符多重集必须与原文完全一致（与 textproc._render_para 同规则）。

    译文里 {{n}} 的数量、种类必须与原文一一对应，否则说明，模型
    把占位符丢了或多造了一个，此译文不能采用（渲染后位置会错位）。
    """
    expected = sorted(int(m.group(1)) for m in PLACEHOLDER_RE.finditer(source))
    if not expected:
        return True
    found = sorted(int(m.group(1)) for m in PLACEHOLDER_RE.finditer(translation or ""))
    return found == expected


def swap_placeholders(text):
    """{{n}} 换成重试标记，返回 (新文本, 风格)。

    部分纯 MT 模型会把 {{n}} 当噪声丢掉，但能保留 [n]；
    若原文本身含 [n] 字面量（如脚注引用）则改用 ①② 圈码避免混淆。

    风格分两种：
    - square：{{n}} -> [n]，适用于原文不含 [n] 字面量的常规段落；
    - circled：{{n}} -> ①②…（U+2460 起），当原文里已有 [n] 样式字面量时，
      用圈码避免与正文脚注编号混淆。
    """
    if LITERAL_SQ_RE.search(text):

        def repl(m):
            idx = int(m.group(1))
            return chr(CIRCLED_BASE + idx - 1) if 1 <= idx <= 20 else m.group(0)

        return PLACEHOLDER_RE.sub(repl, text), "circled"
    return PLACEHOLDER_RE.sub(lambda m: "[%s]" % m.group(1).strip(), text), "square"


def unswap_placeholders(text, style):
    """把重试标记还原成 {{n}}，与 textproc 协议对齐。

    还原必须按重试时的风格（square/circled）逆向：square 用括号内的数字，
    circled 按圈码顺序逐个替换（圈码只支持 1..20，超出范围的原样保留）。
    """
    if style == "square":
        return LITERAL_SQ_RE.sub(
            lambda m: "{{%s}}" % re.sub(r"\s", "", m.group(0)[1:-1]), text
        )
    out = text
    for i in range(1, 21):
        out = out.replace(chr(CIRCLED_BASE + i - 1), "{{%d}}" % i)
    return out


def parse_numbered(raw, count):
    """解析【n】编号输出；失败时尝试行编号、JSON 数组/对象回退。

    解析策略（按优先级依次尝试，任一档成功即返回；全部失败则返回含 None 的列表）：
    1.【n】标记法：全文按【n】切分，mark 的数字落在 1..count 才收；
    2. 行首编号回退：1. xxx / [1] xxx / 1: xxx —— 仅多段（count>1）时启用，
       避免单段译文正文里的“1. xxx”列表被误当编号吃掉；
    3. JSON 数组：纯字符串数组，或 {"translation"/"text"/"t":..., "index"/"i":...} 对象数组；
    4. JSON 对象：键为数字字符串、值为译文的 dict。

    返回的列表长度恒等于 count，缺失项保持 None，由上层决定降级处理。
    """
    text = strip_fences(raw)
    parts = [None] * count
    marks = list(MARK_RE.finditer(text))
    for i, m in enumerate(marks):
        idx = int(m.group(1))
        # 每段内容 = 本标记之后到下一标记之前（最后一段直到文末）
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        value = text[m.end():end].strip()
        if 1 <= idx <= count and parts[idx - 1] is None and value:
            parts[idx - 1] = value
    if any(p is not None for p in parts):
        return parts

    # 行首编号回退：1. xxx / [1] xxx / 1: xxx（仅批量时启用，避免误吃正文编号）
    if count > 1:
        line_parts = [None] * count
        line_re = re.compile(
            r"^\s*(?:【\s*(\d+)\s*】|\[\s*(\d+)\s*\]|(\d+)\s*[.、:：)）]\s*)(.+)$"
        )
        filled = 0
        ok = True
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            m = line_re.match(line)
            if not m:
                ok = False
                break
            idx = int(m.group(1) or m.group(2) or m.group(3))
            if not (1 <= idx <= count) or line_parts[idx - 1] is not None:
                ok = False
                break
            line_parts[idx - 1] = m.group(4).strip()
            filled += 1
        # 要求“每条都成功且数量恰好等于输入段数”，否则视为解析失败继续下一档
        if ok and filled == count:
            return line_parts

    try:
        obj = json.loads(text)
    except ValueError:
        obj = None
    if isinstance(obj, list):
        # 形态一：纯字符串数组 ["译1", "译2", ...]
        if len(obj) == count and all(isinstance(x, str) for x in obj):
            return [x.strip() or None for x in obj]
        # 形态二：对象数组 [ {"translation":"...", "index":1}, ... ]
        if len(obj) == count and all(isinstance(x, dict) for x in obj):
            out = [None] * count
            for i, item in enumerate(obj):
                # 宽容取值：不同模型字段名不一，translation/text/t 都试
                val = item.get("translation") or item.get("text") or item.get("t")
                key = item.get("index", item.get("i", i + 1))
                try:
                    key = int(key)
                except (TypeError, ValueError):
                    key = i + 1
                if 1 <= key <= count and isinstance(val, str) and val.strip():
                    out[key - 1] = val.strip()
            if any(v is not None for v in out):
                return out
    if isinstance(obj, dict) and len(obj) == count:
        # 形态三：{ "1": "译1", "2": "译2", ... }，键中的数字交给 idx
        out = [None] * count
        ok = True
        for key, val in obj.items():
            digits = re.sub(r"\D", "", str(key))
            if not digits:
                ok = False
                break
            ki = int(digits)
            if not (1 <= ki <= count) or not (isinstance(val, str) and val.strip()):
                ok = False
                break
            out[ki - 1] = val.strip()
        if ok:
            return out
    return parts


class BaseEngine:
    """所有翻译引擎的基类。

    子类只需实现两个方法：
    - _chat(system, user)：真正发起一次模型调用，返回原始文本；
    - test_connection()：连通性自检，返回给人看的中文说明。

    批量协议、去重重试、占位符修正等共性逻辑全部收在基类里，
    Ollama 与 OpenAI 兼容引擎因此共享同一套“鲁棒层”。
    """

    label = "base"

    def __init__(self, conf, cancel_event=None):
        self.conf = conf or {}
        self.cancel = cancel_event or threading.Event()
        self.model = self.conf.get("model", "")
        # 自适应学习：模型大面积丢弃 {{n}}（如纯 MT 模型）后置 True，
        # 后续批次直接按 [n]/圈码发送，省掉“先发 {{n}} 再整批重试”的一倍请求；
        # 能正常保留 {{n}} 的模型不切换，避免无谓改变提示词风格。
        self._ph_preswap = False

    def engine_id(self):
        """引擎唯一标识：label:model，作为缓存键的一部分。"""
        return f"{self.label}:{self.model}"

    def _check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled()

    @staticmethod
    def _postprocess(text):
        """清洗译文：压平空白（模型常额外加换行/缩进）。

        渲染层靠 token 对位替换，多余空白会让译文对不齐原文结构，
        统一折叠成单空格最稳妥。
        """
        return " ".join(str(text).split())

    def translate_batch(self, texts, target_name, glossary_block=""):
        """批量翻译入口：返回与输入等长的列表，失败项为 None。

        批量协议：把每个待翻译段落以“【序号】内容”发给模型，要求逐行按
        同样的编号返回译文。相比逐段请求，同批次段落能给模型更多上下文，
        译文更连贯。

        纯机器翻译模型（如 translategemma）常把 {{n}} 占位符当噪声丢弃，
        导致段落回退原文；这里检测到丢失后用 [n] 风格自动重试一批。
        """
        if not texts:
            return []
        if self._ph_preswap and any("{{" in t for t in texts):
            # 已知模型会丢 {{n}}：直接按 [n]/圈码发批，避免先发一次注定失败
            values = self._translate_batch_preswapped(texts, target_name, glossary_block)
        else:
            values = self._translate_batch_once(texts, target_name, glossary_block)
        return self._retry_placeholders(texts, values, target_name, glossary_block)

    def _translate_batch_preswapped(self, texts, target_name, glossary_block):
        """预交换路径：先用 [n]/圈码替换 {{n}} 再发批，返回还原并校验后的译文。

        还原结果仍过 placeholder_ok，不合格的置 None 交给 _retry_placeholders
        兜底；实测 translategemma:4b 同等工作量请求数减半（16→8），
        耗时 72.9s→38.9s。
        """
        # 仅含占位符的段落才交换/还原：无占位符段落不碰模型输出里自然的 [1] 字面量
        swaps = [
            swap_placeholders(t) if PLACEHOLDER_RE.search(t) else (t, None)
            for t in texts
        ]
        parts = self._translate_batch_once(
            [s for s, _ in swaps], target_name, glossary_block
        )
        out = []
        for src, (_, style), part in zip(texts, swaps, parts):
            if not part:
                out.append(None)
                continue
            cand = self._postprocess(
                unswap_placeholders(part, style) if style else part
            )
            out.append(cand if placeholder_ok(src, cand) else None)
        return out

    def _translate_batch_once(self, texts, target_name, glossary_block="", _retry=True):
        """单次批量请求：一次 _chat + 一次 parse_numbered，并做一次漏段补救。

        漏段补救（_retry 仅首轮启用，避免递归放大请求数）：
        - 大面积漏段（过半且批大于 6 段）：多半是模型在长批次里丢失编号，
          对半拆开各重试一次——请求数远少于逐段；
        - 少量漏段（≥3 段）：缺失段合成一小批重试一次，成功即合并。
        剩余缺失项保持 None，由流水线逐段兜底。
        """
        self._check_cancel()
        system = build_system_prompt(target_name, glossary_block)
        user = build_user_prompt(texts)
        raw = self._chat(system, user)
        parts = parse_numbered(raw, len(texts))
        if len(texts) == 1 and parts[0] is None:
            # 纯翻译模型常直接返回译文、不带编号，这里直接采用；
            # 明显膨胀的长回复多半是解释/拒绝语，宁可保留原文
            single = strip_fences(raw)
            if single and len(single) <= max(500, len(texts[0]) * 6):
                parts = [self._postprocess(single) or None]
        if _retry and len(texts) > 1:
            missing = [i for i, p in enumerate(parts) if p is None]
            if missing and len(missing) * 2 > len(texts) and len(texts) > 6:
                mid = len(texts) // 2
                out = []
                for chunk in (texts[:mid], texts[mid:]):
                    out.extend(
                        self._translate_batch_once(
                            chunk, target_name, glossary_block, _retry=False
                        )
                    )
                return out
            if len(missing) >= 3:
                subset = [texts[i] for i in missing]
                retried = self._translate_batch_once(
                    subset, target_name, glossary_block, _retry=False
                )
                for i, val in zip(missing, retried):
                    if val is not None:
                        parts[i] = val
        return [self._postprocess(p) if p else None for p in parts]

    def _retry_placeholders(self, texts, values, target_name, glossary_block):
        """占位符丢失的段落改用 [n]（或 ①②）标记重试，还原后再次校验。

        三层兜底，任何一层成功即采用译文，全部失败则该段落保持原值：
        1. 批量重试：把丢失占位符的段落换成标记后整批重译，还原后逐段校验；
        2. 编号解析失败时逐段重译（单段时模型注意力更聚焦）；
        3. 仍不满意的段落逐段单发一次，兜底概率最高的一次尝试。
        """

        # 找出占位符丢失的段落索引：placeholder_ok 比对 {{n}} 多重集
        lost = [
            i
            for i, (src, val) in enumerate(zip(texts, values))
            if not placeholder_ok(src, val)
        ]
        if not lost:
            return values
        # 学习触发条件：本批超过一半的占位符丢失（纯 MT 模型的系统性丢弃），
        # 才切到预交换路径；偶发丢一两处的通用模型不切换，保持原提示词风格
        expected = sum(len(PLACEHOLDER_RE.findall(t)) for t in texts)
        kept = sum(len(PLACEHOLDER_RE.findall(v)) for v in values if v)
        if expected and kept * 2 < expected:
            self._ph_preswap = True
        self._check_cancel()
        # 交换后同时记住段落索引与所用风格，还原时需要按风格逆向
        swaps = [(i,) + swap_placeholders(texts[i]) for i in lost]
        system = build_system_prompt(target_name, glossary_block)
        retry_texts = [s for _, s, _ in swaps]
        try:
            raw = self._chat(system, build_user_prompt(retry_texts))
        except TranslationError:
            return values
        parts = parse_numbered(raw, len(retry_texts))
        if len(retry_texts) == 1 and parts[0] is None:
            single = strip_fences(raw)
            if single and len(single) <= max(500, len(retry_texts[0]) * 6):
                parts = [single]
        if all(p is None for p in parts):
            # 编号解析失败：逐段重试
            parts = []
            for one in retry_texts:
                try:
                    parts.append(self._chat_single(system, one))
                except TranslationError:
                    parts.append(None)
        for (i, _swapped, style), part in zip(swaps, parts):
            if not part:
                continue
            cand = self._postprocess(unswap_placeholders(part, style))
            if placeholder_ok(texts[i], cand):
                values[i] = cand
        # 兜底：批量重试仍失败的段落逐段再试一次（单段时模型更聚焦）
        for i, swapped, style in swaps:
            if placeholder_ok(texts[i], values[i]):
                continue
            self._check_cancel()
            try:
                single = self._chat_single(system, swapped)
            except TranslationError:
                continue
            if single:
                cand = self._postprocess(unswap_placeholders(single, style))
                if placeholder_ok(texts[i], cand):
                    values[i] = cand
        return values

    def _chat_single(self, system, text):
        """单段请求：仍按【1】编号协议发送，解析编号并剥离标记。

        直接发裸文本时模型可能按系统提示补上「【1】」前缀，若原样采用会把
        编号残留在译文里；统一走 build_user_prompt + parse_numbered 避免。
        过长的回复（多半是解释/拒绝语）视为失败返回 None。
        """
        raw = self._chat(system, build_user_prompt([text]))
        parts = parse_numbered(raw, 1)
        single = parts[0] if parts[0] is not None else strip_fences(raw)
        if single and len(single) <= max(500, len(text) * 6):
            return single
        return None

    def _chat(self, system, user):
        """子类实现：发起一次模型对话，返回模型输出的原始文本（不含编号解析）。"""
        raise NotImplementedError

    def test_connection(self):
        """子类实现：返回连接自检结果（中文说明），供界面“测试连接”按钮调用。"""
        raise NotImplementedError
