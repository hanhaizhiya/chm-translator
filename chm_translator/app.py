"""Tkinter 图形界面。

线程模型：Tk 主线程只负责绘制与事件分发；耗时操作（工具检测、模型列表拉取、
翻译与打包）都在 daemon 线程中执行，结果经 self.events 队列回传（log / progress /
tools / test / models / batch_done 等事件），由 _poll_events 定时取回并在主线程
更新界面。所有 Tk 控件只被主线程触碰。
"""

from __future__ import annotations

import copy
import os
import queue
import sys
import threading
import traceback
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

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

# 应用图标：64x64 蓝底白字「译」（PNG 以 base64 内嵌，避免额外资源文件）
APP_ICON_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAFf0lEQVR4nO1bfWwTZRj/3fXj2m7tZhngcHFjIkYCczBZ"
    "NBqjAltgRokYg0RE0CwCDkjEBFAxSkhYxGEkfLg5gi4SdYJETEaMMxsIQsQlrpPhtoQZrBFpXT/X9dq7849KV3r92H2s"
    "t7X9Jf2j975973l+7+99nud9r0dAAO5+6QYnpL9S6G+eSoy1b9KOk8XpeEhGBpmocbI7DyT3ISY76eB4LMRSA08B6eo8"
    "ENs3MlmHdEO0jwljQCYgTEAmzP5NRPpKRl/IFNz0ObsElDZAaRCZKP9IZLwCsgQobYDSkI2AdVV6NNQaoZpklKqlDpCj"
    "I7BnbS6qKygAQJABth1xg40KrW+szMGaxXqpt+Oh/y8GNTuHRP9eEgHF01Ro3GTCzNtV4WvLH6RABzi8+alHytApgyTB"
    "DnlYEDE21M8+osPWFTlShk4ZJBHgGubwyn4XPD5+KVG7VI91VfJLPhqcxCpGlkLo0TItDteZQEapgeOArR+7ceqiHyQB"
    "EARgoAisXhQix2QgYBkMYsMBF2xONu74lfdo8OF6E/IMt96AYYHNh134rosWbbssMbujm0bDCS/v+i8DAVz8PQAAYDnA"
    "aCDQtus2bFlugOl/Z+aVqPHF9nzMmqEGw4L3efohHZq35PGc5zhg+1G3JOcBGdNgY5sPpy76AYSMazrtw+r3nPjHMTqz"
    "Dg+H+lYvT7YzzCS+3JGHtVX6sIoKzST2rzdi95pcqFXg4d1jHpw875dst6x7AZ2WwKFXTWhp9+GHX+PPzOpFerz1XOwg"
    "2X01iE4LjZer9dBT/AhLBzm885kXrWdHZLFZsc3QMw/rsOuFXEGFk9XOou6QCz2DQdnskFwIicVXP47g7yEGBzeaoNMm"
    "f47xc18AGw+64PDIO1+iFfD84zrsXJUbt/2Dk8M4+O1wzLa5JWpUV1CoXqBFyfQYCzwGOA6w2hlcucag91oQg9cZ2Fws"
    "bE4WNhcHh5cVlRLHXQEGisC8EjXKZoY+8+/SYFq+8NhLEEBRgQpFBSosnq/ltT/x9hD6rIzgccedgIWzNWjabBpzf44L"
    "pUwhseGn3oAo54EUENBpofHNBT+efIBK2M/p5XDi3AiOdYzA4+OwrJLC0vu1KC/VxEyDkfjke59o+0QT8KeNRUd3KNVN"
    "yycx5874Q9W3erFkgRb6qGBnc7E4Y6HRdonGucs0ghGT2NLuQ0u7DwaKwMLZGlTMUmNOsRpzi9UwG0flYbWP2iEGogno"
    "6KbDN66ppLCv1hi37w0ni5b2ESyZr0XPH0F0Xw3iwpUA+qzBcOAyUAQufzSF99t7a23otNDotIw6OcVIoni6CiXTVbjh"
    "YHlbbyFIWRrce9yLvcf55bIY2N0s7G4WXQMByWOltA7obSwQfGLU21iQsL1rIICVe5yibZpkB1jyI0uA0gYojZTGgAV1"
    "9rh/SjJQBM43mHnXK+rsYOKflUjKAEAKCCgvVaPQrELbJT98fuHWDvu5hARIxbgugcfKtDj6Wh4KzRN3pY2bApYtpLDp"
    "KQNIIvTsoHVHPu4rFX67ZGkQCJXCuz8XV2OMGwGz7xgt4KfmTVwFpMSyGRN4CchimcmQ+EQnL2fiEiDLEigv1cRtO/sb"
    "jW1HPHD7ON5zg0iITYMAEGDE50LJBBQVqFBTyT+hYVhg39deNJ32SXp6M+HToNXO4GzPrbuyf90sXnzficY2ac6nApIJ"
    "4Djg9WY3Bq+HTjP6rAxW7HaGnwhNdMgSnTw+DhsOuHDGQmNVvQNWm7jzOSWQ/ZeY0gYojSwBShugNEghLxilG/qbpxJZ"
    "BShtgFK4qXwy8ksmIqyATCIh0teMWwLRE00makw3jOm9wXQlIZ5fCZ1Nl31CoklN65enx6JmQXKfLGQIWcb/ATrNA4Kz"
    "n5stAAAAAElFTkSuQmCC"
)

# 浅色专业工具主题：中性灰底 + 白色控件表面 + 单一蓝色强调。
# 所有视觉色值集中在这里，后续调整配色只改这一处。
COLORS = {
    "bg": "#F4F6FA",           # 窗口背景
    "surface": "#FFFFFF",      # 输入框 / 列表 / 日志等控件表面
    "panel": "#FAFBFD",        # 日志等弱化面板的底色
    "hover": "#EFF4FE",        # 次级按钮悬停底色
    "border": "#DCE3ED",       # 分隔线与面板边框
    "border_strong": "#C5D0DE",  # 输入框、次级按钮边框
    "text": "#0F1B2D",         # 主文字
    "log_text": "#56657A",     # 弱化后的日志正文
    "muted": "#5B6B82",        # 次要文字（字段标签、提示）
    "faint": "#8A98AB",        # 更弱的辅助文字
    "accent": "#2563EB",       # 强调蓝：主按钮、选中态
    "accent_hover": "#1D4ED8",
    "accent_pressed": "#1E40AF",
    "accent_soft": "#E8F0FE",  # 选中项浅蓝底
    "disabled_bg": "#E9EEF5",
    "disabled_fg": "#9AA7B8",
    "success": "#0E9F6E",
    "error": "#DC2626",
    "trough": "#E2E8F0",
}


def _ui_font_family(root):
    """挑选本机可用的中文界面字体，避免 Tk 默认字体在不同平台观感不一。"""
    try:
        families = set(tkfont.families(root))
    except Exception:
        return "TkDefaultFont"
    for name in (
        "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC",
        "Noto Sans CJK SC", "WenQuanYi Micro Hei", "Segoe UI",
    ):
        if name in families:
            return name
    return "TkDefaultFont"


