"""Tkinter 图形界面。

线程模型：Tk 主线程只负责绘制与事件分发；耗时操作（工具检测、模型列表拉取、
翻译与打包）都在 daemon 线程中执行，结果经 self.events 队列回传（log / progress /
tools / test / models / batch_done 等事件），由 _poll_events 定时取回并在主线程
更新界面。所有 Tk 控件只被主线程触碰。
"""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import chm_ops
from .config import Settings
from .engines import create_engine
from .engines.base import Cancelled, http_json
from .langs import LANGUAGES, code_from_label, combo_labels
from .pipeline import Pipeline, group_search_merges

# 常见 OpenAI 兼容模型的预设：仅作下拉建议，Combobox 可编辑，支持手输任意模型名
OPENAI_MODEL_PRESETS = [
    "gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "deepseek-chat", "deepseek-reasoner",
    "qwen-plus", "qwen-turbo", "glm-4-plus", "moonshot-v1-8k",
]


class App(tk.Tk):
    """主窗口：来源选择 → 引擎配置 → 批量翻译 → 日志/进度汇总 的单窗口应用。"""

    def __init__(self):
        """构建窗口并启动后台初始任务。

        生命周期：_build_ui 建界面 → _load_to_ui 回填设置 → _toggle_engine
        显示对应引擎面板 → _poll_events 开始轮询事件 → _detect_tools 与
        _fetch_models 立即在后台执行，避免首屏阻塞。
        """
        super().__init__()
        self.title("CHM 翻译助手")
        self.geometry("900x720")
        self.minsize(780, 620)
        self.settings = Settings.load()     # 全局配置（引擎/地址/语言/高级参数），启动回填、退出回写
        self.events = queue.Queue()         # 线程→主线程事件队列：后台线程只 put，主线程只 get
        self.cancel = threading.Event()     # 协作式取消标志：_cancel 置位，pipeline 轮询感知后主动中断
        self.worker = None                  # 当前翻译工作线程：防止重复启动，退出前据其判断任务是否进行
        self.testing = False                # 连接测试进行中：挡掉重复点击产生的并发测试
        self.last_output = ""               # 最近一次成功输出的 CHM 路径，供「打开输出目录」使用
        # 来源选择状态：文件模式存路径列表；文件夹模式存根目录与递归结果
        self._picked_files = []
        self._picked_folder = ""
        self._picked_found = []

        self._build_ui()
        self._load_to_ui()
        self._toggle_engine()
        self.protocol("WM_DELETE_WINDOW", self._on_close)   # 拦截关闭按钮：先走统一清理再销毁
        self._poll_id = self.after(100, self._poll_events)  # 轮询定时器句柄，退出时用 after_cancel 撤销
        threading.Thread(target=self._detect_tools, daemon=True).start()  # 工具检测走后台，避免启动卡顿
        self._fetch_models(False)  # 启动即拉取模型列表（失败静默：服务可能还没起来）

    # ------------------------------------------------------------ UI 构建

    def _build_ui(self):
        """自上而下分区构建界面：来源 → 引擎 → 高级选项 → 操作/进度 → 日志 → 工具状态。

        整体 grid 布局且日志区所在行设 weight=1：窗口纵向拉伸时优先扩日志区，
        其余分区保持原有比例。
        """
        pad = {"padx": 6, "pady": 4}
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)

        # 来源区：文件（可多选）与文件夹两种模式共用一套选择与执行流程
        source = ttk.LabelFrame(root, text="翻译来源", padding=8)
        source.grid(row=0, column=0, sticky="ew", **pad)
        source.columnconfigure(2, weight=1)

        self.source_mode_var = tk.StringVar(value="files")
        self.mode_files_rb = ttk.Radiobutton(
            source, text="CHM 文件（可单选或多选）", value="files",
            variable=self.source_mode_var, command=self._on_source_mode,
        )
        self.mode_files_rb.grid(row=0, column=0, sticky="w")
        self.mode_folder_rb = ttk.Radiobutton(
            source, text="文件夹（递归子文件夹，保持 CHM 互链）", value="folder",
            variable=self.source_mode_var, command=self._on_source_mode,
        )
        self.mode_folder_rb.grid(row=0, column=1, sticky="w", padx=(16, 0))

        self.pick_btn = ttk.Button(source, text="选择文件…", command=self._pick_source)
        self.pick_btn.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.pick_info_var = tk.StringVar(value="尚未选择")
        ttk.Label(source, textvariable=self.pick_info_var, foreground="#555").grid(
            row=1, column=1, columnspan=2, sticky="w", padx=(12, 0), pady=(6, 0)
        )

        list_row = ttk.Frame(source)
        list_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        list_row.columnconfigure(0, weight=1)
        self.pick_list = tk.Listbox(list_row, height=3, activestyle="none")
        self.pick_list.grid(row=0, column=0, sticky="ew")
        pick_scroll = ttk.Scrollbar(list_row, command=self.pick_list.yview)
        pick_scroll.grid(row=0, column=1, sticky="ns")
        self.pick_list.configure(yscrollcommand=pick_scroll.set)

        # 语言与引擎：语言固定下拉；引擎单选切换本地/在线，两套连接配置靠显隐切换
        engine_frame = ttk.LabelFrame(root, text="翻译引擎", padding=8)
        engine_frame.grid(row=1, column=0, sticky="ew", **pad)
        engine_frame.columnconfigure(1, weight=1)

        ttk.Label(engine_frame, text="目标语言：").grid(row=0, column=0, sticky="w")
        self.lang_var = tk.StringVar()
        self.lang_combo = ttk.Combobox(
            engine_frame, textvariable=self.lang_var, values=combo_labels(), state="readonly", width=24
        )  # readonly：取值范围受代码控制，防止用户手输非法语言值
        self.lang_combo.grid(row=0, column=1, sticky="w", padx=4)

        radio_row = ttk.Frame(engine_frame)
        radio_row.grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.engine_var = tk.StringVar(value="ollama")
        ttk.Radiobutton(
            radio_row, text="本地 Ollama", value="ollama", variable=self.engine_var,
            command=self._toggle_engine,
        ).pack(side="left", padx=(0, 16))
        ttk.Radiobutton(
            radio_row, text="在线 API（OpenAI 兼容）", value="openai", variable=self.engine_var,
            command=self._toggle_engine,
        ).pack(side="left")

        # 本地/在线两套连接配置同处一个 LabelFrame：grid_remove 只是隐藏而非销毁，
        # 切换引擎时无需重建控件，已有输入内容也能保留
        self.ollama_frame = ttk.Frame(engine_frame)
        self.ollama_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        self.ollama_frame.columnconfigure(1, weight=1)
        self.glossary_var = tk.StringVar()
        self.ollama_url_var = tk.StringVar()
        self.ollama_model_var = tk.StringVar()
        ttk.Label(self.ollama_frame, text="服务地址：").grid(row=0, column=0, sticky="w")
        ttk.Entry(self.ollama_frame, textvariable=self.ollama_url_var).grid(
            row=0, column=1, sticky="ew", padx=4
        )
        ttk.Label(self.ollama_frame, text="模型：").grid(row=1, column=0, sticky="w")
        self.ollama_model_combo = ttk.Combobox(
            self.ollama_frame, textvariable=self.ollama_model_var
        )
        self.ollama_model_combo.grid(row=1, column=1, sticky="ew", padx=4, pady=(4, 0))
        self.refresh_btn = ttk.Button(
            self.ollama_frame, text="刷新列表", command=lambda: self._fetch_models(True)
        )
        self.refresh_btn.grid(row=1, column=2, padx=4, pady=(4, 0))
        ttk.Button(self.ollama_frame, text="测试连接", command=self._test_engine).grid(
            row=0, column=3, rowspan=2, padx=4
        )

        # 在线 API 用预设下拉 + 可编辑：预设覆盖常见模型，手输则支持任意兼容接口的自定义模型
        self.openai_frame = ttk.Frame(engine_frame)
        self.openai_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        self.openai_frame.columnconfigure(1, weight=1)
        self.openai_url_var = tk.StringVar()
        self.openai_key_var = tk.StringVar()
        self.openai_model_var = tk.StringVar()
        ttk.Label(self.openai_frame, text="接口地址：").grid(row=0, column=0, sticky="w")
        ttk.Entry(self.openai_frame, textvariable=self.openai_url_var).grid(
            row=0, column=1, sticky="ew", padx=4
        )
        ttk.Label(self.openai_frame, text="API Key：").grid(row=1, column=0, sticky="w")
        ttk.Entry(self.openai_frame, textvariable=self.openai_key_var, show="*").grid(
            row=1, column=1, sticky="ew", padx=4
        )
        ttk.Label(self.openai_frame, text="模型：").grid(row=2, column=0, sticky="w")
        self.openai_model_combo = ttk.Combobox(
            self.openai_frame, textvariable=self.openai_model_var, values=OPENAI_MODEL_PRESETS
        )
        self.openai_model_combo.grid(row=2, column=1, sticky="ew", padx=4)
        ttk.Button(self.openai_frame, text="测试连接", command=self._test_engine).grid(
            row=0, column=2, rowspan=3, padx=4
        )

        # 高级选项：术语表与编译器走「输入框 + 浏览」模式，可手输也可点选
        adv = ttk.LabelFrame(root, text="高级选项", padding=8)
        adv.grid(row=2, column=0, sticky="ew", **pad)
        adv.columnconfigure(1, weight=1)
        ttk.Label(adv, text="术语表：").grid(row=0, column=0, sticky="w")
        ttk.Entry(adv, textvariable=self.glossary_var).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(adv, text="浏览…", command=self._browse_glossary).grid(row=0, column=2)

        opts = ttk.Frame(adv)
        opts.grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.use_cache_var = tk.BooleanVar()
        self.translate_attrs_var = tk.BooleanVar()
        ttk.Checkbutton(opts, text="使用翻译缓存（重复翻译几乎零耗时）", variable=self.use_cache_var).pack(
            side="left", padx=(0, 16)
        )
        ttk.Checkbutton(opts, text="翻译 alt / title 等提示属性", variable=self.translate_attrs_var).pack(
            side="left", padx=(0, 16)
        )
        ttk.Label(opts, text="每批字符数：").pack(side="left")
        self.batch_var = tk.StringVar()
        ttk.Spinbox(opts, from_=500, to=4000, increment=100, textvariable=self.batch_var, width=6).pack(
            side="left"
        )

        ttk.Label(adv, text="CHM 编译器：").grid(row=2, column=0, sticky="w", pady=(4, 0))
        self.compiler_var = tk.StringVar()
        ttk.Entry(adv, textvariable=self.compiler_var).grid(
            row=2, column=1, sticky="ew", padx=4, pady=(4, 0)
        )
        ttk.Button(adv, text="浏览…", command=self._browse_compiler).grid(
            row=2, column=2, pady=(4, 0)
        )

        search_row = ttk.Frame(adv)
        search_row.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(search_row, text="搜索模式：").pack(side="left")
        self.search_mode_var = tk.StringVar(value="embedded")
        ttk.Radiobutton(
            search_row,
            text="嵌入搜索页（纯前端，跨平台零依赖）",
            value="embedded",
            variable=self.search_mode_var,
        ).pack(side="left", padx=(4, 14))
        ttk.Radiobutton(
            search_row,
            text="原生全文搜索（Windows，关联 CHM 可联合搜索）",
            value="native",
            variable=self.search_mode_var,
        ).pack(side="left")

        # 操作行：开始/取消互斥可用（_set_running 控制），打开输出目录依赖 last_output；
        # 状态文字放右侧，与进度条形成「数字 + 条」的双反馈
        actions = ttk.Frame(root)
        actions.grid(row=3, column=0, sticky="ew", **pad)
        self.start_btn = ttk.Button(actions, text="开始翻译", command=self._start)
        self.start_btn.pack(side="left")
        self.cancel_btn = ttk.Button(actions, text="取消", command=self._cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=6)
        self.open_btn = ttk.Button(actions, text="打开输出目录", command=self._open_output, state="disabled")
        self.open_btn.pack(side="left", padx=6)
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(actions, textvariable=self.status_var).pack(side="right")

        self.progress = ttk.Progressbar(root, mode="determinate")
        self.progress.grid(row=4, column=0, sticky="ew", **pad)

        # 日志区：只读 Text + 滚动条，占满剩余高度（row weight=1），是长时间任务的
        # 主要观察窗口；工具状态栏单独一行放最底部
        log_frame = ttk.LabelFrame(root, text="日志", padding=4)
        log_frame.grid(row=5, column=0, sticky="nsew", **pad)
        root.rowconfigure(5, weight=1)
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.log_text = tk.Text(log_frame, height=14, state="disabled", wrap="word")
        self.log_text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scroll.set)

        # 工具状态栏
        self.tools_var = tk.StringVar(value="正在检测解包/编译工具……")
        ttk.Label(root, textvariable=self.tools_var, foreground="#555").grid(
            row=6, column=0, sticky="w", padx=8
        )

    # ------------------------------------------------------------ 配置读写

    def _load_to_ui(self):
        """把 Settings 载入各控件；语言是 code↔标签双向映射，故循环反查而非直接用标签匹配。"""
        s = self.settings
        self.engine_var.set(s["engine"])
        self.ollama_url_var.set(s["ollama"]["base_url"])
        self.ollama_model_var.set(s["ollama"]["model"])
        self.openai_url_var.set(s["openai"]["base_url"])
        self.openai_key_var.set(s["openai"]["api_key"])
        self.openai_model_var.set(s["openai"]["model"])
        self.glossary_var.set(s["glossary_path"])
        self.use_cache_var.set(bool(s["use_cache"]))
        self.translate_attrs_var.set(bool(s["translate_attrs"]))
        self.batch_var.set(str(s["batch_chars"]))
        self.compiler_var.set(s.get("compiler_path", ""))
        self.search_mode_var.set(s.get("search_mode", "embedded") or "embedded")
        for code, label, _, _ in LANGUAGES:
            if code == s["target_lang"]:
                self.lang_var.set(f"{label} ({code})")
                break
        else:
            self.lang_var.set(combo_labels()[0])

    def _save_from_ui(self):
        """把各控件回写 Settings；空地址/模型回落默认值，batch_chars 夹取到合法区间。

        兜底默认值的原因：引擎层对空 URL 会直接失败，提前归一化可避免把半成品
        配置存进设置文件。
        """
        s = self.settings
        s["engine"] = self.engine_var.get()
        s["ollama"]["base_url"] = self.ollama_url_var.get().strip() or "http://localhost:11434"
        s["ollama"]["model"] = self.ollama_model_var.get().strip() or "qwen3.5:9b"
        s["openai"]["base_url"] = self.openai_url_var.get().strip() or "https://api.openai.com/v1"
        s["openai"]["api_key"] = self.openai_key_var.get().strip()
        s["openai"]["model"] = self.openai_model_var.get().strip() or "gpt-4o-mini"
        s["target_lang"] = code_from_label(self.lang_var.get())
        s["glossary_path"] = self.glossary_var.get().strip()
        try:
            s["batch_chars"] = max(500, min(4000, int(self.batch_var.get())))
        except ValueError:
            s["batch_chars"] = 1800
            self.batch_var.set("1800")
        s["use_cache"] = bool(self.use_cache_var.get())
        s["translate_attrs"] = bool(self.translate_attrs_var.get())
        s["compiler_path"] = self.compiler_var.get().strip()
        s["search_mode"] = self.search_mode_var.get() or "embedded"

    # ------------------------------------------------------------ 交互

    def _toggle_engine(self):
        """按当前单选值显示/隐藏两套引擎配置面板。

        两套面板同时存在于布局中，用 grid_remove/grid 切换而不是销毁重建：
        控件与输入值得以保留，切换无闪烁。
        """
        if self.engine_var.get() == "openai":
            self.ollama_frame.grid_remove()
            self.openai_frame.grid()
        else:
            self.openai_frame.grid_remove()
            self.ollama_frame.grid()

    def _on_source_mode(self):
        """切换来源模式时清空另一模式的选择，避免两种状态的语义混淆。"""
        folder_mode = self.source_mode_var.get() == "folder"
        self.pick_btn.configure(text="选择文件夹…" if folder_mode else "选择文件…")
        # 切换模式时清空另一模式的选择，避免心智负担
        self._picked_files = []
        self._picked_folder = ""
        self._picked_found = []
        self._refresh_pick_list()

    def _refresh_pick_list(self):
        """按当前模式重绘选择清单与提示文字；文件夹模式显示相对路径便于辨识结构。"""
        self.pick_list.delete(0, "end")
        if self.source_mode_var.get() == "folder":
            if self._picked_folder and self._picked_found:
                base = os.path.basename(self._picked_folder.rstrip("\\/"))
                self.pick_info_var.set(
                    f"文件夹「{base}」：共 {len(self._picked_found)} 本 CHM（含子文件夹）"
                )
                for p in self._picked_found:
                    self.pick_list.insert("end", os.path.relpath(p, self._picked_folder))
            else:
                self.pick_info_var.set("尚未选择文件夹")
        else:
            if self._picked_files:
                self.pick_info_var.set(f"已选 {len(self._picked_files)} 个文件")
                for p in self._picked_files:
                    self.pick_list.insert("end", p)
            else:
                self.pick_info_var.set("尚未选择文件")

    def _pick_source(self):
        """选择翻译来源；文件夹模式一次性递归扫描全部 CHM 并过滤输出/工作目录。

        过滤 *_翻译输出 / *_翻译工作区 是为了幂等：重复运行同一文件夹时不会
        把上次产物再次选进来，避免自我嵌套翻译。
        """
        if self.source_mode_var.get() == "folder":
            folder = filedialog.askdirectory(title="选择包含 CHM 的文件夹（会递归子文件夹）")
            if not folder:
                return
            base = os.path.basename(folder.rstrip("\\/"))
            if base.endswith(("_翻译输出", "_翻译工作区")):
                messagebox.showwarning("提示", "请选择原始文件夹，而不是翻译输出或工作目录。")
                return
            found = []
            for dirpath, dirnames, filenames in os.walk(folder):
                # 跳过以往运行产生的输出与工作目录，避免重复翻译
                dirnames[:] = [
                    d for d in dirnames if not d.endswith(("_翻译输出", "_翻译工作区"))
                ]
                for fn in filenames:
                    if fn.lower().endswith(".chm"):
                        found.append(os.path.join(dirpath, fn))
            found.sort()
            if not found:
                messagebox.showwarning("提示", "该文件夹（含子文件夹）中没有找到 CHM 文件。")
                return
            self._picked_folder, self._picked_found = folder, found
            self._picked_files = []
        else:
            paths = filedialog.askopenfilenames(
                title="选择要翻译的 CHM（可多选）",
                filetypes=[("CHM 文件", "*.chm"), ("所有文件", "*.*")],
            )
            paths = [p for p in paths if p.lower().endswith(".chm")]
            if not paths:
                return
            self._picked_files = list(paths)
            self._picked_folder, self._picked_found = "", []
        self._refresh_pick_list()
        self.log("已选择：" + self.pick_info_var.get())

    def _browse_glossary(self):
        """弹出文件选择框选取术语表，仅回填输入框；不在此处解析内容。"""
        path = filedialog.askopenfilename(
            title="选择术语表",
            filetypes=[("术语表", "*.csv *.txt *.tsv"), ("所有文件", "*.*")],
        )
        if path:
            self.glossary_var.set(path)

    def _browse_compiler(self):
        """选取 CHM 编译器（hhc.exe / chmcmd）；只回填路径，检测交给 _detect_tools。"""
        path = filedialog.askopenfilename(
            title="选择编译器（hhc.exe 或 chmcmd）",
            filetypes=[("可执行文件", "*.exe chmcmd*"), ("所有文件", "*.*")],
        )
        if path:
            self.compiler_var.set(path)

    def _open_output(self):
        """在系统文件管理器中打开最近一次成功的输出目录。"""
        if not self.last_output:
            return
        folder = os.path.dirname(self.last_output)
        if os.path.isdir(folder):
            if os.name == "nt":
                os.startfile(folder)  # noqa: S606
            else:
                import subprocess

                subprocess.Popen(["xdg-open", folder])

    # ------------------------------------------------------------ 后台任务

    def _detect_tools(self):
        """后台探测解包工具与编译器；探测结果以 tools 事件回主线程填状态栏。

        必须在线程中做：查找可执行文件可能较慢，放主线程会卡住事件循环。
        """
        kind, tool = chm_ops.detect_extractor()
        comp_kind, compiler = chm_ops.find_compiler(self.settings.get("compiler_path", ""))
        parts = []
        if tool:
            parts.append(f"解包工具：{'7-Zip' if kind == '7z' else 'hh.exe'}（{tool}）")
        else:
            parts.append("解包工具：未找到（请安装 7-Zip）")
        if compiler:
            parts.append(f"CHM 编译器：{os.path.basename(compiler)}")
        else:
            parts.append("CHM 编译器：未找到（翻译完成后将保留源目录，可稍后手动打包）")
        native_ok, _native_detail = chm_ops.native_search_status()
        parts.append(f"原生全文搜索：{'可用' if native_ok else '不可用（将回退嵌入搜索页）'}")
        self.events.put(("tools", "    |    ".join(parts)))

    def _fetch_models(self, manual=False):
        """从 Ollama /api/tags 拉取本机模型列表填充下拉框；失败时静默（服务可能未启动）。

        异步设计：网络请求放在独立线程，避免阻塞 Tk 主循环；结果通过 events 队列
        回主线程更新控件（跨线程直接改 Tk 控件不安全）。manual=True 表示用户点击
        「刷新列表」，失败时需要提示，因此异常只在该模式下入队。
        """
        url = self.ollama_url_var.get().strip() or "http://localhost:11434"

        def work():
            try:
                data = http_json(url.rstrip("/") + "/api/tags", timeout=8, retries=1)
                names = [
                    m.get("name", "") for m in (data.get("models") or []) if m.get("name")
                ]
                self.events.put(("models", names))
            except Exception as e:
                if manual:
                    self.events.put(("models_fail", str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _test_engine(self):
        """保存配置后在后台实际发起一次连接测试，结果经 test_ok/test_fail 事件回传。

        testing 标志防止连点造成并发测试；测试成功后再拉一次模型列表，
        让用户顺势完成模型选择。
        """
        if self.testing:
            return
        self._save_from_ui()
        self.testing = True
        self.log("正在测试引擎连接……")

        def work():
            try:
                engine = create_engine(self.settings, None)
                msg = engine.test_connection()
                self.events.put(("test_ok", msg))
            except Exception as e:
                self.events.put(("test_fail", str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _start(self):
        """入口分发：按来源模式交给文件/文件夹两条任务构建路径。"""
        if self.worker and self.worker.is_alive():
            return
        if self.source_mode_var.get() == "folder":
            self._start_folder_jobs()
        else:
            self._start_file_jobs()

    def _cancel(self):
        """置位取消标志；pipeline 在批次间隙轮询该标志，实现协作式取消。"""
        self.cancel.set()
        self.status_var.set("正在取消……")
        self.log("已请求取消，等待当前批次结束……")

    def _start_file_jobs(self):
        """文件模式：每本输出 <原名>_<语言代码>.chm 到各自所在目录。

        输出与源同目录、加语言后缀：同一本 CHM 可按不同语言重复翻译而不互相
        覆盖，且产出天然贴近源文件，便于单独取用。root 传空串，因为输出分散。
        """
        if not self._picked_files:
            messagebox.showwarning("提示", "请先选择 CHM 文件。")
            return
        missing = [p for p in self._picked_files if not os.path.isfile(p)]
        if missing:
            messagebox.showwarning("提示", "以下文件已不存在：\n" + "\n".join(missing))
            return
        if not self._preflight():
            return
        code = code_from_label(self.lang_var.get())
        jobs = [
            (p, os.path.join(os.path.dirname(p), f"{os.path.splitext(os.path.basename(p))[0]}_{code}.chm"), os.path.basename(p))
            for p in self._picked_files
        ]
        self._run_jobs(jobs, root="")

    def _start_folder_jobs(self):
        """文件夹模式：镜像目录结构、保留原文件名，维持 CHM 互链。

        输出到源目录旁的 <文件夹名>_翻译输出，用 relpath 镜像原结构：CHM 之间的
        相对链接依赖原有路径关系，镜像结构能让互链继续指向翻译后的版本。
        输出目录刻意放在源目录之外（同级），配合 _pick_source 扫描时过滤带
        后缀的目录，双重保证产物不会被下次运行再次选中。root 传给
        _run_jobs 供结束汇总展示。
        """
        if not (self._picked_folder and self._picked_found):
            messagebox.showwarning("提示", "请先选择文件夹。")
            return
        folder = self._picked_folder
        base = os.path.basename(folder.rstrip("\\/"))
        parent = os.path.dirname(os.path.abspath(folder.rstrip("\\/")))
        out_root = os.path.join(parent, base + "_翻译输出")
        if not messagebox.askyesno(
            "文件夹翻译",
            f"共 {len(self._picked_found)} 本 CHM（含子文件夹）。\n\n"
            f"输出到镜像目录：\n{out_root}\n\n"
            "保持原目录结构与文件名（CHM 之间的相互链接仍指向翻译后的版本）。\n\n开始翻译？",
        ):
            return
        if not self._preflight():
            return
        jobs = [
            (p, os.path.join(out_root, os.path.relpath(p, folder)), os.path.relpath(p, folder))
            for p in self._picked_found
        ]
        self._run_jobs(jobs, root=out_root)

    def _preflight(self):
        """开始前的公共校验；返回是否可开始。

        先回写并落盘设置：后续 worker 线程直接读 self.settings，必须保证它是
        最新快照，否则后台线程会拿着旧配置跑。
        """
        self._save_from_ui()
        self.settings.save()
        if self.settings["engine"] == "openai" and not self.settings["openai"]["api_key"]:
            messagebox.showwarning("提示", "在线引擎需要填写 API Key。")
            return False
        if self.settings.get("search_mode") == "native":
            ok, detail = chm_ops.native_search_status()
            comp_kind, _compiler = chm_ops.find_compiler(
                self.settings.get("compiler_path", "")
            )
            reason = ""
            if not ok:
                reason = detail
            elif comp_kind != "hhc":
                reason = "原生全文搜索需要 Windows 的 hhc.exe 编译器（当前编译器不可用或不是 hhc）。"
            if reason and not messagebox.askyesno(
                "原生搜索不可用",
                f"{reason}\n\n本次将自动回退为嵌入搜索页（search.html），是否继续？",
            ):
                return False
        return True

    def _run_jobs(self, jobs, root):
        """依次执行 [(源CHM, 输出CHM, 显示名)]，结束汇总。

        线程模型：_run_jobs 本身跑在主线程，只做状态初始化（清日志、禁用按钮、
        启动工具检测），随后新建唯一一个 worker 线程串行处理全部任务；所有 UI
        更新都通过 _post_log/_post_progress 入队，由 _poll_events 在主线程消费。
        取消机制：cancel 标志在每本开始前检查，pipeline 内部也持有同一标志，
        因此「批次间隙」即可中断，无需强杀线程。
        """
        self.cancel.clear()  # 新一轮任务必须重置标志，否则上次取消会立刻生效
        self._set_running(True)
        self._log_clear()
        model = (
            self.settings["ollama"]["model"]
            if self.settings["engine"] == "ollama"
            else self.settings["openai"]["model"]
        )
        self.log(f"任务：{len(jobs)} 本 CHM，模型 {model}")
        merges = group_search_merges([out for _src, out, _label in jobs])
        if self.settings.get("search_mode") == "native":
            out_dirs = {
                os.path.normcase(os.path.dirname(os.path.abspath(out)))
                for _src, out, _label in jobs
            }
            if len(out_dirs) > 1:
                self.log(
                    "提示：原生全文搜索的联合搜索仅在同一输出目录内生效，"
                    "不同目录的 CHM 各自独立可搜，不会跨目录合并。"
                )
        if root:
            self.log(f"输出根目录：{root}")
        threading.Thread(target=self._detect_tools, daemon=True).start()

        def work():
            results = []
            for idx, (src, out, label) in enumerate(jobs):
                if self.cancel.is_set():  # 每本开始前检查：批次粒度取消
                    break
                self._post_log(f"\n===== [{idx + 1}/{len(jobs)}] {label} =====")
                try:
                    # 每本重建 Pipeline，把日志/进度回调与取消标志注入流水线
                    pipe = Pipeline(
                        self.settings, self._post_log, self._post_progress, self.cancel
                    )
                    stem = os.path.splitext(os.path.basename(src))[0]
                    stats = pipe.run(
                        src, out, stem, merge_files=merges.get(out)
                    )
                    results.append({"file": label, "output": out, "stats": stats, "error": None})
                except Cancelled:
                    # pipeline 感知到取消标志主动抛出；记为「已取消」并终止后续
                    results.append({"file": label, "output": out, "stats": None, "error": "已取消"})
                    break
                except Exception as e:
                    # 单本失败不中断整批：记录后继续下一本，最后统一汇总
                    results.append({"file": label, "output": out, "stats": None, "error": str(e)})
                    self._post_log(f"[失败] {label}：{e}")
            self.events.put(("batch_done", {"results": results, "root": root}))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    # ------------------------------------------------------------ 事件循环

    def _post_log(self, msg):
        """worker 线程安全地投递日志：只入队，更新控件交给 _poll_events。"""
        self.events.put(("log", msg))

    def _post_progress(self, done, total, label):
        """worker 线程安全地投递进度：done/total 为批次级计数，label 为当前显示名。"""
        self.events.put(("progress", (done, total, label)))

    def _poll_events(self):
        """每 100ms 排空事件队列并按 kind 分发；Tk 主循环的唯一消费者。

        分发逻辑：log/progress/tools 直接刷控件；test_ok/test_fail 收尾连接测试、
        成功后顺带刷新模型列表；models/models_fail 更新模型下拉框；batch_done
        汇总三态（打包成功/已翻译未打包/失败）并按取消与否弹窗。
        用 while get_nowait 一次性取空队列，避免事件积压造成界面滞后。
        """
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "progress":
                    done, total, label = payload
                    self.progress["maximum"] = max(total, 1)
                    self.progress["value"] = done
                    self.status_var.set(f"{done}/{total}  {label}")
                elif kind == "tools":
                    self.tools_var.set(payload)
                elif kind == "test_ok":
                    self.testing = False  # 解除防连点锁
                    self.log("连接测试成功：" + payload)
                    messagebox.showinfo("连接测试", payload)
                    self._fetch_models(False)  # 服务已确认可达，顺带刷新模型列表
                elif kind == "test_fail":
                    self.testing = False
                    self.log("连接测试失败：" + payload)
                    messagebox.showerror("连接测试失败", payload)
                elif kind == "models":
                    self.ollama_model_combo.configure(values=payload)
                    if not self.ollama_model_var.get().strip() and payload:
                        # 当前未选模型时才自动选第一个，避免覆盖用户已手动选择的模型
                        self.ollama_model_var.set(payload[0])
                    self.log(f"Ollama 模型列表已更新（{len(payload)} 个）。")
                elif kind == "models_fail":
                    self.log("获取 Ollama 模型列表失败：" + payload)
                elif kind == "batch_done":
                    self._set_running(False)  # 先恢复控件可用，再弹出汇总
                    self.progress["value"] = self.progress["maximum"]  # 拉满进度条，给用户「做完」的直观反馈
                    results = payload.get("results") or []
                    root = payload.get("root") or ""
                    compiled = []   # 翻译并打包成功
                    retained = []   # 翻译完成但未打包（无编译器）
                    failed = []     # 失败或被取消
                    for r in results:
                        stats = r.get("stats")
                        if stats and stats.get("compiled"):
                            compiled.append(r)
                        elif stats:
                            retained.append(r)
                        else:
                            failed.append(r)
                    done_ok = compiled + retained
                    if done_ok:
                        self.last_output = done_ok[-1]["output"]
                        self.open_btn.configure(state="normal")
                    lines = [f"共 {len(results)} 本：打包成功 {len(compiled)} 本"]
                    if retained:
                        lines.append(f"已翻译未打包 {len(retained)} 本")
                    if failed:
                        lines.append(f"失败 {len(failed)} 本")
                    for r in failed:
                        lines.append(f"  - {r['file']}：{r['error']}")
                    notes = sorted(
                        {
                            r["stats"].get("compile_note")
                            for r in compiled
                            if r["stats"].get("compile_note")
                        }
                    )
                    for note in notes:
                        lines.append(f"\n提示：{note}")
                    search_notes = sorted(
                        {
                            r["stats"].get("search_note")
                            for r in compiled + retained
                            if r["stats"].get("search_note")
                        }
                    )
                    for note in search_notes:
                        lines.append(f"\n搜索：{note}")
                    if root:
                        lines.append(f"\n输出目录：{root}")
                    summary = "\n".join(lines)
                    self.log("任务结束。" + summary.replace("\n", "；"))
                    if self.cancel.is_set():
                        self.status_var.set("已取消")
                        messagebox.showwarning("任务已取消", summary)
                    elif failed:
                        self.status_var.set("完成（有失败）")
                        messagebox.showwarning("翻译完成（有失败）", summary)
                    else:
                        self.status_var.set("完成")
                        messagebox.showinfo("翻译完成", summary)
        except queue.Empty:
            pass
        self._poll_id = self.after(100, self._poll_events)

    def _set_running(self, running):
        """任务进行中的批量开关：禁用来源/设置类控件，只留「取消」可用。"""
        state = "disabled" if running else "normal"
        self.start_btn.configure(state=state)
        self.pick_btn.configure(state=state)
        self.refresh_btn.configure(state=state)
        self.mode_files_rb.configure(state=state)
        self.mode_folder_rb.configure(state=state)
        self.cancel_btn.configure(state="normal" if running else "disabled")
        self.lang_combo.configure(state="disabled" if running else "readonly")

    # ------------------------------------------------------------ 杂项

    def log(self, msg):
        """向只读日志区追加一行；先解锁 Text 写入再锁回，保证日志只读。"""
        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg.rstrip() + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _log_clear(self):
        """清空日志区并重置进度条；每批任务开始前调用，让界面反映新任务。"""
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.progress["value"] = 0

    def _on_close(self):
        """退出清理：任务中需确认 → 保存设置 → 取消轮询定时器 → 销毁窗口。

        逐步 try/except 包裹：保存设置或取消定时器失败都不应阻塞退出；
        worker 是 daemon 线程，进程退出即随之结束，无需显式 join。
        """
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("退出", "翻译仍在进行，确定退出吗？"):
                return  # 用户取消退出，保持窗口继续跑
        try:
            self._save_from_ui()
            self.settings.save()
        except Exception:
            pass  # 配置保存失败不阻止退出
        try:
            self.after_cancel(self._poll_id)  # 撤销 100ms 轮询，否则销毁后仍会回调报错
        except Exception:
            pass
        self.destroy()


def main():
    """创建主窗口并进入 Tk 主循环。"""
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
