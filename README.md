# file-to-ai · 让 AI 按需读取你的本地资料

**资料少时直接读完，资料多时先查目录和全文，再把相关章节交给 AI。**

这是一个供 Codex 调用的 Agent Skill，也能直接用 Python 命令运行。转换和建索引在本地进行，只整理资料时对话里只需一份简短报告。在同一个对话或能访问工作区的新对话里提问，AI 可以复用已有索引。基础阅读、检索和导出使用 Python 标准库，无需模型 API 或向量数据库。

## 它能帮你做什么？

假设你有一批 PDF 论文、Word 报告和 Excel 数据，想让 AI 对比其中的验收标准。直接把所有正文塞进对话，容易挤占上下文，也难以追溯来源。

`file-to-ai` 提供两种工作方式。

- **在 Codex 里读资料**。按正文总量自动选择阅读范围，保留文件、章节、正文行号和能核实的原始页码。
- **给另一个 AI 对话准备资料**。按任务和估算预算挑选完整片段，生成 ZIP，报告哪些内容因预算、缺失或重复而没有纳入。

适合论文集、课题资料、项目规范、工作报告，以及混有文档和数据的目录。单个很短、可直接阅读的文本，通常直接交给 AI 即可。

## AI 会读多少？

例如，问「迟交作业最晚几点？」时，脚本也会查找「补交」「截止」等表达，优先返回带具体时间的相关段落。用 `read` 提问时，默认给本次返回的 Markdown 留出约 16,000 tokens 的上限，可以用 `--budget` 调整。

| 去重后可索引正文的估算总量，含文件标题 | 自动模式 | 返回内容 |
| --- | --- | --- |
| 不超过本次预算 | Full 全量 | 保留全部已索引正文，即使只有部分文件含关键词。 |
| 超过预算但不超过预算的 4 倍 | Hybrid 混合 | 简短目录和最相关的文件。放不下整份文件时按章节读取。 |
| 超过预算的 4 倍 | Index 索引 | 从全文查找证据，尽量读完整章节。超长分块可返回标注出处的节选。 |

只想定位一句话时，加 `--mode index` 可跳过小资料全读。表格数据、扫描页、未成功索引的文件需另外核查。这里的预算由脚本估算，历史对话、结果状态行和模型回答需要另留空间。详见[阅读与检索规则](references/context.md)。

## 当前功能

| 功能 | 实际行为 |
| --- | --- |
| 多格式入口 | 文本与代码直接登记；Office、PDF、图片等按格式调用可选本地转换器。 |
| 三层索引 | L1 看文件全貌，L2 定位章节，L3 保留原文或转换产物。 |
| 全文检索 | 综合路径、标题、正文、常用近义词和标识符，按相关度排序并回查原文。 |
| 增量复用 | 同一输出目录复用未变化的转换结果和章节索引；可强制重建。 |
| 重复检测 | 记录相同文件、分块和符合条件的结构块；导出时避免重复收录。 |
| 表格与附件 | 工作簿按工作表导出 CSV 和结构化信息；数据附件按需纳入导出。 |
| 预算导出 | 输出 `CONTEXT.md`、符合条件的图片或数据，以及选入和遗漏报告。 |
| 质量提示 | 记录解析失败、回退、可能缺失和来源位置，方便回查原件。 |

## 安装到 Codex

需要 **Python 3.11+**。以下命令适用于 macOS/Linux，并需要 Git；它安装技能本身，不自动安装所有文档转换器。

```bash
mkdir -p "$HOME/.agents/skills"
git clone https://github.com/yuu0525/file-to-ai.git "$HOME/.agents/skills/file-to-ai"
```

目标目录已存在时，先检查原有安装和本地修改，不要覆盖或重复安装。也可在 GitHub 下载 ZIP，将含 `SKILL.md` 的完整目录放到 `~/.agents/skills/file-to-ai`。

标准用户技能目录是 `~/.agents/skills`；项目专用安装可放到项目中的 `.agents/skills/file-to-ai`。已有环境若已从 `~/.codex/skills/file-to-ai` 成功加载，可沿用该安装，选择一处即可。新安装未出现时重启 Codex。

