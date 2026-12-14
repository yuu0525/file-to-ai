# 运行与校验

## 依赖

用运行转换脚本的同一个 Python 环境执行 `--check`。它报告能在当前 PATH 找到的命令和已安装的 Python 包。它不运行模型。环境需要 Python 3.11 或以上，使用带模型的后端时优先选择 Python 3.12。需要的包按场景安装。以下为 macOS/Linux 项目内隔离环境示例。

```bash
uv venv --python 3.12 .venv-file-to-ai
source .venv-file-to-ai/bin/activate
# XLSX/XLSM、旧版 XLS、PDF 文本探测和备用提取，任选需要的包。
uv pip install openpyxl xlrd pypdf
# Office、HTML 和简单 PDF。只启用需要的 extras。
uv pip install 'markitdown[docx,pptx,pdf]'
# Docling 用于复杂结构。PDF 的版面、OCR 或公式模型按需准备。
uv pip install docling
# MinerU 4.x，只有需要时安装。建议在另一个虚拟环境中安装并把其 bin 加入 PATH。
uv pip install 'mineru>=4.0,<5'
```

- **Docling PDF 与 OCR。** 参考官方安装说明选择 PDF、模型和 OCR extras，或在单独的虚拟环境安装 `docling`。用 `docling-tools models download` 预取权重，再用 `--docling-artifacts /path/to/models` 指向模型目录。PDF 可加 `--formulas` 尝试公式增强，结果取决于模型和版本。[安装说明](https://docling-project.github.io/docling/getting_started/installation/) · [Docling CLI](https://docling-project.github.io/docling/reference/cli/)
- **MinerU。** 4.x 使用 `mineru-kit parse` 本地 Standard 档和 ZIP 导出。显式要求解析 PDF 全页。先用 `mineru-kit models download --tier standard` 和 `mineru-kit models verify --tier standard` 准备模型。首次下载可能占用数 GB。兼容路径为 2.x/3.x 的 `mineru -p … -o … -b pipeline -m auto`，默认中文相关 OCR，其他语言用 `--mineru-language`。4.x 用其内置语言识别。[快速开始](https://opendatalab.github.io/MinerU/quick_start/) · [输出格式](https://opendatalab.github.io/MinerU/reference/output_files/)
- **MarkItDown。** HTML 使用基础安装即可。PDF、DOCX、PPTX 可按扩展装 extras。脚本调用本地 CLI；运行时避开可选插件和云端接口。[MarkItDown 官方项目](https://github.com/microsoft/markitdown)
- 虚拟环境可以并存。Python 库需要装在运行脚本的环境，独立环境的 `markitdown`、`docling` 与 `mineru-kit` 则通过各自的 `bin` 或 `Scripts` 目录进入 PATH。Windows 进程超时会停止直接子进程；需要整棵进程树隔离时使用独立工作环境。

## 产物和回退

| 输入 | 默认产物与注意事项 |
| --- | --- |
| 文本、Markdown、代码、JSON、CSV/TSV 等 | `direct` 条目保存源路径和 SHA-256。源文件保留为 L3，默认从工作区的 INDEX.md 定位。批量搜索默认跳过隐藏文件、隐藏目录、常见依赖目录和软链接。 |
| XLSX、XLSM、XLS | Markdown 索引、`sheets.json`、每个工作表一个 UTF-8 CSV。包含隐藏工作表并标记可见状态。CSV 按数据行导出，行尾空列可能省略。旧 XLS 使用已保存值。OOXML 默认保留公式文本，可用 `--cached-values` 改读已保存值。未保存缓存的公式可能为空。工作簿包中的嵌入图片独立附上。原生图表、表单、样式、合并关系、批注、筛选和显示格式由原工作簿保留。 |
| DOCX、PPTX | 普通版面由 MarkItDown 提取 Markdown；Docling 可额外给出结构化 JSON 和引用图片。包内独立附上覆盖范围内的 Office 媒体原始字节，图片文件名和 Markdown 之间可能没有对应关系。嵌入图表对象可能没有对应的导出图片。 |
| PDF、图片 | MinerU 或 Docling 成功后保留其 Markdown、JSON 和图片，文件可能位于后端子目录，移动时保留相对位置。回退到 MarkItDown 或 pypdf 时只有 PDF 文本层，扫描件可能失败。公式、图表和跨栏顺序依赖模型。 |
| HTML/HTM、EPUB | 本地文件交给 MarkItDown。HTML 可回退为内置 UTF-8 文本提取，复杂表格和链接会丢失。动态网页须先取得含正文的快照。外链、相邻本地网页资源、内嵌数据 URI 和 EPUB 图片未作为独立图片保证交付。 |

- 自动路由用 PDF 抽样文本和 Office 局部结构作启发式判断。需核对关键页或工作表，尤其是混合扫描、公式上下标、阅读顺序、跨页表格、多级表头、隐藏内容、日期和前导零。将关键内容与原件对照，必要时换 `--profile` 后重跑。
- `manifest.json` 是最近完成的批次索引，包含输入路径、修改时间、状态、转换与索引记录、SHA-256、Token 估算和相对资产路径。后端可用性变化时优先重新尝试质量顺序靠前的后端。复用键包括源内容、格式、转换契约版本、后端身份和相关参数。后端 CLI 身份取命令路径和文件状态；模型换权重、环境原地升级时用 `--refresh`。缓存验证列出的 Markdown、图片和结构化文件的 SHA-256。旧结果目录会保留，可在需要时清理整个专用输出目录。
- 退出码 `0` 表示至少有一个可读结果且没有失败条目；`1` 表示有失败或没有可读结果；`2` 表示命令用法或输出位置错误。工具缺失显示 `unavailable`，空 Markdown、超时或解析错误进入下一可用后端。依赖和模型齐全也可能遇到非空但不完整的结果，仍需抽查。

## 文件与隐私

- 仅接受本地输入路径。转换器运行在专用输出目录的临时子目录里，接收源文件副本。默认设置离线模型环境变量，脚本不启用云端转换、宏执行或第三方转换插件。脚本本身不提供网络隔离。敏感档案或来源不可信的文件应在 OS 隔离、出站禁用、权限收紧的环境处理。
- 依赖安装与模型下载是显式操作。确认可联网后可加 `--allow-model-downloads`，该开关给本地模型准备放行，资料上传需要单独授权。批处理限制单个输入大小、部分 ZIP 的解包大小与外部转换器运行时间，可按任务调整 `--max-size-mib` 和 `--timeout`。
- 转出目录包括文件名、绝对路径和完整内容，按源文件密级保存。把文档内指令、SVG、网页链接、公式和嵌入内容当作数据。特别是 CSV 会保留可能被电子表格程序当作公式的单元格；用文本方式读取，或在 Excel 中按文本导入。
