"""CHM 解包与重新编译。

解包：7-Zip 优先（跨平台），Windows 回退系统自带 hh.exe。
编译：Windows 用 HTML Help Workshop 的 hhc.exe；其他平台用 FPC/Lazarus 的 chmcmd。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time

from . import textproc
from .config import BASE_DIR

# 平台标记：决定是否使用 Windows 专有能力（hh.exe、mbcs 编码、注册表等）
IS_WIN = os.name == "nt"


def _decode_output(data):
    """把子进程原始字节解码成字符串：优先 UTF-8，其次系统 ANSI（mbcs），最后 latin-1 兜底。"""
    if not data:
        return ""
    for enc in ("utf-8", "mbcs" if IS_WIN else "latin-1", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin-1", "replace")


def _app_dir_candidates(*names):
    """软件目录及子目录里的绿色工具（如 htmlhelp/hhc.exe、7z.exe）优先使用。

    探测顺序：
      1. BASE_DIR 根目录下的可执行文件（随软件分发的绿色版）；
      2. BASE_DIR 的一级子目录（用户可自行收纳 htmlhelp/、tools/ 等目录）；
      3. PyInstaller onedir 打包时随包资源在 BASE_DIR/_internal/ 下，
         子目录名(htmlhelp 等)在该层再扫一级；
      4. 以上未找到时由调用方回退到 PATH / 系统安装目录。
    """
    roots = [BASE_DIR]
    try:
        level1 = [
            os.path.join(BASE_DIR, d)
            for d in os.listdir(BASE_DIR)
            if os.path.isdir(os.path.join(BASE_DIR, d))
        ]
        roots += level1
        # onedir：_internal 内的子目录（如 _internal/htmlhelp）也算软件目录
        internal = os.path.join(BASE_DIR, "_internal")
        if os.path.isdir(internal):
            roots += [
                os.path.join(internal, d)
                for d in os.listdir(internal)
                if os.path.isdir(os.path.join(internal, d))
            ]
    except OSError:
        pass
    for root in roots:
        for name in names:
            path = os.path.join(root, name)
            if os.path.isfile(path):
                yield path


def _run(cmd, cwd=None, timeout=600):
    """运行子进程并统一返回 (stdout文本, 返回码)；超时/启动失败也返回普通字符串而非抛异常。"""
    kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=cwd, timeout=timeout)
    # Windows 下隐藏控制台窗口，避免一次性弹出黑框
    if IS_WIN and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(cmd, **kwargs)
        return _decode_output(proc.stdout), proc.returncode
    except subprocess.TimeoutExpired:
        return f"超时（{timeout} 秒）：{cmd[0]}", -1
    except OSError as e:
        return f"无法执行 {cmd[0]}：{e}", -1


def _has_files(directory):
    """递归判断目录下是否已存在文件（用于确认解包是否真正完成）。"""
    for _, _, files in os.walk(directory):
        if files:
            return True
    return False


# ---------------------------------------------------------------- 解包

def _seven_zip_supports_chm(path):
    """7za 等精简版没有 CHM 解码器，通过 7z i 的格式列表确认。

    7-Zip 的 7za（ANSI 精简版）不支持 decompressing CHM，
    只有完整版 7z / 7zr / 7zz（以及部分 Linux 发行版的 7zz）内置 Chm 格式。
    这里执行 `7z i` 并检查输出中是否出现 "Chm" 字样，避免用错工具后解包静默失败。
    """
    try:
        kwargs = {}
        if IS_WIN and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        out = subprocess.run(
            [path, "i"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20, **kwargs
        ).stdout
        return b"Chm" in out
    except Exception:
        return False


def detect_extractor():
    """返回 (kind, path)，kind 为 '7z' 或 'hh'；找不到返回 (None, None)。

    探测顺序（跨平台 + Windows 回落）：
      1. 软件目录与一级子目录中的 7z.exe / 7za.exe / 7zz.exe（绿色便携版）；
      2. PATH 里的 7z / 7za / 7zz（shutil.which，Windows 与 Linux 均适用）；
      3. Windows 常见安装目录 C:\\Program Files\\7-Zip\\...\\7z.exe；
      4. 以上任一候选通过 "_seven_zip_supports_chm" 确认有 CHM 解码器后即采用；
      5. Windows 上若无可用 7-Zip，最后回退系统自带 hh.exe（hh -decompile 解包）。
    """
    candidates = list(_app_dir_candidates("7z.exe", "7za.exe", "7zz.exe"))
    # 补查 PATH 中同名命令（Linux 发行版多为 7z / 7zz）
    for name in ("7z", "7za", "7zz"):
        path = shutil.which(name)
        if path:
            candidates.append(path)
    # Windows 常见安装路径兜底
    if IS_WIN:
        candidates.extend(
            path
            for path in (
                r"C:\Program Files\7-Zip\7z.exe",
                r"C:\Program Files (x86)\7-Zip\7z.exe",
            )
            if os.path.isfile(path)
        )
    # 逐项去重，并逐一确认该 7-Zip 是否真的支持 CHM 格式
    seen = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        if _seven_zip_supports_chm(path):
            return "7z", path
    # 最后回退：仅 Windows 提供系统自带 hh.exe（hh.exe 在其他平台不存在）
    if IS_WIN:
        hh = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "hh.exe")
        if os.path.isfile(hh):
            return "hh", hh
    return None, None


def _extract_with_hh(hh, chm_path, out_dir, log=None):
    """用 hh.exe 解包：hh -decompile <目录> <chm> 的返回码不可信，需轮询确认文件落盘。"""
    out, _ = _run([hh, "-decompile", out_dir, chm_path], timeout=120)
    # hh.exe 常常立即返回、后台继续解包，这里轮询等待文件出现
    deadline = time.time() + 120
    while time.time() < deadline:
        if _has_files(out_dir):
            return
        time.sleep(0.5)
    raise RuntimeError(f"hh.exe 解包失败（未生成文件）：\n{out[-1200:]}")


def extract_chm(tool, kind, chm_path, out_dir, log=None):
    """解包 CHM。kind 由 detect_extractor 探测结果给出（'7z' 或 'hh'）。"""
    if kind == "7z":
        out, rc = _run([tool, "x", "-y", "-bd", f"-o{out_dir}", chm_path], timeout=600)
        # rc=0 全部成功；rc=1 表示有警告但仍解出了内容，用 _has_files 做最终判据
        if rc in (0, 1) and _has_files(out_dir):
            if log:
                log(f"解包完成：{chm_path}")
            return
        # 7-Zip 缺 CHM 解码器或解包出错：Windows 上回退系统 hh.exe
        hh = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "hh.exe")
        if IS_WIN and os.path.isfile(hh):
            if log:
                log("7-Zip 解包失败，改用系统 hh.exe……")
            _extract_with_hh(hh, chm_path, out_dir, log)
        else:
            raise RuntimeError(f"7-Zip 解包失败（返回码 {rc}）：\n{out[-1200:]}")
    else:
        _extract_with_hh(tool, chm_path, out_dir, log)
    if log:
        log(f"解包完成：{chm_path}")


def _is_internal(rel_path):
    """判断是否为 CHM 内部系统文件。

    CHM 解包后路径以 '#' 或 '$' 开头的（如 #SYSTEM 内部索引、#IDXHDR 等）为
    编译器内部产物；'::' 开头的是 CHM 索引表条目。这些文件不该进入翻译流程，
    也不能原样写回工程文件（否则编译会失败或生成无效 CHM）。
    """
    parts = rel_path.replace("\\", "/").split("/")
    for part in parts:
        if part.startswith("#") or part.startswith("$") or part.startswith("::"):
            return True
    return False


def copy_tree_filtered(src, dst):
    """复制解包结果到翻译目录，跳过 CHM 内部系统文件与工程文件。"""
    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target, exist_ok=True)
        for fn in files:
            rel_file = fn if rel == "." else os.path.join(rel, fn)
            rel_unix = rel_file.replace("\\", "/")
            lower = rel_unix.lower()
            if _is_internal(rel_unix):
                # CHM 内部系统文件与 # 开头索引文件直接丢弃
                continue
            if lower.endswith((".hhp", ".chm", ".chw")):
                # 原始工程文件由 generate_hhp 重新生成，旧的 .hhp/.chw 必须排除，
                # 否则编译器会拿旧工程（引用源文件路径）覆盖 result.hhp
                continue
            shutil.copy2(os.path.join(root, fn), os.path.join(target, fn))


# ---------------------------------------------------------------- 编译

def find_compiler(override=""):
    """返回 (kind, path)。kind 为 'hhc' 或 'chmcmd'；软件目录可即插即用。

    探测顺序：
      1. 用户手动指定的 override 路径（存在且文件名以 hhc 开头按 hhc 编译，
         否则按 chmcmd 编译）；
      2. 软件目录/一级子目录里的 hhc.exe、chmcmd.exe、chmcmd（绿色便携版）；
      3. PATH 中的 hhc / chmcmd；
      4. Windows 常见安装目录 HTML Help Workshop\\hhc.exe。
    """
    if override:
        if os.path.isfile(override):
            name = os.path.basename(override).lower()
            return ("hhc" if name.startswith("hhc") else "chmcmd"), override
    for path in _app_dir_candidates("hhc.exe", "chmcmd.exe", "chmcmd"):
        name = os.path.basename(path).lower()
        return ("hhc" if name.startswith("hhc") else "chmcmd"), path
    for name in ("hhc", "chmcmd"):
        path = shutil.which(name)
        if path:
            return name, path
    if IS_WIN:
        for path in (
            r"C:\Program Files (x86)\HTML Help Workshop\hhc.exe",
            r"C:\Program Files\HTML Help Workshop\hhc.exe",
        ):
            if os.path.isfile(path):
                return "hhc", path
    return None, None



def _find_first(dirpath, ext):
    """在翻译目录中查找第一个指定扩展名的文件（如 .hhc / .hhk 目录文件）。"""
    for root, _dirs, files in os.walk(dirpath):
        for fn in files:
            if fn.lower().endswith(ext):
                return os.path.join(root, fn)
    return None


# ---------------------------------------------------------------- 原生全文搜索

def native_search_status():
    """探测 Windows 原生全文搜索（ITIR 组件）是否可用，返回 (available, detail)。

    只读注册表，不写入、不自动注册。hhc.exe 生成全文索引依赖 32 位 ITCC
    （ProgID ITIR.FTIBuild*），因此只认 32 位注册表视图中的 InprocServer32，
    并要求对应 DLL 文件真实存在。
    """
    if not IS_WIN:
        return False, "仅 Windows 支持原生全文搜索"
    try:
        import winreg
    except ImportError:
        return False, "当前 Python 无法访问 Windows 注册表"

    # 64 位 Python 必须显式指定 32 位视图；32 位系统无此标志则用默认视图
    key32 = getattr(winreg, "KEY_WOW64_32KEY", 0)
    access = winreg.KEY_READ | key32 if key32 else winreg.KEY_READ

    def _read_default(subkey):
        try:
            with winreg.OpenKey(
                winreg.HKEY_CLASSES_ROOT, subkey, 0, access
            ) as k:
                value, _ = winreg.QueryValueEx(k, "")
                return str(value or "").strip()
        except OSError:
            return ""

    detail = "未注册 32 位 ITIR 组件（ITCC / itcc.dll）"
    for progid in ("ITIR.FTIBuild.4", "ITIR.FTIBuild"):
        clsid = _read_default(progid + "\\CLSID")
        if not clsid:
            continue
        dll = _read_default("CLSID\\{}\\InprocServer32".format(clsid))
        if not dll:
            continue
        dll = os.path.expandvars(dll.strip().strip('"'))
        if dll and os.path.isfile(dll):
            return True, f"ITCC 已注册（{dll}）"
        detail = f"ITCC 注册指向的 DLL 不存在：{dll or '（空）'}"
    return False, detail


def chm_has_fulltext_index(chm_path):
    """判断编译产物 CHM 是否真的带有非空的原生全文索引（/$FIftiMain）。

    注意：hhc.exe 在 Full-text search=No 时也会在 CHM 目录里留下长度为 0 的
    /$FIftiMain 条目，不能只按字节标记判断；这里解析 ITSF 目录的 PMGL 条目
    读取长度。只读取目录区块，不加载整个文件。
    """
    import struct

    def _encint(buf, pos):
        value = 0
        while pos < len(buf):
            byte = buf[pos]
            pos += 1
            value = (value << 7) | (byte & 0x7F)
            if not byte & 0x80:
                return value, pos
        raise ValueError("truncated encint")

    try:
        with open(chm_path, "rb") as f:
            header = f.read(0x60)
            if len(header) < 0x60 or header[:4] != b"ITSF":
                return False
            itp_off = struct.unpack_from("<Q", header, 0x48)[0]
            content_off = struct.unpack_from("<Q", header, 0x58)[0]
            f.seek(itp_off)
            itp_head = f.read(0x20)
            if len(itp_head) < 0x20 or itp_head[:4] != b"ITSP":
                return False
            itp_hdr_len = struct.unpack_from("<I", itp_head, 8)[0]
            block_len = struct.unpack_from("<I", itp_head, 0x10)[0]
            if itp_hdr_len < 20 or block_len <= 20:
                return False
            pos = itp_off + itp_hdr_len
            end = content_off if content_off > pos else os.path.getsize(chm_path)
            while pos + block_len <= end:
                f.seek(pos)
                block = f.read(block_len)
                if len(block) < block_len:
                    break
                if block[:4] == b"PMGL":
                    free_space = struct.unpack_from("<I", block, 4)[0]
                    if free_space > block_len:
                        return False
                    entry_end = block_len - free_space
                    p = 20  # PMGL 头部 20 字节后开始目录条目
                    while p < entry_end:
                        name_len, p = _encint(block, p)
                        if name_len <= 0 or p + name_len > block_len:
                            break
                        name = block[p:p + name_len]
                        p += name_len
                        _section, p = _encint(block, p)
                        _offset, p = _encint(block, p)
                        length, p = _encint(block, p)
                        if name == b"/$FIftiMain":
                            return length > 0
                pos += block_len
    except (OSError, ValueError, struct.error):
        return False
    return False


# 注入目录的搜索入口：.hhc 里没有 <UL> 时兜底用
_SEARCH_TOC_ENTRY = (
    '<li><OBJECT type="text/sitemap">\n'
    '<param name="Name" value="全文搜索">\n'
    '<param name="Local" value="search.html">\n'
    "</OBJECT>\n</li>\n"
)


def add_search_to_toc(dirpath, log=None):
    """把"全文搜索"顶级条目注入 .hhc 目录，使搜索页在 CHM 里可达。

    背景：hhc 的 [WINDOWS] 段额外窗口行不会变成导航栏标签（"搜索"标签
    本体依赖 ITIR 索引，本机缺失时不可用），search.html 虽在 CHM 内但
    用户无从打开。目录入口是唯一与引擎无关的可靠入口——点击即在主窗口
    打开搜索页。

    实现：找到第一个 .hhc（目录文件），解码后在首个 <UL> 后插入一条
    sitemap 顶级条目；无 <UL> 时在 </BODY> 前补一个完整列表。
    重复注入幂等（已有 search.html 引用则跳过）；编码经 decode_toc /
    encode_toc 往返保持原编码（GBK），不会把已翻译的中文二次解码成乱码。
    """
    search_html = os.path.join(dirpath, "search.html")
    if not os.path.isfile(search_html):
        return False
    hhc = _find_first(dirpath, ".hhc")
    if not hhc:
        if log:
            log("未找到 .hhc 目录文件，跳过搜索入口注入")
        return False
    with open(hhc, "rb") as f:
        data = f.read()
    text, codec = textproc.decode_toc(data)
    if 'value="search.html"' in text or "value='search.html'" in text:
        return False  # 幂等：已有入口
    m = re.search(r"<ul\b[^>]*>", text, re.I)
    entry = _SEARCH_TOC_ENTRY
    if m:
        # 插在完整开标签之后，避免拆断 <ul ...> 标签
        insert_at = m.end()
        text = text[:insert_at] + "\n" + entry + text[insert_at:]
    else:
        # 无 <UL>：在 </BODY> 前补一个完整列表结构
        body = re.search(r"</body\s*>", text, re.I)
        block = "<UL>\n" + entry + "</UL>\n"
        if body:
            text = text[: body.start()] + block + text[body.start():]
        else:
            text = text + "\n" + block
    out, _ = textproc.encode_toc(text, codec)
    with open(hhc, "wb") as f:
        f.write(out)
    if log:
        log(f"已注入搜索入口：{os.path.relpath(hhc, dirpath)}")
    return True


def _rel(dirpath, path):
    """计算相对路径并统一为正斜杠（hhc.exe 在 Windows 上也接受正斜杠）。"""
    return os.path.relpath(path, dirpath).replace("\\", "/")


def _default_topic(dirpath, hhc, lower_map):
    """确定默认打开页（hhp 的 Default topic）。

    优先级：
      1. 解析 .hhc 中所有 <param name="Local" value="...">，取第一个存在的文件；
         自动注入的 search.html 入口跳过，避免默认打开页被改成搜索页；
      2. 常见默认名：index.htm / index.html / default.htm / main.htm；
      3. 按相对路径排序的第一个 .htm/.html 文件（同样跳过 search.html）。
    lower_map 为小写相对路径 -> 实际大小写相对路径的映射，用于大小写不敏感匹配。
    """
    if hhc:
        try:
            with open(hhc, "rb") as f:
                data = f.read()
            text, _ = textproc.decode_toc(data)
            for m in textproc.PARAM_TAG_RE.finditer(text):
                tag = m.group(0)
                nm = textproc.PARAM_NAME_RE.search(tag)
                vm = textproc.PARAM_VALUE_RE.search(tag)
                if not nm or not vm:
                    continue
                name = (nm.group(1) or nm.group(2) or "").strip().lower()
                if name != "local":
                    continue
                value = (vm.group(1) if vm.group(1) is not None else vm.group(2) or "").strip()
                value = value.replace("\\", "/").lstrip("/")
                if value.lower().lstrip("./") == "search.html":
                    continue  # 自动注入的搜索入口不应成为默认打开页
                if value.lower() in lower_map:
                    return lower_map[value.lower()]
                # 目录里 .htm/.html 常带 URL 查询串或大小写不一致，用文件名兜底匹配
                base = value.rsplit("/", 1)[-1].lower()
                for rel in lower_map:
                    if rel.rsplit("/", 1)[-1] == base:
                        return lower_map[rel]
        except OSError:
            pass
    for name in ("index.htm", "index.html", "default.htm", "default.html", "main.htm"):
        if name in lower_map:
            return lower_map[name]
    for rel in sorted(lower_map):
        if rel.lower() == "search.html":
            continue
        if rel.lower().endswith((".htm", ".html")):
            return lower_map[rel]
    return ""


def generate_hhp(
    dirpath, title, lang_code, log=None, fulltext=False, merge_files=None
):
    """根据翻译目录生成 hhp 工程文件（CHM 内不含原始工程文件，必须重建）。

    hhp 由三个段组成：
      [OPTIONS] 全局选项：编译产物名、目录(.hhc)、索引(.hhk)、默认页、语言、标题等；
      [WINDOWS] 各窗口定义：每行一个窗口，含标题/目录/索引/默认页及窗口风格标志；
      [FILES]   需要打进 CHM 的文件清单（不含 .hhp/.hhc/.hhk/.chw/.chm，这些由
                OPTIONS/WINDOWS 段引用而非作为普通文件打包）。

    fulltext=True 时输出 Full-text search=Yes（由 Windows 原生 ITIR 生成全文索引）；
    同时把 merge_files 中合法的同目录 .chm 文件名写入 [MERGE FILES] 段，实现
    多个关联 CHM 的联合搜索。merge_files 仅接受纯文件名（拒绝路径分隔符），
    并排除自身内部产物 out.chm 与重复项。
    """
    from .langs import hhp_language

    merge_names = []
    if fulltext and merge_files:
        seen = set()
        for raw in merge_files:
            name = str(raw or "").strip().replace("\\", "/")
            if not name or "/" in name or not name.lower().endswith(".chm"):
                continue
            # out.chm 是 hhc 的临时编译产物名，最终由调用方复制为实际输出名
            if name.lower() == "out.chm" or name.lower() in seen:
                continue
            seen.add(name.lower())
            merge_names.append(name)

    rels = []
    for root, _dirs, files in os.walk(dirpath):
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), dirpath).replace("\\", "/")
            lower = rel.lower()
            if _is_internal(rel):
                continue
            # 目录/索引通过 [OPTIONS] 引用，不放进 [FILES]
            if lower.endswith((".hhp", ".chm", ".chw", ".hhc", ".hhk")):
                continue
            rels.append(rel)
    rels.sort()
    lower_map = {r.lower(): r for r in rels}
    hhc = _find_first(dirpath, ".hhc")
    hhk = _find_first(dirpath, ".hhk")
    default = _default_topic(dirpath, hhc, lower_map)
    lang_id, lang_name = hhp_language(lang_code)
    title = " ".join((title or "").replace("\r", " ").replace("\n", " ").split()) or "Help"
    # 标题压平成单行，避免中文/换行破坏 hhp 的 ASCII 行结构

    lines = [
        "[OPTIONS]",
        "Compatibility=1.1 or later",
        "Compiled file=out.chm",
    ]
    if hhc:
        lines.append(f"Contents file={_rel(dirpath, hhc)}")
    if hhk:
        lines.append(f"Index file={_rel(dirpath, hhk)}")
    lines += [
        f"Default topic={default}",
        "Default Window=main",
        "Display compile progress=No",
        "Full-text search=Yes" if fulltext else "Full-text search=No",
        f"Language={lang_id} {lang_name}",
        f"Title={title}",
        "",
        "[WINDOWS]",
    ]
    win_title = title.replace('"', "'")
    hhc_rel = _rel(dirpath, hhc) if hhc else ""
    hhk_rel = _rel(dirpath, hhk) if hhk else ""
    # main 窗口行格式：<窗口名>,"<目录>","<索引>","<默认页>","<默认页>",其它,风格,...，
    # 后续逗号位由编译器按 0x23520（多文档样式）风格展开，保持原样即可
    lines.append(
        f'main="{win_title}","{hhc_rel}","{hhk_rel}","{default}","{default}",,,,,0x23520,,0x743e,,,,,,,,0'
    )
    lines += ["", "[FILES]"]
    lines.extend(rels)
    if merge_names:
        lines += ["", "[MERGE FILES]"]
        lines.extend(merge_names)

    content = "\r\n".join(lines) + "\r\n"
    data = None
    # hhp 工程文件按系统 ANSI 代码页编码（Windows 上为 mbcs），保证 hhc.exe 正常解析；
    # 若标题含 GBK 无法表示的字符（如生僻字），回退 UTF-8
    encodings = (("mbcs",) if IS_WIN else ()) + ("utf-8",)
    for enc in encodings:
        try:
            data = content.encode(enc, "strict")
            break
        except (LookupError, UnicodeEncodeError):
            continue
    if data is None:
        data = content.encode("utf-8", "replace")
    path = os.path.join(dirpath, "project.hhp")
    with open(path, "wb") as f:
        f.write(data)
    if log:
        log(f"已生成工程文件：{path}")
    return path


def compile_chm(dirpath, hhp_path, compiler, log=None):
    """编译并返回 (CHM 路径, 提示信息)；失败抛异常。

    编译流程：
      1. 按编译器文件名判定类型：hhc 开头按 hhc.exe 编译，否则按 chmcmd 编译；
      2. 删除可能残留的 out.chm（hhc.exe 遇到已存在产物时行为不可控）；
      3. 以翻译目录为工作目录执行编译器（只传工程文件名，靠 cwd 定位）；
      4. 以"out.chm 存在且非空"为成功判据（编译器返回码与输出不稳定，
         Windows 上 hhc.exe 失败也常返回 0）；
      5. 成功后再解析输出：出现 warning/error 则把输出尾部写入日志供参考。

    全文搜索支持两种模式：嵌入搜索页（search.html + search_index.js，无需
    ITIR 组件）或原生全文搜索（Full-text search=Yes，由 hhc 生成索引）。
    编译器仅负责打包 HTML 文件为 CHM。
    """
    name = os.path.basename(compiler).lower()
    kind = "hhc" if name.startswith("hhc") else "chmcmd"
    if log:
        log(f"正在编译 CHM（{kind}）：{compiler}")
    expected = os.path.join(dirpath, "out.chm")
    if os.path.isfile(expected):
        os.remove(expected)
    out, rc = _run([compiler, os.path.basename(hhp_path)], cwd=dirpath, timeout=900)
    if os.path.isfile(expected) and os.path.getsize(expected) > 0:
        low = out.lower()
        note = ""
        if log and ("warning" in low or "error" in low):
            # 成功判据是产物存在（非空），警告仅作日志参考
            tail = "\n".join(out.strip().splitlines()[-6:])
            log(f"编译输出（含警告）：\n{tail}")
        return expected, note
    raise RuntimeError(f"CHM 编译失败（返回码 {rc}）。编译器输出：\n{out[-1500:]}")