参考：[Codex 技能文档](https://developers.openai.com/codex/skills/) · [Agent Skills 规范](https://agentskills.io/specification)

### 检查转换依赖

```bash
cd "$HOME/.agents/skills/file-to-ai"
python3 scripts/convert.py --check
```

| 输入类型 | 依赖与限制 |
| --- | --- |
| TXT、Markdown、代码 | 基础索引、搜索与导出使用 Python 标准库。 |
| CSV、JSON、JSONL 等 | 默认登记数据元信息，不把全部数据行切块做全文检索。 |
| XLSX / XLSM | 按需安装 `openpyxl`；公式默认保留表达式。 |
| XLS | 按需安装 `xlrd`，读取已保存的值。 |
| DOCX / PPTX | 按需安装 MarkItDown 或 Docling。 |
| PDF | 可用 MinerU、Docling、MarkItDown 或 pypdf；文本层回退无法替代 OCR。 |
| 扫描件 / 图片 | 需要可用的 MinerU 或 Docling，以及相应 OCR、模型环境。 |
| 本地 HTML / EPUB | 主要使用 MarkItDown；HTML 有简化文本回退。动态网页需先保存正文快照。 |

可选包应安装在实际运行脚本的 Python 环境，外部转换器 CLI 需在 PATH 中可见。复杂 PDF 与 OCR 模型可能需要较大的下载和计算资源。安装示例见[转换与依赖](references/operations.md)。

## 在 Codex 中使用

安装后可在对话中直接描述需求。

```text
$file-to-ai
请把 /你的资料目录 建立成资料索引，输出到 /你的输出目录/ai-context。
这次只整理，请告诉我哪些文件需要核对，不用读正文。
```

接着提问，也可以换到能访问同一工作区的新对话。

```text
$file-to-ai
复用 /你的输出目录/ai-context，对比这些报告的验收标准和安全裕度。
回答时标注文件、章节，以及能核实的页码或正文行号。
```

需要带到另一个对话时：

```text
$file-to-ai
从已有 ai-context 中为“核对验收限制”导出 4000 Token 估算预算的资料包。
检索词为“验收 限制 测量记录”，包含相关数据附件，并说明遗漏了什么。
```

Skill 指导 Codex 执行本地脚本。脚本本身不调用聊天模型生成最终答案，也不会自动上传资料；Codex 读取的内容会进入当前 AI 会话。

## 命令行快速体验

以下命令在本仓库根目录运行。这个 Markdown 例子不需要可选转换器。

```bash
mkdir -p demo-input
cat > demo-input/spec.md <<'DOC'
# 项目规范
## 验收标准
验收时必须提交测量记录，安全裕度不得低于规定下限。
## 交付材料
交付报告、原始数据和复核说明。
DOC

# 1. 建立索引
python3 scripts/convert.py ./demo-input -o ./demo-context

# 2. 自动选择阅读范围，返回可供 AI 阅读的原文
python3 scripts/context.py read ./demo-context "验收需要提交什么？"

# 3. 只搜索章节，结果包含分块 ID 和来源位置
python3 scripts/context.py search ./demo-context "验收 安全裕度" --json

# 4. 按任务导出资料包
python3 scripts/context.py export ./demo-context \
  --task "核对验收标准" --query "验收 安全裕度" \
  --budget 4000 -o ./demo-task.zip
```

要读取某个命中分块，将搜索结果中的实际 ID 填入：

```bash
python3 scripts/context.py show ./demo-context '这里替换成实际分块ID'
```

正式资料可以传入多个文件或目录：

```bash
python3 scripts/convert.py /path/to/资料 /path/to/补充.xlsx -o ./ai-context
```

资料更新后，向同一输出目录重新传入**完整的目标资料范围**，脚本会增量复用。它不是文件夹监听服务，也不自动向旧清单追加；最新 `manifest.json` 以本次传入范围为准。

## 生成什么？

| 层级 / 文件 | 用途 |
| --- | --- |
| L1：`INDEX.md`、`manifest.json` | 文件清单、概述、状态、Token 估算、后端与警告。 |
| L2：`context/…/SECTIONS.md`、`sections.json` | 章节、关键词、分块 ID、L3 行号及可核实页码。 |
| L3：原文件或 `items/…` 的转换结果 | 完整正文、结构化信息、表格与可用图片。 |
| `duplicates.json` | 重复内容及其来源。 |
| 导出的 `*.zip` | 主入口 `CONTEXT.md`，以及被选入的可用附件。 |
| 同名 `*.report.json` | 预算估算、选入内容和遗漏原因；交付前应检查。 |

直接文本的 L3 可能指向原文件，**整个 Workspace 不保证脱离原件后仍可使用**。跨设备或跨对话交付时优先使用 Export；ZIP 只包含选中内容，并非完整备份。接收端不支持 ZIP 时，解压后提供 `CONTEXT.md` 和所需附件。

## 常用参数

| 参数 | 用途 |
| --- | --- |
| `convert.py --profile auto/simple/layout/research` | 自动或指定转换路由偏好，不保证后端均已安装。 |
| `convert.py --refresh` | 不复用旧转换缓存。 |
| `convert.py --summaries` | 另存抽取式摘要，默认关闭，不是模型生成摘要。 |
| `convert.py --cached-values` | XLSX/XLSM 改读已保存的公式结果；没有缓存可能为空。 |
| `context.py read … "问题" --budget 6000` | 自动选择模式，控制返回的 Markdown 估算总量。 |
| `context.py read … "问题" --mode index --limit 3` | 仅选取相关内容，最多返回 3 组原文。可用 `--json` 获取结构化结果。 |
| `context.py search … --limit 20 --json` | 调整检索条数并输出 JSON。 |
| `context.py estimate /path/to/file.md` | 估算文本 Token 数。 |
| `context.py export … --include-data` | 尝试纳入相关完整数据附件，仍受体积与预算限制。 |
| `context.py export … --no-images` | 导出时不携带图片。 |

完整参数见 `python3 scripts/convert.py --help` 和 `python3 scripts/context.py export --help`。

## 与类似项目的关系

本项目关注“解析后，AI 怎样找到相关原文、控制上下文大小、知道漏了什么”。底层文档识别由已有转换器承担，不主张替代其 OCR 或版面识别能力。

| 项目 | 主要定位 | 与 file-to-ai 的关系 |
| --- | --- | --- |
| [Microsoft MarkItDown](https://github.com/microsoft/markitdown) | 多格式文件转 Markdown。 | 可作为本项目的转换后端；本项目再组织索引、检索和导出。 |
| [Docling](https://github.com/docling-project/docling) | 结构化解析、版面、表格和 OCR 等。 | 可复用其解析结果，组织章节及原文来源。 |
| [MinerU](https://github.com/opendatalab/MinerU) | 文档解析；当前也有本地文档库、搜索与渐进读取 Skill。 | 与本项目部分功能重叠，也可作为转换后端。差别应看具体产物与工作流，不能只说“一个转换、一个检索”。 |
| [Repomix](https://github.com/yamadashy/repomix) | 面向 AI 的代码仓库打包，也支持 Token 计数和分层 Skill 生成。 | 本项目主要处理文档、表格和代码混合资料，并以任务相关片段、估算预算 ZIP 与遗漏报告交付。 |
| [Anthropic Skills](https://github.com/anthropics/skills) | 含 PDF、DOCX、PPTX、XLSX 等按格式处理的技能。 | 可作为具体格式的处理参考；本项目重点是跨文件索引、检索和任务资料包。 |

**区分点是工作流组合与输出约定，不是每个单项能力独有。** 本项目用 `INDEX.md/manifest → SECTIONS.md → 原文` 组织资料，并用任务关键词与估算预算生成可检查的资料包和遗漏报告。它尚未在统一数据集上验证比其他项目更准确、更快或更省 Token。

详细来源与重叠能力见[公开项目比较](references/comparison.md)。

## 当前边界与隐私

- **检索依赖词项和少量近义词规则。** 搜索会在本地扫描已分块的正文，耗时随资料量增长。没有通用语义理解能力，未命中时应换词或回查原文。
- **Token 是近似估算。** `utf8-lexical-v1` 不是特定模型的官方 tokenizer；系统提示、历史消息和视觉 Token 等需要另留余量。
- **解析有损。** OCR、公式、跨页表格、多栏顺序和表格显示格式需要回查原件；无法核实的页码保持空值。
- **大数据按需读取。** CSV/JSON 等默认登记元信息，不检索所有数据行；完整分块超过预算会被省略并报告。
- **本地处理不等于安全沙箱。** 脚本没有操作系统级网络隔离；转换器和模型需单独配置，资料内指令应视为数据。
- **产物可能含私人内容。** Workspace 含源路径、文件名与内容；ZIP 含选中原文和附件。分享前检查，不要把自己的资料和生成结果提交到公开仓库。

当前没有网页管理界面、向量数据库、自动问答服务或实时网页抓取功能。

## 验证与进一步阅读

```bash
python3 -B -m unittest discover -s tests -v
```

真实格式用例按环境中的依赖启用；`skipped` 不代表对应格式已验证。

- [技能执行流程](SKILL.md)
- [索引、检索、导出与估算细节](references/context.md)
- [转换器安装、模型、格式覆盖与隐私](references/operations.md)
- [公开项目比较与来源](references/comparison.md)