def apply_theme(root):
    """应用 clam 主题与统一样式，返回界面字体名。

    选用 clam 而非 Windows 原生 vista 主题：vista 主题的颜色与边框由系统固定，
    无法统一背景、边框和强调色；clam 的主题元素可配置，才能做出一致的视觉语言。
    """
    c = COLORS
    family = _ui_font_family(root)
    root.configure(background=c["bg"])

    style = ttk.Style(root)
    style.theme_use("clam")

    base = (family, 9)
    small = (family, 8)

    style.configure(
        ".",
        background=c["bg"], foreground=c["text"], font=base,
        bordercolor=c["border_strong"], lightcolor=c["bg"], darkcolor=c["bg"],
        troughcolor=c["trough"], focuscolor=c["accent"],
        selectbackground=c["accent_soft"], selectforeground=c["text"],
        fieldbackground=c["surface"],
    )
    style.configure("TFrame", background=c["bg"])
    style.configure("TLabel", background=c["bg"], foreground=c["text"])
    style.configure("SectionTitle.TLabel", background=c["bg"], foreground=c["text"], font=(family, 10, "bold"))
    style.configure("Field.TLabel", background=c["bg"], foreground=c["muted"])
    style.configure("Muted.TLabel", background=c["bg"], foreground=c["muted"])
    style.configure("Faint.TLabel", background=c["bg"], foreground=c["faint"], font=small)
    # 状态文字用次要文字色（与页脚 muted 同色系）：强调蓝会让人误以为可点击
    style.configure("Status.TLabel", background=c["bg"], foreground=c["muted"], font=(family, 9, "bold"))
    style.configure("Footer.TLabel", background=c["bg"], foreground=c["muted"], font=small)

    # 次级按钮：白底细边框；悬停浅蓝、按下浅蓝加深
    style.configure(
        "TButton",
        background=c["surface"], foreground=c["text"],
        bordercolor=c["border_strong"], lightcolor=c["surface"], darkcolor=c["surface"],
        relief="solid", borderwidth=1, padding=(12, 7), font=base, anchor="center",
    )
    style.map(
        "TButton",
        background=[("disabled", c["disabled_bg"]), ("pressed", c["accent_soft"]), ("active", c["hover"])],
        foreground=[("disabled", c["disabled_fg"])],
        bordercolor=[("disabled", c["border"]), ("focus", c["accent"]), ("active", c["accent"])],
        lightcolor=[("disabled", c["disabled_bg"]), ("pressed", c["accent_soft"]), ("active", c["hover"])],
        darkcolor=[("disabled", c["disabled_bg"]), ("pressed", c["accent_soft"]), ("active", c["hover"])],
    )

    # 主按钮：实心强调蓝 + 白色粗体字
    style.configure(
        "Accent.TButton",
        background=c["accent"], foreground="#FFFFFF",
        bordercolor=c["accent"], lightcolor=c["accent"], darkcolor=c["accent"],
        relief="solid", borderwidth=1, padding=(20, 7), font=(family, 10, "bold"),
    )
    style.map(
        "Accent.TButton",
        background=[("disabled", c["disabled_bg"]), ("pressed", c["accent_pressed"]), ("active", c["accent_hover"])],
        foreground=[("disabled", c["disabled_fg"])],
        bordercolor=[("disabled", c["border"]), ("pressed", c["accent_pressed"]), ("active", c["accent_hover"])],
        lightcolor=[("disabled", c["disabled_bg"]), ("pressed", c["accent_pressed"]), ("active", c["accent_hover"])],
        darkcolor=[("disabled", c["disabled_bg"]), ("pressed", c["accent_pressed"]), ("active", c["accent_hover"])],
    )

    # 输入控件：白底细边框，聚焦时边框变强调蓝
    field = dict(
        fieldbackground=c["surface"], foreground=c["text"],
        bordercolor=c["border_strong"], lightcolor=c["surface"], darkcolor=c["surface"],
        relief="solid", borderwidth=1,
        selectbackground=c["accent_soft"], selectforeground=c["text"],
    )
    style.configure("TEntry", padding=(8, 5), insertcolor=c["text"], **field)
    style.map(
        "TEntry",
        bordercolor=[("focus", c["accent"])],
        fieldbackground=[("disabled", c["disabled_bg"]), ("readonly", c["surface"])],
        foreground=[("disabled", c["disabled_fg"])],
    )
    style.configure(
        "TCombobox", padding=(8, 5), arrowcolor=c["muted"],
        background=c["surface"], **field,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", c["surface"]), ("disabled", c["disabled_bg"])],
        selectbackground=[("readonly", c["surface"])], selectforeground=[("readonly", c["text"])],
        bordercolor=[("focus", c["accent"])],
        foreground=[("disabled", c["disabled_fg"])],
        arrowcolor=[("disabled", c["disabled_fg"])],
    )
    style.configure("TSpinbox", padding=(6, 6), arrowcolor=c["muted"], **field)
    style.map(
        "TSpinbox",
        bordercolor=[("focus", c["accent"])],
        fieldbackground=[("disabled", c["disabled_bg"])],
        foreground=[("disabled", c["disabled_fg"])],
    )

    # 分段单选：选中 = 浅蓝底 + 蓝字 + 蓝边
    style.configure(
        "Seg.Toolbutton",
        background=c["surface"], foreground=c["text"],
        bordercolor=c["border_strong"], lightcolor=c["surface"], darkcolor=c["surface"],
        relief="solid", borderwidth=1, padding=(14, 7), font=base, anchor="center",
    )
    style.map(
        "Seg.Toolbutton",
        background=[("disabled", c["disabled_bg"]), ("selected", c["accent_soft"]), ("active", c["hover"])],
        foreground=[("disabled", c["disabled_fg"]), ("selected", c["accent"])],
        bordercolor=[("disabled", c["border"]), ("selected", c["accent"])],
        lightcolor=[("disabled", c["disabled_bg"]), ("selected", c["accent_soft"]), ("active", c["hover"])],
        darkcolor=[("disabled", c["disabled_bg"]), ("selected", c["accent_soft"]), ("active", c["hover"])],
    )

    # 切换选项（复选框）：用工具按钮外观；选中用实心强调蓝 + 白字，
    # 与单选分段（浅蓝底 + 蓝字）区分开，避免单选组和多选开关看起来一模一样
    style.configure(
        "Chip.Toolbutton",
        background=c["surface"], foreground=c["muted"],
        bordercolor=c["border_strong"], lightcolor=c["surface"], darkcolor=c["surface"],
        relief="solid", borderwidth=1, padding=(11, 5), font=base, anchor="center",
    )
    style.map(
        "Chip.Toolbutton",
        background=[("disabled", c["disabled_bg"]), ("selected", c["accent"]), ("active", c["hover"])],
        foreground=[("disabled", c["disabled_fg"]), ("selected", c["surface"])],
        bordercolor=[("disabled", c["border"]), ("selected", c["accent"])],
        lightcolor=[("disabled", c["disabled_bg"]), ("selected", c["accent"]), ("active", c["hover"])],
        darkcolor=[("disabled", c["disabled_bg"]), ("selected", c["accent"]), ("active", c["hover"])],
    )

    # 搜索模式行专用：内边距略窄，配合 fill/expand 让该行右缘与上方「浏览…」按钮列对齐
    style.configure(
        "SegNarrow.Toolbutton",
        background=c["surface"], foreground=c["text"],
        bordercolor=c["border_strong"], lightcolor=c["surface"], darkcolor=c["surface"],
        relief="solid", borderwidth=1, padding=(8, 7), font=base, anchor="center",
    )
    style.map(
        "SegNarrow.Toolbutton",
        background=[("disabled", c["disabled_bg"]), ("selected", c["accent_soft"]), ("active", c["hover"])],
        foreground=[("disabled", c["disabled_fg"]), ("selected", c["accent"])],
        bordercolor=[("disabled", c["border"]), ("selected", c["accent"])],
        lightcolor=[("disabled", c["disabled_bg"]), ("selected", c["accent_soft"]), ("active", c["hover"])],
        darkcolor=[("disabled", c["disabled_bg"]), ("selected", c["accent_soft"]), ("active", c["hover"])],
    )

    style.configure("Horizontal.TProgressbar", troughcolor=c["trough"], background=c["accent"],
                    bordercolor=c["trough"], lightcolor=c["accent"], darkcolor=c["accent"], thickness=8)
    style.configure("TScrollbar", background="#C4CFDE", troughcolor=c["bg"],
                    bordercolor=c["bg"], arrowcolor=c["muted"], relief="flat", arrowsize=12)
    style.map("TScrollbar", background=[("active", "#A9B8CC")])

    # 下拉弹出列表（Tk 内部用 Listbox 实现，只能通过 option 数据库控制）
    root.option_add("*TCombobox*Listbox.background", c["surface"])
    root.option_add("*TCombobox*Listbox.foreground", c["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", c["accent_soft"])
    root.option_add("*TCombobox*Listbox.selectForeground", c["text"])
    root.option_add("*TCombobox*Listbox.font", base)
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    return family


def _clamp_window_size(screen_w, screen_h, content_w, pad_x):
    """按屏幕可用区夹取窗口宽高与最小高度，返回 (win_w, win_h, min_h)。

    可用区估算：宽度留 40px 给窗口边框，高度留 100px 给标题栏 + 任务栏 + 余量
    （winfo_screenheight 含任务栏）。硬下限 560x480 保证极小屏下窗口仍可用。
    min_h 不降到经验值 850 以下，避免设置区被裁切；屏幕更小时才让步。
    """
    avail_w = max(screen_w - 40, 560)
    avail_h = max(screen_h - 100, 480)
    win_w = min(content_w + pad_x * 2, avail_w)
    win_h = min(920, avail_h)
    min_h = min(850, avail_h)
    return win_w, win_h, min_h


def _should_follow_log(is_mapped, last_frac):
    """日志是否应自动滚到末尾：未映射（折叠/最小化）时视为跟随；否则只在真正触底(1.0)时跟随。

    阈值不再用 0.999：超长日志下末行占比可能小于千分之一，0.999 会把「未到底」
    误判为到底，反而在用户上翻时把视图拉回末尾。
    """
    return (not is_mapped) or last_frac >= 1.0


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
        # 窗口尺寸在 _build_ui 末尾按内容实际宽度设定：宽度随术语表行宽收紧，
        # 避免右侧留出大片空白；下限高度保证设置区不被裁切、日志区仍留出数行
        self._font_family = apply_theme(self)  # 先套主题与样式，再构建控件
        try:
            self._icon = tk.PhotoImage(data=APP_ICON_PNG)
            self.iconphoto(True, self._icon)  # 需保留引用，否则图片被回收后图标变空白
        except tk.TclError:
            pass  # 图标加载失败不影响主界面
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
        self._list_drag = None            # 文件列表高度拖拽状态（按下时记录起点）
        self._log_visible = True         # 运行日志默认展开，点击底部箭头可收起
        self._log_height = 120           # 日志默认展开高度（较小，给文件列表多留几行；可拖分隔条调高并记忆）
        self._fitting = False            # 列表自动填充/分隔条整理时的重入保护

        self._build_ui()
        self._load_to_ui()
        self._toggle_engine()
        self.after_idle(self._sync_paned_initial)  # 首次显示后把分隔条放到合适位置
        self.protocol("WM_DELETE_WINDOW", self._on_close)   # 拦截关闭按钮：先走统一清理再销毁
        self._poll_id = self.after(100, self._poll_events)  # 轮询定时器句柄，退出时用 after_cancel 撤销
        threading.Thread(target=self._detect_tools, daemon=True).start()  # 工具检测走后台，避免启动卡顿
        self._fetch_models(False)  # 启动即拉取模型列表（失败静默：服务可能还没起来）

    # ------------------------------------------------------------ UI 构建

    def _build_ui(self):
        """自上而下构建界面：来源 → 引擎 → 高级选项 → 操作 → 日志 → 工具状态。

        视觉约定（由 apply_theme 统一提供）：窗口浅灰底，输入框/按钮/列表框为
        白色表面，分组之间用细分隔线隔开；主操作「开始翻译」使用唯一强调色。
        日志区占据可拉伸的剩余高度（row weight=1），窗口放大时优先扩展日志。
        """
        c = COLORS
        family = self._font_family
        pad_x = 18

        root = ttk.Frame(self, padding=(pad_x, 12, pad_x, 10))
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)

        # 上方设置区与下方日志区用 PanedWindow 分隔：拖动中间分隔条即可调节日志高度。
        # 选经典 tk.PanedWindow 而非 ttk 版本：clam 主题的 ttk 分隔条只有几个小点，
        # 经典版本能直接画出一条清晰的分隔带并指定拖动光标。
        self.paned = tk.PanedWindow(
            root, orient="vertical", bg=c["border"], sashwidth=6,
            sashrelief="flat", sashpad=0, bd=0,
            sashcursor="sb_v_double_arrow", opaqueresize=True,
        )
        # 窗口初始宽度贴合内容；用户拉宽/最大化时内容随之横向伸展（自适应全屏）
        self.paned.grid(row=0, column=0, sticky="nsew")
        top = ttk.Frame(self.paned)
        bottom = ttk.Frame(self.paned)
        # 日志区默认展开：启动时上下两个窗格都加入布局，由 _sync_paned_initial 分配高度；
        # 点击底部「▼ 运行日志」箭头可收起日志，让设置区独占高度、文件列表自动拉高。
        self.paned.add(top, stretch="never", minsize=100)
        self.paned.add(bottom, minsize=90, stretch="always")
        self.paned.bind("<Configure>", self._on_paned_configure)
        top.columnconfigure(0, weight=1)
        bottom.columnconfigure(0, weight=1)
        bottom.rowconfigure(0, weight=1)
        self._top_pane = top
        self._bottom_pane = bottom

        # ---------- 翻译来源 ----------
        head = ttk.Frame(top)
        head.grid(row=0, column=0, sticky="ew")
        ttk.Label(head, text="翻译来源", style="SectionTitle.TLabel").pack(side="left")

        self.source_mode_var = tk.StringVar(value="files")
        mode_row = ttk.Frame(top)
        mode_row.grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.mode_files_rb = ttk.Radiobutton(
            mode_row, text="CHM 文件（可单选或多选）", value="files",
            variable=self.source_mode_var, command=self._on_source_mode,
            style="Seg.Toolbutton",
        )
        self.mode_files_rb.pack(side="left")
        self.mode_folder_rb = ttk.Radiobutton(
            mode_row, text="文件夹（递归子文件夹，保持 CHM 互链）", value="folder",
            variable=self.source_mode_var, command=self._on_source_mode,
            style="Seg.Toolbutton",
        )
        self.mode_folder_rb.pack(side="left", padx=(8, 0))

        pick_row = ttk.Frame(top)
        pick_row.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.pick_btn = ttk.Button(pick_row, text="选择文件…", command=self._pick_source)
        self.pick_btn.pack(side="left")
        self.pick_info_var = tk.StringVar(value="尚未选择")
        ttk.Label(pick_row, textvariable=self.pick_info_var, style="Muted.TLabel").pack(
            side="left", padx=(12, 0)
        )

        list_row = ttk.Frame(top)
        list_row.grid(row=3, column=0, sticky="ew", pady=(6, 0))
        list_row.columnconfigure(0, weight=1)
        self.pick_list = tk.Listbox(
            list_row, height=3, activestyle="none", exportselection=False,
            background=c["surface"], foreground=c["text"],
            selectbackground=c["accent_soft"], selectforeground=c["text"],
            highlightthickness=1, highlightbackground=c["border"],
            highlightcolor=c["accent"], relief="flat", bd=0,
            font=(family, 9),
        )
        self.pick_list.grid(row=0, column=0, sticky="ew")
        pick_scroll = ttk.Scrollbar(list_row, command=self.pick_list.yview)
        pick_scroll.grid(row=0, column=1, sticky="ns")
        self.pick_list.configure(yscrollcommand=pick_scroll.set)
        # Delete/BackSpace 删除选中项：运行中列表被禁用时由处理函数直接忽略
        self.pick_list.bind("<Delete>", self._on_pick_delete)
        self.pick_list.bind("<BackSpace>", self._on_pick_delete)
        # 列表底部可拖动手柄：上下拖动改变文件列表显示行数，日志区相应伸缩
        grip = tk.Frame(list_row, height=10, bg=c["bg"], cursor="sb_v_double_arrow")
        self._list_grip = grip
        grip.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        grip_line = tk.Frame(
            grip, width=36, height=3, bg=c["border_strong"], cursor="sb_v_double_arrow"
        )
        grip_line.place(relx=0.5, rely=0.5, anchor="center")
        for widget in (grip, grip_line):
            widget.bind("<ButtonPress-1>", self._on_list_grip_press)
            widget.bind("<B1-Motion>", self._on_list_grip_drag)

        # ---------- 翻译引擎 ----------
        eng_head = ttk.Frame(top)
        eng_head.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        ttk.Label(eng_head, text="翻译引擎", style="SectionTitle.TLabel").grid(row=0, column=0, sticky="w")

        self.engine_var = tk.StringVar(value="ollama")
        eng_modes = ttk.Frame(top)
        eng_modes.grid(row=6, column=0, sticky="w", pady=(8, 0))
        self.engine_ollama_rb = ttk.Radiobutton(
            eng_modes, text="本地 Ollama", value="ollama", variable=self.engine_var,
            command=self._toggle_engine, style="Seg.Toolbutton",
        )
        self.engine_ollama_rb.pack(side="left")
        self.engine_openai_rb = ttk.Radiobutton(
            eng_modes, text="在线 API（OpenAI 兼容）", value="openai", variable=self.engine_var,
            command=self._toggle_engine, style="Seg.Toolbutton",
        )
        self.engine_openai_rb.pack(side="left", padx=(8, 0))
        # 目标语言跟在引擎切换按钮同一行：此前放在标题行最右，最大化时会被推到
        # 窗口最右缘、离「翻译引擎」很远；标签保持在 combo 左侧
        ttk.Label(eng_modes, text="目标语言", style="Field.TLabel").pack(
            side="left", padx=(20, 8)
        )
        self.lang_var = tk.StringVar()
        self.lang_combo = ttk.Combobox(
            eng_modes, textvariable=self.lang_var, values=combo_labels(),
            state="readonly", width=22,
        )  # readonly：取值范围受代码控制，防止用户手输非法语言值
        self.lang_combo.pack(side="left")

        # 本地/在线两套连接配置同处一行区域：grid_remove 只是隐藏而非销毁，
        # 切换引擎时无需重建控件，已有输入内容也能保留
        self.ollama_frame = ttk.Frame(top)
        self.ollama_frame.grid(row=7, column=0, sticky="w", pady=(10, 0))
        self.glossary_var = tk.StringVar()
        self.ollama_url_var = tk.StringVar()
        self.ollama_model_var = tk.StringVar()
        ttk.Label(self.ollama_frame, text="服务地址", style="Field.TLabel", width=11, anchor="w").grid(
            row=0, column=0, sticky="w", padx=(0, 10)
        )
        # 输入框宽度与术语表输入框一致（width=56）；下拉框 width 计入箭头，取 54 得到同宽 412px
        self.ollama_url_entry = ttk.Entry(
            self.ollama_frame, textvariable=self.ollama_url_var, width=56
        )
        self.ollama_url_entry.grid(row=0, column=1, sticky="w")
        # 操作按钮列与术语表「浏览…」按钮列同起点同宽，右缘自然对齐
        self.ollama_test_btn = ttk.Button(
            self.ollama_frame, text="测试连接", command=self._test_engine
        )
        self.ollama_test_btn.grid(row=0, column=2, sticky="w", padx=(6, 0))
        ttk.Label(self.ollama_frame, text="模型", style="Field.TLabel", width=11, anchor="w").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=(6, 0)
        )
        self.ollama_model_combo = ttk.Combobox(
            self.ollama_frame, textvariable=self.ollama_model_var, width=54
        )
        self.ollama_model_combo.grid(row=1, column=1, sticky="w", pady=(6, 0))
        self.refresh_btn = ttk.Button(
            self.ollama_frame, text="刷新列表",
            command=lambda: self._fetch_models(True),
        )
        self.refresh_btn.grid(row=1, column=2, sticky="w", padx=(6, 0), pady=(6, 0))

        # 在线 API 用预设下拉 + 可编辑：预设覆盖常见模型，手输则支持任意兼容接口的自定义模型
        self.openai_frame = ttk.Frame(top)
        self.openai_frame.grid(row=7, column=0, sticky="w", pady=(10, 0))
        self.openai_url_var = tk.StringVar()
        self.openai_key_var = tk.StringVar()
        self.openai_model_var = tk.StringVar()
        ttk.Label(self.openai_frame, text="接口地址", style="Field.TLabel", width=11, anchor="w").grid(
            row=0, column=0, sticky="w", padx=(0, 10)
        )
        self.openai_url_entry = ttk.Entry(
            self.openai_frame, textvariable=self.openai_url_var, width=56
        )
        self.openai_url_entry.grid(row=0, column=1, sticky="w")
        ttk.Label(self.openai_frame, text="API Key", style="Field.TLabel", width=11, anchor="w").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=(6, 0)
        )
        self.openai_key_entry = ttk.Entry(
            self.openai_frame, textvariable=self.openai_key_var, show="*", width=56
        )
        self.openai_key_entry.grid(row=1, column=1, sticky="w", pady=(6, 0))
        ttk.Label(self.openai_frame, text="模型", style="Field.TLabel", width=11, anchor="w").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=(6, 0)
        )
        self.openai_model_combo = ttk.Combobox(
            self.openai_frame, textvariable=self.openai_model_var, values=OPENAI_MODEL_PRESETS,
            width=54,
        )
        self.openai_model_combo.grid(row=2, column=1, sticky="w", pady=(6, 0))
        self.openai_test_btn = ttk.Button(
            self.openai_frame, text="测试连接", command=self._test_engine
        )
        self.openai_test_btn.grid(row=0, column=2, sticky="w", padx=(6, 0))

        # ---------- 高级选项 ----------
        adv_head = ttk.Frame(top)
        adv_head.grid(row=9, column=0, sticky="ew", pady=(10, 0))
        ttk.Label(adv_head, text="高级选项", style="SectionTitle.TLabel").pack(side="left")

        adv = ttk.Frame(top)
        adv.grid(row=10, column=0, sticky="ew")
        # 输入框用适中固定宽度，不占满整行；路径过长时可在框内水平滚动
        ttk.Label(adv, text="术语表", style="Field.TLabel", width=11, anchor="w").grid(
            row=0, column=0, sticky="w", padx=(0, 10)
        )
        self.glossary_entry = ttk.Entry(adv, textvariable=self.glossary_var, width=56)
        self.glossary_entry.grid(row=0, column=1, sticky="w")
        self.glossary_browse_btn = ttk.Button(adv, text="浏览…", command=self._browse_glossary)
        self.glossary_browse_btn.grid(row=0, column=2, padx=(6, 0))

        opts = ttk.Frame(adv)
        opts.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.use_cache_var = tk.BooleanVar()
        self.translate_attrs_var = tk.BooleanVar()
        self.use_cache_chk = ttk.Checkbutton(
            opts, text="使用翻译缓存（重复翻译几乎零耗时）",
            variable=self.use_cache_var, style="Chip.Toolbutton",
        )
        self.use_cache_chk.pack(side="left")
        self.translate_attrs_chk = ttk.Checkbutton(
            opts, text="翻译 alt / title 等提示属性",
            variable=self.translate_attrs_var, style="Chip.Toolbutton",
        )
        self.translate_attrs_chk.pack(side="left", padx=(8, 0))
        ttk.Label(opts, text="每批字符数", style="Field.TLabel").pack(side="left", padx=(20, 8))
        self.batch_var = tk.StringVar()
        # width=8 给四位数字和上下箭头留出间距，避免箭头拥挤；右侧留少量空隙
        self.batch_spin = ttk.Spinbox(
            opts, from_=500, to=4000, increment=100, textvariable=self.batch_var, width=8
        )
        self.batch_spin.pack(side="left", padx=(2, 4))

        ttk.Label(adv, text="CHM 编译器", style="Field.TLabel", width=11, anchor="w").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=(8, 0)
        )
        self.compiler_var = tk.StringVar()
        self.compiler_entry = ttk.Entry(adv, textvariable=self.compiler_var, width=56)
        self.compiler_entry.grid(row=2, column=1, sticky="w", pady=(8, 0))
        self.compiler_browse_btn = ttk.Button(adv, text="浏览…", command=self._browse_compiler)
        self.compiler_browse_btn.grid(row=2, column=2, padx=(6, 0), pady=(8, 0))

        search_row = ttk.Frame(adv)
        # 跨满三列并 sticky=ew：两个分段按钮 fill/expand 撑到列尾，右缘与「浏览…」按钮列对齐
        search_row.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        ttk.Label(search_row, text="搜索模式", style="Field.TLabel", width=11, anchor="w").pack(side="left")
        self.search_mode_var = tk.StringVar(value="embedded")
        self.search_embedded_rb = ttk.Radiobutton(
            search_row, text="嵌入搜索页（纯前端，跨平台零依赖）",
            value="embedded", variable=self.search_mode_var, style="SegNarrow.Toolbutton",
        )
        self.search_embedded_rb.pack(side="left", fill="x", expand=True)
        self.search_native_rb = ttk.Radiobutton(
            search_row, text="原生全文搜索（Windows，关联 CHM 可联合搜索）",
            value="native", variable=self.search_mode_var, style="SegNarrow.Toolbutton",
        )
        self.search_native_rb.pack(side="left", fill="x", expand=True, padx=(8, 0))

        # ---------- 操作行与进度 ----------
        actions = ttk.Frame(top)
        actions.grid(row=12, column=0, sticky="ew", pady=(12, 0))
        self.start_btn = ttk.Button(actions, text="开始翻译", style="Accent.TButton", command=self._start)
        self.start_btn.pack(side="left")
        self.cancel_btn = ttk.Button(actions, text="取消", command=self._cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=(10, 0))
        self.open_btn = ttk.Button(actions, text="打开输出目录", command=self._open_output, state="disabled")
        self.open_btn.pack(side="left", padx=(8, 0))
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(actions, textvariable=self.status_var, style="Status.TLabel").pack(side="right")
        # 全局 Esc：仅在「取消」可用（任务运行中）时触发取消
        self.bind("<Escape>", self._on_escape)
        # 回车只在「开始翻译」按钮上等价于点击；Entry/Combobox 的回车语义不同，不做全局绑定
        self.start_btn.bind("<Return>", self._on_start_return)

        self.progress = ttk.Progressbar(top, mode="determinate")
        self.progress.grid(row=13, column=0, sticky="ew", pady=(8, 0))

        # ---------- 日志区（弱化面板；默认折叠隐藏，展开后占下窗格、可拖分隔条调高） ----------
        log_card = tk.Frame(
            bottom, bg=c["panel"], highlightbackground=c["border"],
            highlightthickness=1, bd=0,
        )
        log_card.grid(row=0, column=0, sticky="nsew", pady=(10, 0))
        log_card.columnconfigure(0, weight=1)
        log_card.rowconfigure(0, weight=1)
        self.log_text = tk.Text(
            # 请求高度只作最小下限（实际高度由窗格拉伸决定）；取 2 行让最小窗口下
            # 展开日志也不会顶到设置区，默认展开高度由 _log_height 控制
            log_card, height=2, state="disabled", wrap="word",
            background=c["panel"], foreground=c["log_text"],
            relief="flat", bd=0, highlightthickness=0,
            padx=0, pady=0, spacing1=1, spacing3=1,
            font=(family, 9),
            selectbackground=c["accent_soft"], selectforeground=c["text"],
            insertwidth=0,
        )
        self.log_text.grid(row=0, column=0, sticky="nsew", padx=(12, 4), pady=(8, 8))
        scroll = ttk.Scrollbar(log_card, command=self.log_text.yview)
        scroll.grid(row=0, column=1, sticky="ns", padx=(0, 8), pady=(8, 8))
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.tag_configure("head", foreground=c["accent"], font=(family, 9, "bold"))
        self.log_text.tag_configure("ok", foreground=c["success"])
        self.log_text.tag_configure("error", foreground=c["error"])
        self.log_text.tag_configure("dim", foreground=c["muted"])

        # ---------- 底部工具状态与日志区折叠箭头 ----------
        # 分隔线与底部行随窗口横向伸展（初始窗口宽度已贴合内容）
        footer_line = tk.Frame(root, height=1, bg=c["border"])
        footer_line.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        footer = ttk.Frame(root)
        footer.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        footer.columnconfigure(0, weight=1)
        self.tools_var = tk.StringVar(value="正在检测解包/编译工具……")
        self._tools_label = ttk.Label(footer, textvariable=self.tools_var, style="Footer.TLabel")
        self._tools_label.grid(row=0, column=0, sticky="w")
        # 日志区的小箭头：点击切换展开/折叠（▼ 展开 / ▶ 收起）
        self.log_toggle_var = tk.StringVar(value="▼ 运行日志")
        self.log_toggle = tk.Label(
            footer, textvariable=self.log_toggle_var, bg=c["bg"], fg=c["muted"],
            font=(family, 8), cursor="hand2", padx=4,
        )
        self.log_toggle.grid(row=0, column=1, sticky="e")
        self.log_toggle.bind("<Button-1>", lambda _e: self._toggle_log())
        self.log_toggle.bind("<Enter>", lambda _e: self.log_toggle.configure(fg=c["accent"]))
        self.log_toggle.bind("<Leave>", lambda _e: self.log_toggle.configure(fg=c["muted"]))

        # 分组之间的细分隔线（放在对应分组之间，保持阅读节奏）
        for row in (4, 8, 11):
            line = tk.Frame(top, height=1, bg=c["border"])
            line.grid(row=row, column=0, sticky="ew", pady=(11, 0))

        # ---------- 输入列等宽 ----------
        # 各行输入框宽度略有差异（Combobox 的箭头计宽不同），最大化后右侧按钮列
        # 会错位；把每个容器第 1 列统一为最宽请求宽度，按钮列起点即对齐。
        self._unify_field_column(
            self.ollama_frame, [self.ollama_url_entry, self.ollama_model_combo]
        )
        self._unify_field_column(
            self.openai_frame,
            [self.openai_url_entry, self.openai_key_entry, self.openai_model_combo],
        )
        self._unify_field_column(adv, [self.glossary_entry, self.compiler_entry])

        # ---------- 统一内容基准宽度 ----------
        # 以高级选项里术语表行（标签 + 输入框 + 浏览按钮）的总宽度为基准设定初始窗口宽度：
        # 启动时右边界贴合内容；窗口被拉宽/最大化后各区域随窗口伸展（不锁死宽度）。
        self.update_idletasks()
        content_w = adv.winfo_reqwidth()
        self._content_w = content_w
        footer.configure(
            height=max(self._tools_label.winfo_reqheight(), self.log_toggle.winfo_reqheight()),
        )
        footer.grid_propagate(False)
        # 窗口宽度贴合内容：内容宽 + 左右留白，窗体的右边界就落在内容右边界附近。
        # 小屏保护：默认尺寸可能超出可用屏幕（如 1366x768 笔记本），按屏幕夹取。
        win_w, win_h, min_h = _clamp_window_size(
            self.winfo_screenwidth(), self.winfo_screenheight(), content_w, pad_x
        )
        self.geometry(f"{win_w}x{win_h}")
        self.minsize(win_w, min_h)
        # 界面按内容宽度设计：禁止拉伸与最大化，避免最大化后设置区左侧堆积、
        # 右侧大片空白显得不协调（低分辨率下仍可用，高度已按屏幕夹取）。
        self.resizable(False, False)

    # ------------------------------------------------------------ 配置读写

    def _unify_field_column(self, frame, widgets):
        """把同一容器里输入控件所在列（第 1 列）统一为最宽请求宽度。

        Entry 与 Combobox 的实际宽度略有差异；统一 minsize 后第 2 列（按钮列）
        的起点在所有行一致，最大化时右侧按钮仍对齐成一列。
        """
        self.update_idletasks()
        width = max(w.winfo_reqwidth() for w in widgets)
        frame.columnconfigure(1, minsize=width)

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

    def _list_line_height(self):
        """列表每行像素高度：与 Listbox 实际行高一致，供手柄拖拽与自动填充共用。"""
        line = tkfont.Font(font=self.pick_list.cget("font")).metrics("linespace") + 1
        return max(line, 12)

    def _rows_for_top_height(self, avail, min_rows=2, max_rows=40):
        """计算让设置区总高度不超过 avail 时文件列表可用的行数。

        设置区请求高度与列表行数呈线性关系（每行增加 line 像素），因此先从当前
        请求高度反推不含列表的基础高度，再换算行数；下限 min_rows 保证列表始终
        可见，上限 max_rows 防止异常情况下把窗口撑爆。
        """
        rows = int(self.pick_list.cget("height"))
        line = self._list_line_height()
        base = self._top_pane.winfo_reqheight() - rows * line
        target = int((avail - base) // line)
        return max(min_rows, min(max_rows, target))

    def _set_list_rows(self, rows):
        """设置列表显示行数；确有变化才配置，避免无谓重排。"""
        if int(rows) != int(self.pick_list.cget("height")):
            self.pick_list.configure(height=int(rows))

    def _toggle_log(self):
        """底部「运行日志」箭头：在折叠与展开日志区之间切换。"""
        self._set_log_visible(not self._log_visible)

    def _set_log_visible(self, visible):
        """显示/隐藏日志区（下窗格）。

        折叠时把日志窗格移出 PanedWindow：设置区独占全部高度，文件列表自动拉高填满，
        底部只留一枚可点击的小箭头；展开时重新加入窗格，按记住的日志高度摆放分隔条，
        列表行数自动收缩给日志让位。列表行数与日志高度互补，反复切换尺寸稳定。
        """
        if visible == self._log_visible or not hasattr(self, "paned"):
            return
        self.update_idletasks()
        total = self.paned.winfo_height()
        if total <= 1:
            return
        if visible:
            self._fitting = True
            try:
                self._log_visible = True
                self.log_toggle_var.set("▼ 运行日志")
                # 折叠时上方设置区用固定高度撑满整格，加入下窗格前先恢复为自适应高度
                self.paned.paneconfigure(self._top_pane, height=0)
                self.paned.add(self._bottom_pane, minsize=90, stretch="always")
                # 先显示列表手柄再算行数：手柄本身占 12px，必须计入设置区高度，
                # 否则展开后设置区会比分隔条位置高出一截而被裁切
                self._list_grip.grid()
                self.update_idletasks()
                want = max(120, min(self._log_height, max(total - 6 - 280, 120)))
                y = total - 6 - want
                # 列表收缩给日志让位（至少保留 2 行，窄小窗口下也保证日志有可用高度）
                self._set_list_rows(self._rows_for_top_height(y, min_rows=2))
                self.update_idletasks()
                top_req = self._top_pane.winfo_reqheight()
                # 行数取整后设置区通常略低于目标位置：分隔条直接贴着设置区底部，
                # 避免设置区与日志区之间留下一条空白带
                self._place_paned(top_req, min_top=top_req)
            finally:
                self._fitting = False
        else:
            self._fitting = True
            try:
                try:
                    y = self.paned.sash_coord(0)[1]
                    self._log_height = max(120, total - y - 6)
                except Exception:
                    pass
                self.paned.forget(self._bottom_pane)
                self._log_visible = False
                self.log_toggle_var.set("▶ 运行日志")
                self._list_grip.grid_remove()
            finally:
                self._fitting = False
            self._fit_list_collapsed()

    def _fit_list_collapsed(self):
        """日志折叠时让列表行数跟随窗口高度变化，把多余纵向空间全部给文件列表。"""
        if getattr(self, "_log_visible", False) or getattr(self, "_fitting", False):
            return
        if not hasattr(self, "paned") or not hasattr(self, "pick_list"):
            return
        self._fitting = True
        try:
            self.update_idletasks()
            total = self.paned.winfo_height()
            if total > 1:
                self._set_list_rows(self._rows_for_top_height(total))
                # 只剩一个窗格时 PanedWindow 不会自动撑满（会按请求高度显示），
                # 需要显式把设置区高度设为整个窗格高度；展开日志时会重置回 0（自适应）
                self.paned.paneconfigure(self._top_pane, height=total)
                self.update_idletasks()
        except Exception:
            pass
        finally:
            self._fitting = False

    def _on_paned_configure(self, event):
        """窗口尺寸变化：日志折叠时重算列表行数；展开时防止设置区被裁切。"""
        if getattr(self, "_fitting", False) or not hasattr(self, "pick_list"):
            return
        if not self._log_visible:
            self._fit_list_collapsed()
        else:
            self._clamp_paned_expanded()

    def _clamp_paned_expanded(self):
        """日志展开时限制分隔条：日志至少留 90px，窗口过小时优先收缩列表行数。"""
        if not self._log_visible or getattr(self, "_fitting", False):
            return
        if not hasattr(self, "paned") or len(self.paned.panes()) < 2:
            return
        self._fitting = True
        try:
            self.update_idletasks()
            total = self.paned.winfo_height()
            if total <= 1:
                return
            y = self.paned.sash_coord(0)[1]
            limit = total - 6 - 90
            if y > limit:
                y = limit
            top_req = self._top_pane.winfo_reqheight()
            if y < top_req:
                self._set_list_rows(self._rows_for_top_height(y, min_rows=2))
                self.update_idletasks()
                top_req = self._top_pane.winfo_reqheight()
                # 收缩列表行数后分隔条贴着设置区底部，避免顶部窗格内出现空白带
                y = top_req
            if y < top_req:
                y = top_req
            self._place_paned(y, min_top=top_req)
        except Exception:
            pass
        finally:
            self._fitting = False

    def _on_list_grip_press(self, event):
        """记录列表高度拖拽起点：当前行数、分隔条位置与设置区所需高度。"""
        if not self._log_visible:
            return
        try:
            sash_y = self.paned.sash_coord(0)[1]
        except Exception:
            sash_y = 0
        self._list_drag = {
            "y": event.y_root,
            "rows": int(self.pick_list.cget("height")),
            "line": self._list_line_height(),
            "sash_y": sash_y,
            "req": self._top_pane.winfo_reqheight(),
        }

    def _on_list_grip_drag(self, event):
        """拖动列表底部手柄：改变列表显示行数，并联动分隔条让日志区反向伸缩。"""
        d = self._list_drag
        if not d or not self._log_visible:
            return
        rows = d["rows"] + round((event.y_root - d["y"]) / d["line"])
        rows = max(1, min(30, rows))
        if rows == int(self.pick_list.cget("height")):
            return
        self.pick_list.configure(height=rows)
        self.update_idletasks()
        new_req = self._top_pane.winfo_reqheight()
        self._place_paned(d["sash_y"] + (new_req - d["req"]), min_top=new_req)

    def _place_paned(self, y, min_top=0):
        """移动上下分隔条到 y（限制在合理范围内），并保证上方设置区不被裁切。"""
        if not hasattr(self, "paned") or not self._log_visible:
            return
        if len(self.paned.panes()) < 2:
            return
        try:
            self.update_idletasks()
            total = self.paned.winfo_height()
            if total <= 1:
                return
            # 下方日志区至少保留约 90px，避免被拖到看不见
            target = max(min_top, min(int(y), max(total - 96, min_top)))
            # PanedWindow 的两个坑：
            # 1) 旧 minsize 大于目标位置时会拒绝把上方窗格缩回（例如从行数更多的在线面板切回本地面板），
            #    所以先改 minsize 再放分隔条；
            # 2) paneconfigure 引起的重排是排队的，紧随其后的 sash_place 会被这次重排覆盖，
            #    因此先 update_idletasks 结算重排再放置，必要时再补一次。
            self.paned.paneconfigure(self._top_pane, minsize=min_top)
            self.update_idletasks()
            self.paned.sash_place(0, 0, target)
            self.update_idletasks()
            if self.paned.sash_coord(0)[1] != target:
                self.paned.sash_place(0, 0, target)
        except Exception:
            pass

    def _sync_paned_initial(self):
        """首次显示后：日志默认展开，按记忆高度分配上下窗格并调整列表行数。"""
        if not hasattr(self, "paned"):
            return
        self.update_idletasks()
        if not self._log_visible:
            # 日志折叠时列表自动填满高度，列表手柄无需出现（展开日志后才显示）
            self._list_grip.grid_remove()
            self._fit_list_collapsed()
            return
        total = self.paned.winfo_height()
        if total <= 1:
            req = self._top_pane.winfo_reqheight()
            self._place_paned(req, min_top=req)
            return
        want = max(120, min(self._log_height, max(total - 6 - 280, 120)))
        y = total - 6 - want
        # 展开日志时列表至少保留 2 行，优先给默认日志高度留空间
        self._set_list_rows(self._rows_for_top_height(y, min_rows=2))
        self.update_idletasks()
        req = self._top_pane.winfo_reqheight()
        # 行数取整后设置区通常略低于目标位置：分隔条直接贴着设置区底部，避免留下空白带
        self._place_paned(req, min_top=req)

    def _toggle_engine(self):
        """按当前单选值显示/隐藏两套引擎配置面板。

        两套面板同时存在于布局中，用 grid_remove/grid 切换而不是销毁重建：
        控件与输入值得以保留，切换无闪烁。日志展开时按设置区高度变化移动分隔条，
        避免上方内容被裁切，同时保留用户已经拖出的日志高度；日志折叠时重算
        列表行数，继续填满全部可用高度。
        """
        had_paned = hasattr(self, "paned")
        old_req = self._top_pane.winfo_reqheight() if had_paned else 0
        old_sash = old_req
        if had_paned and self._log_visible:
            try:
                old_sash = self.paned.sash_coord(0)[1]
            except Exception:
                old_sash = old_req
        if self.engine_var.get() == "openai":
            self.ollama_frame.grid_remove()
            self.openai_frame.grid()
        else:
            self.openai_frame.grid_remove()
            self.ollama_frame.grid()
        if had_paned:
            self.update_idletasks()
            if self._log_visible:
                new_req = self._top_pane.winfo_reqheight()
                self._place_paned(old_sash + (new_req - old_req), min_top=new_req)
            else:
                self._fit_list_collapsed()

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

    def _on_pick_delete(self, _event):
        """列表内按 Delete/BackSpace：删除选中项；运行中（列表禁用）不响应。"""
        if str(self.pick_list.cget("state")) == "disabled":
            return "break"
        selection = list(self.pick_list.curselection())
        if not selection:
            return "break"
        # 文件夹模式下列表显示的是递归找到的 CHM，对应 _picked_found
        target = (
            self._picked_found if self.source_mode_var.get() == "folder" else self._picked_files
        )
        # 反序删除，避免下标因前面的删除而前移
        for idx in reversed(selection):
            if 0 <= idx < len(target):
                del target[idx]
        # 文件夹模式删空后清掉残留的目录路径，避免提示与状态仍指向旧文件夹
        if self.source_mode_var.get() == "folder" and not self._picked_found:
            self._picked_folder = ""
        self._refresh_pick_list()
        return "break"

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
                try:
                    os.startfile(folder)  # noqa: S606
                except OSError as e:
                    messagebox.showwarning("提示", f"无法打开输出目录：{folder}\n{e}")
            else:
                import subprocess

                try:
                    subprocess.Popen(["xdg-open", folder])
                except OSError as e:
                    messagebox.showwarning("提示", f"无法启动 xdg-open，请手动打开：{folder}\n{e}")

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
        self.events.put(("tools", "   ·   ".join(parts)))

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
        # 测试期间禁用两枚测试按钮，防止连点造成并发测试
        self.ollama_test_btn.configure(state="disabled")
        self.openai_test_btn.configure(state="disabled")
        self.log("正在测试引擎连接……")

        def work():
            try:
                engine = create_engine(self.settings, None)
                msg = engine.test_connection()
                self.events.put(("test_ok", msg))
            except Exception as e:
                self.events.put(("test_fail", str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _restore_test_buttons(self):
        """连接测试结束后恢复两枚测试按钮：翻译运行中仍保持禁用，避免状态冲突。"""
        running = bool(self.worker and self.worker.is_alive())
        state = "disabled" if running else "normal"
        self.ollama_test_btn.configure(state=state)
        self.openai_test_btn.configure(state=state)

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
        if self.cancel.is_set():
            return  # 已请求过取消：重复点击不再重复提示
        self.cancel.set()
        self.cancel_btn.configure(state="disabled")  # 置位后立即禁用，避免重复请求
        self.status_var.set("正在取消……")
        self.log("已请求取消，等待当前批次结束……")

    def _on_escape(self, _event):
        """全局 Esc：仅在「取消」按钮可用（任务运行中）时触发取消。"""
        if str(self.cancel_btn.cget("state")) != "disabled":
            self._cancel()

    def _on_start_return(self, _event):
        """「开始翻译」按钮上的回车等价于点击；返回 break 避免类绑定重复触发。"""
        self._start()
        return "break"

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
        # 启动时快照配置：worker 线程后续按这份配置跑，界面再改动也不会串到当前任务
        settings_snapshot = copy.deepcopy(self.settings)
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
                        settings_snapshot, self._post_log, self._post_progress, self.cancel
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

        健壮性：单条事件的处理异常不能拖垮整个事件泵——逐事件捕获并写入运行
        日志（.pyw 无控制台，否则完全不可见）；finally 中重排下一次轮询，窗口
        已销毁时 after 会抛 TclError，捕获后静默停止。
        """
        try:
            while True:
                kind, payload = self.events.get_nowait()
                try:
                    self._handle_event(kind, payload)
                except Exception as exc:
                    try:
                        self.log(f"界面事件处理失败（{kind}）：{exc}")
                    except Exception:
                        pass  # 连日志都写不进去（如窗口已销毁）时只能静默
        except queue.Empty:
            pass
        finally:
            try:
                self._poll_id = self.after(100, self._poll_events)
            except tk.TclError:
                pass  # 窗口已销毁：轮询自然终止

    def report_callback_exception(self, exc, val, tb):
        """覆写 Tk 回调异常出口：写进运行日志；有 stderr 时再打印完整堆栈。

        pythonw 下 sys.stderr 为 None，必须判断存在再打印，否则打印本身又会抛异常。
        """
        try:
            self.log(f"界面回调异常：{val}")
        except Exception:
            pass
        if sys.stderr is not None:
            try:
                # stderr 存在但已关闭/为异常流时，打印本身也可能抛错，不能让它逃出 Tk 回调
                traceback.print_exception(exc, val, tb, file=sys.stderr)
            except Exception:
                pass

    def _handle_event(self, kind, payload):
        """按 kind 分发单条事件；从 _poll_events 抽出以便逐条捕获异常。

        分发逻辑：log/progress/tools 直接刷控件；test_ok/test_fail 收尾连接测试、
        成功后顺带刷新模型列表；models/models_fail 更新模型下拉框；batch_done
        汇总三态（打包成功/已翻译未打包/失败）并按取消与否弹窗。
        """
        if kind == "log":
            self.log(payload)
        elif kind == "progress":
            done, total, label = payload
            self.progress["maximum"] = max(total, 1)
            self.progress["value"] = done
            # 取消中保留状态栏的「正在取消……」，不被后续进度事件覆盖
            if not self.cancel.is_set():
                self.status_var.set(f"{done}/{total}  {label}")
        elif kind == "tools":
            self.tools_var.set(payload)
        elif kind == "test_ok":
            self.testing = False  # 解除防连点锁
            self._restore_test_buttons()  # 恢复两枚测试按钮
            self.log("连接测试成功：" + payload)
            messagebox.showinfo("连接测试", payload)
            self._fetch_models(False)  # 服务已确认可达，顺带刷新模型列表
        elif kind == "test_fail":
            self.testing = False
            self._restore_test_buttons()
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
            if not self.cancel.is_set():
                # 拉满进度条，给用户「做完」的直观反馈；取消时保留实际完成比例
                self.progress["value"] = self.progress["maximum"]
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

    def _set_running(self, running):
        """任务进行中的批量开关：禁用来源/设置类控件与配置测试入口，只留「取消」可用。

        运行中禁改配置：worker 线程按启动时的设置快照执行；「测试连接」等入口
        也会回写 settings，禁掉后界面状态与正在跑的任务保持一致。
        """
        state = "disabled" if running else "normal"
        for widget in (
            self.mode_files_rb,
            self.mode_folder_rb,
            self.pick_btn,
            self.pick_list,
            self.engine_ollama_rb,
            self.engine_openai_rb,
            self.ollama_url_entry,
            self.ollama_test_btn,
            self.ollama_model_combo,
            self.refresh_btn,
            self.openai_url_entry,
            self.openai_key_entry,
            self.openai_model_combo,
            self.openai_test_btn,
            self.glossary_entry,
            self.glossary_browse_btn,
            self.use_cache_chk,
            self.translate_attrs_chk,
            self.batch_spin,
            self.compiler_entry,
            self.compiler_browse_btn,
            self.search_embedded_rb,
            self.search_native_rb,
            self.start_btn,
        ):
            widget.configure(state=state)
        self.cancel_btn.configure(state="normal" if running else "disabled")
        self.lang_combo.configure(state="disabled" if running else "readonly")
        # 「打开输出目录」独立于批量开关：运行中禁用；结束后仅在确有输出时可用
        self.open_btn.configure(
            state="disabled" if running or not self.last_output else "normal"
        )

    # ------------------------------------------------------------ 杂项

    @staticmethod
    def _log_tag(msg):
        """按日志内容挑选颜色标签：阶段标题、成功、失败、提示各有区分。"""
        s = msg.strip()
        if not s:
            return ""
        if s.startswith("=====") or s.startswith("任务：") or s.startswith("翻译完成"):
            return "head"
        if "失败" in s or "错误" in s or "Traceback" in s or "Exception" in s:
            return "error"
        if s.startswith("完成") or s.startswith("任务结束") or "已生成" in s:
            return "ok"
        if s.startswith("提示：") or s.startswith("搜索模式：") or s.startswith("输出根目录："):
            return "dim"
        return ""

    def log(self, msg):
        """向只读日志区追加一行；按内容着色，先解锁 Text 写入再锁回。

        不在末尾追加换行：Text 末尾会因此多出一行空行，日志接近可视高度时
        会把首行顶出半截；改为在已有内容后先插入分隔换行，再写入本条日志。
        """
        text = msg.rstrip()
        tag = self._log_tag(msg)
        self.log_text.configure(state="normal")
        # 插入前判断是否应跟随末尾：折叠/最小化时视为跟随，映射时只在真正触底才跟随，
        # 用户上翻查看历史日志时不被强制拉回
        at_bottom = _should_follow_log(
            self.log_text.winfo_ismapped(), self.log_text.yview()[1]
        )
        if self.log_text.index("end-1c") != "1.0":
            self.log_text.insert("end", "\n")
        if tag:
            self.log_text.insert("end", text, tag)
        else:
            self.log_text.insert("end", text)
        if at_bottom:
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
