"""纯前端搜索页生成器。

翻译完成后、编译 CHM 前，扫描所有已翻译 HTML 文件提取纯文本，
生成 search.html + search_index.js 嵌入 CHM。
用户打开 CHM 后在目录第一条点击"全文搜索"即可使用，无需 ITIR 组件、无需注册表。
"""

from __future__ import annotations

import os
import re
import html as _html

from . import textproc

HTML_EXTS = {".htm", ".html", ".xhtml"}

# 搜索页 HTML 模板（内联 CSS + JS，零外部依赖）
#
# 兼容性要点：hhctrl 内嵌浏览器默认按 IE7 模式渲染 CHM 页面（X-UA-Compatible
# 在该容器里不生效），所以脚本必须 IE7-safe：
#   - 不用 addEventListener（onkeydown/onclick 属性赋值代替，input 事件用
#     onpropertychange 兜底，缺失则只支持按钮/回车）；
#   - 不用 String.prototype.trim / textContent（改用自定义 trim / innerText）；
#   - esc() 纯 JS 转义，避免 createElement+textContent 依赖。
_SEARCH_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<title>__TITLE__</title>
<style>
body { font-family: "Microsoft YaHei","Segoe UI",sans-serif; font-size:14px; color:#333; background:#fff; padding:20px 30px; }
h1 { font-size:20px; color:#1a5cff; margin-bottom:12px; }
#box { margin-bottom:16px; white-space:nowrap; }
#q { padding:8px 12px; border:1px solid #ccc; font-size:14px; vertical-align:middle; }
#go { padding:8px 20px; background:#1a5cff; color:#fff; border:1px solid #1a5cff; font-size:14px; vertical-align:middle; }
#count { color:#888; margin-bottom:8px; font-size:13px; }
#results { line-height:1.8; }
.item { margin-bottom:16px; padding-bottom:12px; border-bottom:1px solid #eee; }
.item a { color:#1a5cff; text-decoration:none; font-weight:bold; font-size:15px; }
.item a:hover { text-decoration:underline; }
.item .snippet { color:#555; margin-top:4px; }
mark { background:#fff3a0; padding:0 2px; }
.hint { color:#999; text-align:center; padding:40px; }
</style>
</head>
<body>
<h1>__TITLE__ — 全文搜索</h1>
<div id="box">
<input type="text" id="q" placeholder="输入搜索词……">
<button id="go">搜索</button>
</div>
<div id="count"></div>
<div id="results"><div class="hint">输入关键词开始搜索</div></div>
<script src="search_index.js"></script>
<script>
// search_index.js 先于本脚本加载，定义 window.SEARCH_DATA
var data = window.SEARCH_DATA || {docs:[]};
function esc(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function trim(s){ return String(s).replace(/^\\s+|\\s+$/g, ''); }
function hi(text, q){
  var i = text.toLowerCase().indexOf(q.toLowerCase());
  if(i<0) return esc(text);
  return esc(text.slice(0,i))+'<mark>'+esc(text.slice(i,i+q.length))+'</mark>'+esc(text.slice(i+q.length));
}
function search(){
  var q = trim(document.getElementById('q').value);
  var results = document.getElementById('results');
  var count = document.getElementById('count');
  if(!q){ results.innerHTML='<div class="hint">输入关键词开始搜索</div>'; count.innerText=''; return; }
  var ql = q.toLowerCase(), hits=[];
  for(var i=0;i<data.docs.length;i++){
    var d=data.docs[i];
    var idx=d.text.toLowerCase().indexOf(ql);
    if(idx>=0) hits.push({d:d,i:idx});
  }
  if(!hits.length){ results.innerHTML='<div class="hint">未找到匹配内容</div>'; count.innerText='0 条结果'; return; }
  count.innerText=hits.length+' 条结果';
  var max=Math.min(hits.length,100), html='';
  for(var k=0;k<max;k++){
    var h=hits[k], d=h.d;
    var start=Math.max(0,h.i-30), end=Math.min(d.text.length,h.i+q.length+50);
    var snippet=(start>0?'…':'')+d.text.slice(start,end)+(end<d.text.length?'…':'');
    html+='<div class="item"><a href="'+esc(d.url)+'">'+esc(d.title)+'</a><div class="snippet">'+hi(snippet,q)+'</div></div>';
  }
  if(hits.length>max) html+='<div class="hint">仅显示前 '+max+' 条，请细化关键词</div>';
  results.innerHTML=html;
}
document.getElementById('go').onclick=search;
document.getElementById('q').onkeydown=function(e){ e=e||window.event; if(e.keyCode===13) search(); };
// 输入即搜：onpropertychange 是 IE 的 input 等价事件；不支持的浏览器退化为回车/按钮
document.getElementById('q').onpropertychange=function(e){ if(!this.value) search(); };
</script>
</body>
</html>"""

# 提取纯文本的简单 HTML 解析（复用 textproc 的 tokenizer）
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _strip_html(text):
    """从 HTML 提取纯文本：去掉 script/style 标签内容和所有标签，保留文本。

    正则足够应付 CHM 这批静态帮助页；先剔除 script/style 是避免把
    脚本代码混进索引，污染搜索结果。
    """
    text = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", text)
    text = _TAG_RE.sub(" ", text)
    text = _html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def _doc_title(html_text):
    """从 HTML 提取 <title> 或第一个 <h1>，作搜索结果标题。"""
    m = re.search(r"(?is)<title>(.*?)</title>", html_text)
    if m:
        t = _html.unescape(_TAG_RE.sub(" ", m.group(1))).strip()
        if t:
            return _WS_RE.sub(" ", t)
    m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", html_text)
    if m:
        t = _html.unescape(_TAG_RE.sub(" ", m.group(1))).strip()
        if t:
            return _WS_RE.sub(" ", t)
    return ""


def generate_search_files(dirpath, title, log=None):
    """扫描 dirpath 下所有 HTML 文件，生成 search.html 和 search_index.js。

    零依赖设计：
    - search.html 内联全部 CSS/JS，搜索索引以 JSON 形式内嵌在
      search_index.js 里；CHM 打开时自带搜索能力，不需要 ITIR 组件、
      不需要注册表、不需要任何服务器。
    - 纯前端 substring 匹配：对几千页的文档量完全够用，秒级响应。

    返回生成的 search.html 路径（供 generate_hhp 引用）；若无 HTML 可索引
    则返回 None 并提示跳过。
    """
    docs = []
    for root, _dirs, files in os.walk(dirpath):
        for fn in sorted(files):
            ext = os.path.splitext(fn)[1].lower()
            if ext not in HTML_EXTS:
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, dirpath).replace("\\", "/")
            try:
                with open(full, "rb") as f:
                    raw = f.read()
                # 解码交给 textproc：兼容 GBK/Latin-1/UTF-8 等 CHM 常见编码
                text, _codec = textproc.decode_html(raw)
            except Exception:
                continue
            plain = _strip_html(text)
            if len(plain) < 2:
                continue
            doc_title = _doc_title(text) or rel
            # CHM 内绝对路径：以 / 开头，确保从搜索页（根目录）链接到子目录页面时正确解析
            docs.append({"url": "/" + rel, "title": doc_title, "text": plain})

    if not docs:
        if log:
            log("未找到可索引的 HTML 文件，跳过搜索页生成")
        return None

    # 写 search_index.js：以 JS 变量形式导出索引（脚本标签直接引入）
    import json
    js_data = json.dumps({"docs": docs}, ensure_ascii=False)
    index_path = os.path.join(dirpath, "search_index.js")
    with open(index_path, "w", encoding="utf-8") as f:
        f.write("var SEARCH_DATA = " + js_data + ";")

    # 写 search.html：标题做 HTML 转义，防注入破坏模板
    page = _SEARCH_PAGE.replace("__TITLE__", _html.escape(title or "文档"))
    search_path = os.path.join(dirpath, "search.html")
    with open(search_path, "w", encoding="utf-8") as f:
        f.write(page)

    if log:
        log(f"已生成搜索页：{len(docs)} 个文档可搜索")
    return search_path