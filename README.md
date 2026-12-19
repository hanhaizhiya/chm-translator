# CHM 翻译助手

把 CHM 帮助文档翻译成目标语言，并重新打包成新的 CHM。
软件本身跨平台（Windows / Linux / macOS，源码版只需 Python 3.9+，仅标准库）；
但解包/打包工具链与平台相关（见"环境要求"）。打包版
（`dist/CHMTranslator/`）解压即用，无需安装 Python。

## 功能特点

- **双引擎**：本地 Ollama（离线、免费）或任意 OpenAI 兼容在线 API（DeepSeek、硅基流动、Moonshot、OpenAI 等）。
- **注重翻译质量**：
  - 按"段落"而不是孤立句子翻译，标题、正文、目录、索引、按钮文字都会处理；
  - 内联标签（加粗、链接等）用 `{{n}}` 占位符保护，段落结构零损坏；
  - 支持术语表，固定译法优先；
  - 翻译缓存：重跑或重复页面几乎零耗时；
  - 自动识别 GBK / Big5 / UTF-8 等编码并回写原编码。
- **两种全文搜索模式可选**（高级选项 → 搜索模式）：
  - **嵌入搜索页（默认）**：自动生成 `search.html` + `search_index.js` 嵌入 CHM，目录第一条点击"全文搜索"即可用，中英文通吃，零注册表、零 ITIR 依赖，跨平台；
  - **原生全文搜索**：Windows + `hhc.exe` 下生成原生全文索引，查看器"搜索"标签直接可用，同目录多本关联 CHM 可通过 `[MERGE FILES]` 联合搜索；组件不可用时自动回退嵌入搜索页并提示。
- **所见即所得的界面**：选文件、选引擎、点开始，实时进度与日志。
- **安全回退**：占位符校验失败的段落自动保留原文，绝不破坏页面结构。
- **重新打包**：自动生成工程文件并调用 `hhc.exe`（Windows HTML Help Workshop）
  或 `chmcmd`（Free Pascal / Lazarus）编译成新 CHM。

## 环境要求

