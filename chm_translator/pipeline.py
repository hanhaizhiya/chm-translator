"""翻译流水线：解包 → 解析全部文件 → 全局去重批量翻译 → 渲染 → 编译 CHM。

效率设计（相对旧版逐文件串行）：
1. 先解析全部待处理文件，把翻译单元汇总成一个“唯一文本池”——页眉/页脚/
   导航条等跨文件重复内容只翻译一次；
2. 唯一文本按 batch_chars 装批后由线程池并行调用引擎（Ollama 默认 2 路，
   在线 API 默认 4 路，可用 config 的 parallel_workers 覆盖）——HTTP 往返
   重叠，在线 API 通常提速 3-8 倍；
3. 渲染阶段只做本地字符串替换，按文件顺序写回并报告进度。
"""

from __future__ import annotations

import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import chm_ops, search, textproc
from .cache import TranslationCache, make_key
from .config import cache_path
from .engines import create_engine
from .engines.base import Cancelled
from .glossary import Glossary, load_glossary
from .langs import prompt_name

HTML_EXTS = {".htm", ".html", ".xhtml"}
TOC_EXTS = {".hhc", ".hhk"}

# 线程池上限：即使配置写错也不会开出离谱的并发
MAX_WORKERS = 16


def resolve_search_mode(settings, compiler_kind):
    """决定本次实际使用的搜索模式，返回 (mode, note)。

    mode 为 "native"（Windows 原生全文搜索）或 "embedded"（纯前端搜索页）。
    note 为回退/提示说明，无回退时为空串。原生全文搜索需要同时满足：
    Windows 平台、hhc.exe 编译器、32 位 ITIR/ITCC 已注册；任一不满足即
    回退到嵌入搜索页，保证产物始终具备全文搜索能力。
    """
    if (settings.get("search_mode") or "embedded") != "native":
        return "embedded", ""
    if not chm_ops.IS_WIN:
        return "embedded", "原生全文搜索仅支持 Windows，已回退为嵌入搜索页（search.html）。"
    if compiler_kind != "hhc":
        return "embedded", "原生全文搜索需要 Windows 的 hhc.exe 编译器，已回退为嵌入搜索页（search.html）。"
    ok, detail = chm_ops.native_search_status()
    if not ok:
        return "embedded", f"原生全文搜索不可用（{detail}），已回退为嵌入搜索页（search.html）。"
    return "native", ""


def group_search_merges(outputs):
    """按输出目录分组，返回 {输出路径: [同目录其它输出 CHM 文件名...]}。

    [MERGE FILES] 只在同一目录内生效：同一输出目录下的一批 CHM 互相列入
    合并清单实现联合搜索；不同目录之间无法合并，清单为空。
    """
    groups = {}
    for out in outputs:
        key = os.path.normcase(os.path.dirname(os.path.abspath(out)))
        groups.setdefault(key, []).append(os.path.basename(out))
    result = {}
    for out in outputs:
        key = os.path.normcase(os.path.dirname(os.path.abspath(out)))
        base = os.path.basename(out)
        result[out] = sorted(
            name
            for name in groups[key]
            if os.path.normcase(name) != os.path.normcase(base)
        )
    return result


