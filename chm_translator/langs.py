"""目标语言表：界面显示、HHP 语言值、提示词用语。"""

# 每条四项：(语言代码, 界面显示, HHP 的 Language 值, 提示词中的语言名)
# 第 3 项是 Windows LCID 十六进制，直接写进 .hhp[Language] 供 hhc.exe 使用
LANGUAGES = [
    ("zh-CN", "简体中文", "0x804", "简体中文"),
    ("zh-TW", "繁體中文", "0x404", "繁體中文"),
    ("en-US", "English", "0x409", "English"),
    ("ja-JP", "日本語", "0x411", "日本語"),
    ("ko-KR", "한국어", "0x412", "한국어"),
    ("de-DE", "Deutsch", "0x407", "Deutsch"),
    ("fr-FR", "Français", "0x40C", "Français"),
    ("es-ES", "Español", "0x40A", "Español"),
    ("ru-RU", "Русский", "0x419", "Русский"),
    ("pt-BR", "Português", "0x416", "Português"),
    ("it-IT", "Italiano", "0x410", "Italiano"),
    ("ar-SA", "العربية", "0x401", "العربية"),
]

# 语言代码 -> 元组的索引查找表，O(1) 查表
_BY_CODE = {code: (label, hid, pname) for code, label, hid, pname in LANGUAGES}


def language_info(code):
    """按语言代码取 (显示名, HHP 值, 提示词用语)；未知代码回退简体中文。"""
    return _BY_CODE.get(code, _BY_CODE["zh-CN"])


def prompt_name(code):
    """用于翻译提示词的语言名称（如“简体中文”“English”）。"""
    return language_info(code)[2]


def hhp_language(code):
    """返回 (Language 值, 语言名称)，写入 .hhp 编译配置。"""
    _, hid, pname = language_info(code)
    return hid, pname


def combo_labels():
    """界面下拉框选项文本，如 '简体中文 (zh-CN)'。"""
    return [f"{label} ({code})" for code, label, _, _ in LANGUAGES]


def code_from_label(label):
    """从下拉框文本解析出语言代码；解析失败回退 zh-CN。"""
    if "(" in label and label.endswith(")"):
        # 取括号内的代码片段（如 "简体中文 (zh-CN)" -> "zh-CN"）
        code = label.rsplit("(", 1)[1][:-1].strip()
        if code in _BY_CODE:
            return code
    return "zh-CN"