| 用途 | 要求 |
| --- | --- |
| 运行 | Python 3.9+（Windows 安装时勾选 Add to PATH） |
| 解包 CHM | 推荐安装完整版 7-Zip（[www.7-zip.org](https://www.7-zip.org/)，Linux 用 `p7zip-full`）；程序通过 `7z i` 自动验证所选 7z 是否带 CHM 解码器，精简版（如 7za standalone）会被跳过；Windows 上验证失败时自动回退系统自带 `hh.exe` |
| 打包 CHM | 与平台相关：Windows 用 **hhc.exe**（HTML Help Workshop，绿色版放 `htmlhelp/` 即插即用）；Linux/macOS 用 **chmcmd**（Free Pascal / Lazarus 自带）。也可在"高级选项 → CHM 编译器"手动指定 |
| 本地翻译 | 运行中的 Ollama，"模型"下拉框自动列出本机已拉取的模型，推荐 `qwen3.5:9b`、`qwen3:8b` 等通用指令模型；本项目自带批量协议，翻译专用模型（如 hy-mt2、translategemma）会在不支持批量格式时自动降级为逐段翻译 |

> 没有 CHM 编译器也能用：翻译结果会完整保留在"输出名_翻译工作区\translated"目录。
> 编译器按以下顺序探测：软件目录及子目录（如 `htmlhelp`，含打包模式下的
> `_internal/htmlhelp`）→ 系统 PATH → HTML Help Workshop 安装路径；
> 也可在"高级选项 → CHM 编译器"手动指定。
> 绿色打包只需把 `hhc.exe` 和 `hha.dll` 放进软件目录下的 `htmlhelp` 文件夹即可
> （嵌入搜索页不需要 itcc.dll/itircl.dll；原生全文搜索需要先注册 32 位 itcc.dll，
> 见"全文搜索"一节）。

## 快速开始

1. Windows 双击 `启动.bat`（或 `启动CHM翻译助手.pyw`）；打包版双击
   `dist/CHMTranslator/CHMTranslator.exe`；其他平台运行：
   ```bash
   python3 -m chm_translator.app
   ```
2. 在"翻译来源"选择模式：
   - **CHM 文件**：点"选择文件…"单选或多选，每本输出 `<原名>_<语言代码>.chm`
     到其所在目录；
   - **文件夹**：点"选择文件夹…"，自动递归子文件夹里的所有 CHM，镜像原目录
     结构、保留原文件名，统一输出到 `<文件夹名>_翻译输出`。由于结构不变，
     CHM 之间的相互链接（`other.chm::/page.htm`、`ms-its:`）会自然指向翻译后
     的版本；以往的 `*_翻译输出`、`*_翻译工作区` 会被自动跳过。
   选中清单会显示在下方列表里；单本失败不影响后续文件，中途点"取消"会在
   当前这本结束后停止。
3. 选择目标语言与引擎：
   - **本地 Ollama**：默认 `http://localhost:11434`；模型直接从"模型"下拉框
     选择（启动时自动拉取本机列表，可点"刷新列表"更新，也可手动输入）；
   - **在线 API**：填接口地址（含 `/v1`，如 `https://api.deepseek.com/v1`）、
     API Key，模型可从常用预设下拉选择或手动输入；
   - 可点"测试连接"确认。
4. 可选：选择术语表；
5. 点"开始翻译"。结束后弹窗汇总成功/失败清单；每本同目录下的
   `*_翻译工作区` 保留解包与译文源文件，便于检查。

## 全文搜索

在"高级选项 → 搜索模式"中二选一：

### 嵌入搜索页（默认，跨平台）

翻译完成后，程序自动扫描所有 HTML 文件提取纯文本，生成两个文件嵌入 CHM：

- **`search.html`**：内联 CSS + JS 的搜索页（零外部依赖），搜索框 + 结果列表，
  支持关键词高亮、上下文片段、防 XSS 转义。
- **`search_index.js`**：JSON 文档索引（`var SEARCH_DATA = {docs:[...]}`），
  每个文档记录标题、CHM 内绝对路径、纯文本内容。

CHM 打开后，在左侧目录（.hhc）的第一条即可看到"全文搜索"条目，点击即进入
搜索页。

> 为什么放在目录而不是导航栏"搜索"按钮：hhctrl 的"搜索"标签依赖 ITIR
> 全文索引组件（未注册时不可用），而目录条目与引擎无关，任何 CHM
> 查看器都能正常展开。
>
> 注：本程序从不写注册表。

### 原生全文搜索（Windows，支持关联 CHM 联合搜索）

选择"原生全文搜索"后，程序不生成 `search.html`，而是在工程文件中写入
`Full-text search=Yes`，由 `hhc.exe` 生成 CHM 原生全文索引，查看器的
"搜索"标签可直接使用。

> 编码说明：`hhc.exe` 的原生全文索引按系统 ANSI 代码页解释 HTML 字节，
> 不识别 UTF-8。原生模式下程序会自动把译文页面按系统 ANSI（中文 Windows
> 为 GBK）写回并同步 `meta charset`，否则搜索结果里的中文会变成乱码。
> 若页面含系统 ANSI 无法表示的字符，该页会保留 UTF-8，并在日志与完成汇总
> 中提示该页原生搜索结果可能乱码（可改用嵌入搜索页）；中文 Windows 下
> 会尝试用 GB18030 兜底。

使用前提（缺一不可）：

1. Windows 平台，且编译器为 `hhc.exe`（`chmcmd` 不支持）；
2. 32 位 ITIR/ITCC 组件已注册：以管理员身份运行
   `C:\Windows\SysWOW64\regsvr32.exe htmlhelp\itcc.dll`；
3. 程序启动/预检会自动探测 `ITIR.FTIBuild` 的 32 位注册；不可用时会弹窗
   提示，可确认本次回退为嵌入搜索页继续，产物不会失去搜索能力。

联合搜索（`[MERGE FILES]`）：同一输出目录下的多本 CHM（例如文件夹模式下
同一源目录内的多个 CHM，或文件模式同目录多选）会互相列入合并清单，查看
任一本都能搜到同批其它 CHM 的内容；**不同目录的 CHM 无法跨目录合并**，
各自独立可搜（文件夹模式会在日志中提示）。程序不会向注册表写入任何内容，
是否注册 itcc.dll 由用户自行决定。

## 术语表格式

每行"原文 + 分隔符 + 译文"，分隔符支持 **Tab、`=>`、`|`、逗号**，`#` 开头为注释：

```
Kepware	Kepware
tag	标签
channel => 通道
```

示例见 `示例术语表.csv`。

## 工作原理

```
CHM ──解包(7-Zip/hh.exe)──▶ HTML 源文件
   ├─ .htm/.html  逐段落收集文本（占位符保护内联标签）
   ├─ .hhc/.hhk   翻译目录/索引的 Name、Keyword 显示文本
   ▼
全局去重 → 批量翻译（Ollama / OpenAI 兼容 API，多路并行，编号协议 + 术语表 + 缓存）
   ▼
原编码回写 →（嵌入模式）生成搜索页+注入目录入口 /（原生模式）生成 Full-text search=Yes 与 [MERGE FILES]
   → 生成 project.hhp（自动识别默认首页、目录、语言）
   ▼
hhc.exe / chmcmd 编译 ──▶ 新 CHM（嵌入模式下目录含"全文搜索"条目）
```

翻译协议：每批若干段落以 `【序号】内容` 发送，要求模型逐行按编号返回；
模型不守格式时自动重试、拆小批次或降级逐段；仍失败则保留原文并计入"失败"统计。

效率设计：所有文件先汇总成一个"唯一文本池"——页眉/导航等跨文件重复内容
只翻译一次；剩余文本装批后**并行**调用引擎（HTTP 往返重叠）。

## 性能与并发

- **并行路数**：`config.json` 的 `parallel_workers`，`0`=自动（本地 Ollama 2 路、
  在线 API 4 路），可设 1~16。在线 API 通常设 4~8 提速最明显；单显卡本地模型
  建议 2，调太大反而互相排队。
- **批量大小**：`batch_chars`（默认 1800）为单批字符预算；调大减少请求数，
  但单批过大可能让模型漏段（漏段会先对半拆批或小批重试，仍失败才逐段补译）。
- **占位符自适应**：内联标签用 `{{n}}` 占位符保护。纯 MT 模型（如 translategemma）
  会丢掉 `{{n}}`，引擎检测到系统性丢失后，后续批次自动改用 `[n]`（原文含 `[n]`
  时用 ①②）发送并还原，省掉每批多出的一次重试请求；能保留 `{{n}}` 的通用模型
  保持原路径不变。实测 translategemma:4b 同等工作量请求数约减半、耗时降约 1.5~1.8 倍。
- **模型常驻**：Ollama 使用 `keep_alive`（默认 2h），模型不会在批次间/再次
  运行前被卸载重载（`config.json` 的 `ollama.keep_alive` 可改）。
- **缓存**：译文按"引擎+模型+语言+术语表+原文"缓存到 `translation_cache.sqlite3`，
  再次翻译同一文档几乎零开销。

## 目录结构

```
chm翻译软件/
├─ 启动.bat                  Windows 启动脚本
├─ 启动CHM翻译助手.pyw
├─ 示例术语表.csv
├─ htmlhelp/                 可选：绿色 CHM 编译器（hhc.exe + hha.dll）放这里
├─ config.json               首次运行后生成（引擎与选项配置）
├─ translation_cache.sqlite3 翻译缓存（可删除）
├─ dist/CHMTranslator/       打包版（解压即用，无需 Python）
├─ chm_translator/
│  ├─ app.py                 Tkinter 界面
│  ├─ pipeline.py            翻译流水线（解析→去重→并行翻译→渲染→搜索页/原生索引→编译）
│  ├─ textproc.py            HTML 分词/段落/占位符/编码
│  ├─ chm_ops.py             解包、搜索入口注入、原生搜索探测/索引校验、hhp 生成、编译
│  ├─ search.py              纯前端搜索页生成器
│  ├─ engines/               Ollama 与 OpenAI 兼容引擎
│  ├─ glossary.py cache.py config.py langs.py
└─ tests/test_core.py        自检
```

运行自检：

```bash
python tests/test_core.py
```

## 常见问题

- **配置放哪？** 绿色化优先放程序目录；目录不可写时自动改放 `~/.chm_translator/`。
- **API Key 安全吗？** 以明文保存在本机配置中（便携取舍），请勿把带 Key 的目录分发给他人。
- **Linux/macOS 能解包吗？** 可以，但需完整版 7-Zip（`p7zip-full`）——精简版
  p7zip 不含 CHM 解码器。打包必须用 `chmcmd`（Lazarus/FPC 自带），hhc.exe
  仅限 Windows。
- **翻译很慢？** 本地模型速度取决于显卡/内存；默认已对 Ollama 关闭"思考过程"（`config.json` 中 `ollama.think`），
  翻译已按文档并行（见"性能与并发"），可调大 `parallel_workers` 与"每批字符数"减少等待；
  追求质量可把 `think` 改为 `true`（大型思考模型会明显变慢）。
- **想只翻译部分页面？** 翻译后在 `*_翻译工作区\translated` 中直接编辑再重新打包即可。
- **能用 translategemma 等纯翻译模型吗？** 能。这类模型速度快（实测 translategemma:4b 约为通用模型的 5–8 倍），
  但会把 `{{n}}` 占位符当噪声丢弃；程序检测到丢失后会自动改用 `[n]` 标记重试并还原，
  带链接/加粗的段落也能正常落位。仅极少数超长多标签段落可能仍回退原文（不影响页面结构）。
- **CHM 目录乱码？** 已修复（v2026-12-12）：`.hhc/.hhk` 翻译后统一按 GBK 编码输出——`hhc.exe`
  按系统 ANSI 代码页解析这两类文件，英文 CHM 的纯 ASCII 目录翻译成中文后若写成 UTF-8 会整片乱码。
  用旧版本生成的 CHM 请重新翻译一次（译文有缓存，速度很快）。
- **CHM 搜索不能用？** 默认使用纯前端 JS 搜索页（零注册表），打开 CHM 后在目录第一条点击"全文搜索"即可；
  也可在"高级选项 → 搜索模式"选择原生全文搜索（需 Windows + hhc.exe + 已注册 32 位 itcc.dll），
  同目录多本关联 CHM 可联合搜索；组件不可用时程序会自动回退嵌入搜索页并在日志/汇总提示。
  本程序不写注册表，不会影响系统其他 CHM 的搜索。
- **编译时出现 `HHC6003: Itircl.dll has not been registered`？** 原生全文搜索依赖 32 位
  ITIR/ITCC；预检发现未注册时会提示并自动回退为嵌入搜索页（`Full-text search=No`），
  不会因此失去搜索能力。若手动编译工程文件遇到此错误，按"全文搜索"一节的说明注册
  `itcc.dll`，或改用嵌入搜索模式重新翻译。
- **重复运行会重复花钱吗？** 不会，缓存按"引擎+模型+语言+术语表+原文"命中；删除 `translation_cache.sqlite3` 可强制重翻。