class Pipeline:
    """两阶段翻译流水线。

    阶段 1（解析）：逐文件读入全部待处理文件，把正文拆成“翻译单元”
      （html：文本 token / toc：参数单元），汇总成“唯一文本池”——
      页眉/页脚/导航条等跨文件重复内容只翻译一次；
    阶段 2（翻译+渲染）：唯一文本过滤（无字母/术语直取/已译/缓存）后
      按 batch_chars 装批、多线程并行调用引擎；译完后主线程串行渲染
      各文件并写回，最后生成搜索页并编译 CHM。

    所有耗时瓶颈（模型 HTTP 往返）在线程池里并行，本地解析/渲染
    全部在主线程执行——worker 不碰共享状态，主线程统一合并结果，
    因此无需加锁。
    """

    def __init__(self, settings, log_cb, progress_cb, cancel_event):
        # settings 是 Settings 容器（dict 风格访问）；
        # log_cb / progress_cb 是界面回调；cancel_event 是 threading.Event
        self.settings = settings
        self.log = log_cb or (lambda msg: None)
        self.progress = progress_cb or (lambda *a: None)
        self.cancel = cancel_event
        self.engine = None
        self.cache = None
        self.glossary = None

    def _check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled()

    # ------------------------------------------------------------ 解析阶段

    def _parse_target(self, path, rel, kind):
        """解析一个待翻译文件，返回记录（含 tokens/units）。

        HTML 与 .hhc/.hhk 的单元提取方式不同，但后续去重/翻译流程一致；
        codec 记录下来供渲染时按原编码写回（目录文件走 encode_toc 特判）。
        kind="toc" 时直接抽取参数单元（URL、标题等需翻译字段），
        kind="html" 时用 token 切分 + build_units 产出段落单元。
        """
        with open(path, "rb") as f:
            data = f.read()
        if kind == "toc":
            # 目录文件不能盲信 meta charset（常见残留 iso-8859-1），
            # 需按真实字节识别 GBK/GB18030 等编码，见 textproc.decode_toc
            text, codec = textproc.decode_toc(data)
            units = textproc.extract_param_units(text)
            tokens = None
        else:
            text, codec = textproc.decode_html(data)
            tokens = textproc.tokenize(text)
            units = textproc.build_units(
                tokens, translate_attrs=bool(self.settings["translate_attrs"])
            )
        return {
            "path": path,
            "rel": rel,
            "kind": kind,
            "codec": codec,
            "text": text,
            "tokens": tokens,
            "units": units,
        }

    # ------------------------------------------------------------ 批量翻译

    @staticmethod
    def _plan_batches(pending, batch_chars):
        """把所有待译文本按字符预算贪心装批（保持出现顺序）。

        贪心策略：顺序扫描，遇“当前批次 + 本段超预算”就封批、开新批；
        单段超预算时仍单独成批（避免把超大段落拆给模型导致编号对不上）。
        """
        batches = []
        current, size = [], 0
        for src in pending:
            if current and size + len(src) > batch_chars:
                batches.append(current)
                current, size = [], 0
            current.append(src)
            size += len(src)
        if current:
            batches.append(current)
        return batches

    def _worker_count(self, n_batches):
        """并发路数：配置优先；0/缺省时按引擎给默认（本地模型 2，在线 4）。

        本地 Ollama 要占显存/内存，2 路足够填满 GPU 利用率；
        在线 API 无本地资源约束，4 路把往返延迟充分重叠起来。
        最终夹在 [1, n_batches, MAX_WORKERS] 之间：批数比线程还少时
        绝不空转，配置写 99 也不会真的开 99 个连接。
        """
        raw = int(self.settings.get("parallel_workers") or 0)
        if raw <= 0:
            label = getattr(self.engine, "label", "")
            raw = 2 if label == "ollama" else 4
        return max(1, min(raw, n_batches, MAX_WORKERS))

    def _translate_unique(self, unique_order):
        """全局去重后的翻译主流程。

        入参是保序的唯一文本列表；依次过滤：无字母 → 术语表直取 →
        已是目标语言 → 缓存命中，剩下的装批并行翻译。

        返回 (resolved, failed, cache_hits, batches)：
        - resolved: src -> 译文（术语表/缓存/新译合并）
        - failed:   尝试过但仍为空的 src 集合
        - cache_hits: 由缓存直接命中的 src 集合（供每文件命中统计）
        - batches:  本次实际提交的批次数（0 表示全部命中缓存）

        线程模型：worker 只做“批 → [(src, 译文)]”的纯计算，不碰共享状态；
        结果全部在 as_completed 循环里由主线程合并——免锁且任何引擎异常
        都能干净地中止剩余批次。
        """
        target = self.settings["target_lang"]
        gl = self.glossary
        cache = self.cache
        engine_id = self.engine.engine_id()
        gl_hash = gl.hash() if gl else "none"

        resolved = {}
        cache_hits = set()
        failed = set()
        pending = []
        for src in unique_order:
            self._check_cancel()
            # 过滤链（顺序即开销从低到高）：
            # 1) 无字母的纯符号/数字串不值得翻译，直接跳过；
            # 2) 术语表整段命中：固定译文，免走模型；
            # 3) 已经含有目标语言文字：可能已译过，避免重复翻译；
            # 4) 缓存命中：上次运行的结果，直接复用。
            if not textproc.has_letters(src):
                continue
            if gl:
                hit = gl.fast_lookup(src)
                if hit is not None:
                    resolved[src] = hit
                    continue
            if textproc.looks_already_target(src, target):
                continue
            if cache:
                cached = cache.get(make_key(engine_id, target, gl_hash, src))
                if cached is not None:
                    resolved[src] = cached
                    cache_hits.add(src)
                    continue
            pending.append(src)

        batch_chars = max(400, int(self.settings["batch_chars"]))
        batches = self._plan_batches(pending, batch_chars)
        if not batches:
            return resolved, failed, cache_hits, batches

        target_name = prompt_name(target)
        glossary_block = gl.prompt_block() if gl else "（无）"
        abort = threading.Event()

        def work(batch):
            # 纯函数式 worker：输入一批原文，输出（原文, 译文或 None）对。
            # 只在本地计算，不写 resolved/缓存——写出与落盘全部留给主线程。
            if abort.is_set():
                return []
            try:
                parts = self.engine.translate_batch(
                    batch, target_name, glossary_block
                )
            except Cancelled:
                raise
            except Exception:
                # 引擎级故障（连不上、Key 无效等）：置位 abort 让兄弟线程
                # 迅速放弃，同时把异常抛回主线程统一报错
                abort.set()
                raise
            if parts is None:
                parts = [None] * len(batch)
            out = []
            for src, part in zip(batch, parts):
                text = " ".join(str(part).split()) if part else ""
                if not text:
                    # 批内漏译：单段补译一次（原逐段兜底逻辑）
                    self._check_cancel()
                    try:
                        retry = self.engine.translate_batch(
                            [src], target_name, glossary_block
                        )
                    except Cancelled:
                        raise
                    except Exception:
                        abort.set()
                        raise
                    text = (
                        " ".join(str(retry[0]).split()) if retry and retry[0] else ""
                    )
                out.append((src, text or None))
            return out

        engine_fail = (
            "翻译引擎调用失败：{}\n请先在界面点击“测试连接”确认引擎可用，再重试。"
        )
        workers = self._worker_count(len(batches))
        self.log(f"并行翻译：{len(batches)} 批，{workers} 路并发")
        executor = ThreadPoolExecutor(max_workers=workers)
        futures = [executor.submit(work, b) for b in batches]
        try:
            done = 0
            # 主线程收集结果：谁先完成谁先合并，顺序无关紧要
            # （resolved 以 src 为键，重复写入是幂等的）
            for fut in as_completed(futures):
                try:
                    pairs = fut.result()
                except Cancelled:
                    raise
                except Exception as e:
                    # 首个引擎异常即中止：abort 已置位，其余批次不再发起请求
                    abort.set()
                    raise RuntimeError(engine_fail.format(e)) from e
                for src, text in pairs:
                    if text:
                        resolved[src] = text
                        if cache:
                            # 落库交给主线程串行写，避免多线程同时写 SQLite
                            cache.put(
                                make_key(engine_id, target, gl_hash, src), text
                            )
                    else:
                        failed.add(src)
                if cache:
                    # 每批一提交：即使中途崩溃，已译部分也留在缓存里
                    cache.commit()
                done += 1
                self.progress(done, len(batches), "翻译批次")
                self._check_cancel()
        finally:
            # 取消/出错后让排队批次立刻作废；已在飞的 HTTP 请求自行超时结束
            abort.set()
            executor.shutdown(wait=False, cancel_futures=True)
        return resolved, failed, cache_hits, batches

    # ------------------------------------------------------------ 总流程

    def run(self, chm_path, output_path, title="", merge_files=None):
        """流水线主入口：解包 CHM → 解析 → 翻译 → 渲染 → 搜索页/索引 → 编译。

        merge_files 为同目录其它输出 CHM 文件名列表，仅原生全文搜索模式用于
        生成 [MERGE FILES] 联合搜索清单。返回 stats 字典：files/units/failed/
        hits/compiled/compile_note/search_mode/search_note/workdir/output，
        供界面展示最终统计与产物位置。
        """
        if not os.path.isfile(chm_path):
            raise RuntimeError("找不到 CHM 文件。")
        out_dir = os.path.dirname(os.path.abspath(output_path)) or "."
        os.makedirs(out_dir, exist_ok=True)
        stem = os.path.splitext(os.path.basename(output_path))[0]
        work_dir = os.path.join(out_dir, stem + "_翻译工作区")
        src_dir = os.path.join(work_dir, "extracted")
        dst_dir = os.path.join(work_dir, "translated")
        os.makedirs(work_dir, exist_ok=True)
        self.log(f"工作目录：{work_dir}")

        # 检测解包工具（7-Zip / hh.exe …），失败则给出明确指引
        kind, tool = chm_ops.detect_extractor()
        if not tool:
            raise RuntimeError(
                "未找到解包工具：请安装 7-Zip；Windows 用户也可依赖系统自带的 hh.exe。"
            )
        self._check_cancel()

        # 已解包过就复用，省去重复解包；用户想重来就删工作目录
        if not (os.path.isdir(src_dir) and chm_ops._has_files(src_dir)):
            os.makedirs(src_dir, exist_ok=True)
            self.log(f"解包 CHM（{kind}）：{chm_path}")
            chm_ops.extract_chm(tool, kind, chm_path, src_dir, log=self.log)
        else:
            self.log("复用已解包目录（如需重新解包请删除工作目录）。")

        # 目标目录 = 解包目录的副本：译文只写副本，原始解包保持干净可重跑
        if os.path.isdir(dst_dir):
            shutil.rmtree(dst_dir)
        os.makedirs(dst_dir)
        chm_ops.copy_tree_filtered(src_dir, dst_dir)

        # 收集待处理文件：HTML 正文 + HHC/HHK 目录（目录里的标题也要翻译）
        targets = []
        for root, _dirs, files in os.walk(dst_dir):
            for fn in files:
                ext = os.path.splitext(fn)[1].lower()
                if ext in HTML_EXTS or ext in TOC_EXTS:
                    targets.append(os.path.join(root, fn))
        targets.sort()
        total = len(targets)
        self.log(f"待处理文件：{total} 个")

        glossary_path = self.settings["glossary_path"]
        if glossary_path and not os.path.isfile(glossary_path):
            raise RuntimeError(f"找不到术语表文件：{glossary_path}")
        self.glossary = Glossary(load_glossary(glossary_path)) if glossary_path else None
        if self.glossary and self.glossary.table:
            self.log(f"已加载术语表：{len(self.glossary.table)} 条")
        self.cache = TranslationCache(cache_path()) if self.settings["use_cache"] else None
        try:
            self.engine = create_engine(self.settings, self.cancel)
        except Exception:
            # 引擎创建失败（如在线引擎缺 Key）发生在 try/finally 之外，
            # 需手动关闭已打开的缓存连接，避免 SQLite 句柄泄漏
            if self.cache:
                self.cache.close()
                self.cache = None
            raise

        stats = {
            "files": total,
            "units": 0,
            "failed": 0,
            "hits": 0,
            "compiled": False,
            "compile_note": "",
            "search_mode": "embedded",
            "search_note": "",
            "workdir": work_dir,
            "output": output_path,
        }
        try:
            # ---- 阶段 1：解析全部文件（纯本地 CPU，很快）----
            # 解析失败的单文件只记日志跳过，不拖垮整个任务
            records = []
            for path in targets:
                self._check_cancel()
                rel = os.path.relpath(path, dst_dir)
                ext = os.path.splitext(path)[1].lower()
                try:
                    rec = self._parse_target(
                        path, rel, "toc" if ext in TOC_EXTS else "html"
                    )
                except Cancelled:
                    raise
                except Exception as e:
                    self.log(f"[失败] {rel}: {e}")
                    continue
                if rec["units"]:
                    records.append(rec)

            # 汇总唯一文本池（保持首次出现顺序，保证批次内容可复现）
            seen = set()
            unique_order = []
            for rec in records:
                for unit in rec["units"]:
                    if unit.source not in seen:
                        seen.add(unit.source)
                        unique_order.append(unit.source)
            self.log(f"解析完成：{len(records)} 个文件，{len(unique_order)} 条唯一文本")

            # ---- 阶段 2：全局去重 + 并行批量翻译 ----
            resolved, failed_srcs, cache_hits, batches = self._translate_unique(
                unique_order
            )
            if batches:
                self.log(
                    f"翻译完成：{len(resolved)} 条有效译文，"
                    f"{len(failed_srcs)} 条失败，缓存命中 {len(cache_hits)} 条"
                )

            # 编译器与搜索模式需在渲染前确定：原生全文搜索的索引按系统 ANSI
            # 解释 HTML 字节，页面必须按 ANSI 写回；嵌入模式保持原编码
            comp_kind, compiler = chm_ops.find_compiler(
                self.settings.get("compiler_path", "")
            )
            mode, search_note = resolve_search_mode(self.settings, comp_kind)
            stats["search_mode"] = mode
            stats["search_note"] = search_note
            self.log(f"搜索模式：{'原生全文搜索' if mode == 'native' else '嵌入搜索页'}")
            if search_note:
                self.log(search_note)

            # ---- 阶段 3：渲染并写回各文件 ----
            # 渲染 = 把译文按原 token 对位替换回 HTML/TOC 结构；纯内存操作
            ansi_fail = []
            for index, rec in enumerate(records):
                self._check_cancel()
                values = [resolved.get(u.source) for u in rec["units"]]
                if rec["kind"] == "toc":
                    # 目录文件：参数级替换，按原 codec 编码写回
                    new_text, render_failed = textproc.render_params(
                        rec["text"], rec["units"], values
                    )
                    out, _ = textproc.encode_toc(new_text, rec["codec"])
                else:
                    # 普通 HTML：按 token 渲染新文档，再按原编码写回
                    new_html, render_failed = textproc.render(
                        rec["tokens"], rec["units"], values
                    )
                    if mode == "native":
                        # 原生全文搜索：按系统 ANSI 写回并同步 meta charset，
                        # 否则 hhc 会把 UTF-8 中文索引成乱码
                        out, _codec, ansi_ok = textproc.encode_html_ansi(
                            new_html, rec["codec"]
                        )
                        if not ansi_ok:
                            ansi_fail.append(rec["rel"])
                    else:
                        out, _ = textproc.encode_html(new_html, rec["codec"])
                with open(rec["path"], "wb") as f:
                    f.write(out)
                units_n = len(rec["units"])
                # 失败数 = 渲染失败 + 翻译失败（翻译失败的段落会保留原文）
                failed_n = render_failed + sum(
                    1 for u in rec["units"] if u.source in failed_srcs
                )
                hits_n = sum(1 for u in rec["units"] if u.source in cache_hits)
                self.log(
                    f"[{index + 1}/{len(records)}] {rec['rel']}：{units_n} 段，"
                    f"失败 {failed_n}，缓存命中 {hits_n}"
                )
                stats["units"] += units_n
                stats["failed"] += failed_n
                stats["hits"] += hits_n
                self.progress(index + 1, len(records), rec["rel"])

            self._check_cancel()
            out_title = title.strip() or stem
            if mode == "native" and ansi_fail:
                warn = (
                    f"{len(ansi_fail)} 个页面含系统 ANSI 无法表示的字符，已保持 UTF-8；"
                    "原生全文搜索对这些页面的结果可能乱码，建议改用嵌入搜索页。"
                )
                stats["search_note"] = (
                    f"{stats['search_note']}；{warn}" if stats["search_note"] else warn
                )
                self.log(warn)
            if mode == "native":
                # 原生全文搜索：不生成/注入 search.html，由 hhc 生成 /$FIftiMain 索引；
                # 同目录关联输出 CHM 通过 [MERGE FILES] 互相联合搜索
                peers = [os.path.basename(str(p)) for p in (merge_files or []) if p]
                hhp = chm_ops.generate_hhp(
                    dst_dir,
                    out_title,
                    self.settings["target_lang"],
                    log=self.log,
                    fulltext=True,
                    merge_files=peers,
                )
                if peers:
                    self.log(
                        f"原生全文搜索：合并同目录 CHM {len(peers)} 本：{'、'.join(peers)}"
                    )
            else:
                # 生成纯前端搜索页（零注册表、零 ITIR 依赖）
                search.generate_search_files(dst_dir, out_title, log=self.log)
                # 把"全文搜索"入口注入 .hhc 目录——导航栏"搜索"标签依赖 ITIR
                # 索引（绿色编译器下不可用），目录条目是唯一与引擎无关的入口
                chm_ops.add_search_to_toc(dst_dir, log=self.log)
                hhp = chm_ops.generate_hhp(
                    dst_dir, out_title, self.settings["target_lang"], log=self.log
                )
            compiled_chm = None
            if compiler:
                try:
                    compiled_chm, compile_hint = chm_ops.compile_chm(
                        dst_dir, hhp, compiler, log=self.log
                    )
                    if compile_hint:
                        stats["compile_note"] = compile_hint
                    if mode == "native" and not chm_ops.chm_has_fulltext_index(
                        compiled_chm
                    ):
                        warn = "原生全文搜索索引未在产物中检出（/$FIftiMain 为空），搜索页可能不可用。"
                        stats["search_note"] = (
                            f"{stats['search_note']}；{warn}"
                            if stats["search_note"]
                            else warn
                        )
                        self.log(warn)
                except Exception as e:
                    # 编译失败不致命：译文目录仍然有效，用户可以手动编译
                    stats["compile_note"] = f"编译失败：{e}"
                    self.log(stats["compile_note"])
            else:
                stats["compile_note"] = (
                    "未找到 CHM 编译器（hhc.exe / chmcmd）。可把 hhc 相关文件放入软件目录的 "
                    "htmlhelp 文件夹（即插即用），或安装 HTML Help Workshop / chmcmd 后在"
                    "“高级选项 → CHM 编译器”指定路径。"
                )
                self.log(stats["compile_note"])
            if compiled_chm:
                shutil.copyfile(compiled_chm, output_path)
                stats["compiled"] = True
                self.log(f"完成：已生成 {output_path}")
            else:
                self.log(f"翻译源目录：{dst_dir}")
            return stats
        finally:
            # 无论成功/失败/取消，都要关掉缓存连接，避免 SQLite 锁残留
            if self.cache:
                self.cache.close()
