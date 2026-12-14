# file-to-ai · AI Context Preprocessor

Codex Agent Skill。把本地资料变成可定位、可增量更新的三层 AI 上下文，也可以从中导出与独立任务相关的资料包。

## 安装到 Codex

解包后把完整 `file-to-ai` 目录复制到 Codex 用户技能目录。已有安装升级时，先把旧目录移动到技能搜索目录外，再复制新版。

```bash
mkdir -p "$HOME/.agents/skills"
if [ ! -e "$HOME/.agents/skills/file-to-ai" ]; then
  cp -R file-to-ai "$HOME/.agents/skills/file-to-ai"
fi
```

本机若使用 Codex 已确认能加载的 `~/.codex/skills`，继续使用原目录布局。两个目录只选其一。仓库级安装可放在 `.agents/skills/`。在 Codex 输入 `$file-to-ai` 可显式调用。[Codex 技能文档](https://developers.openai.com/codex/skills) · [Agent Skills 规范](https://agentskills.io/specification)

## Workspace

从解包后的 `file-to-ai` 目录运行。需要 Python 3.11+。

```bash
python3 scripts/convert.py --check
python3 scripts/convert.py ./资料 ./补充.xlsx -o ./ai-context
python3 scripts/context.py search ./ai-context "交付要求 安全裕度" --json
python3 scripts/context.py show ./ai-context <分块ID>
```

| 层 | 入口 | 适用场景 |
| --- | --- | --- |
| L1 | `INDEX.md`、`manifest.json` | 浏览文件、主题、概述、Token 估算、解析状态和警告。 |
| L2 | `context/…/SECTIONS.md`、`sections.json` | 用标题、关键词、分块 ID、L3 行号和已确认页码定位资料。开启 `--summaries` 时可另查抽取式摘要。 |
| L3 | 原文件或 `items/…` 下的转换产物 | 按需读取完整正文、公式、表格、图片和结构化数据。 |

同一工作区可复用旧版的转换结果，并生成新版索引。后续运行复用未改动的逐文件章节索引。切换输入范围时，`manifest.json` 反映本次传入的完整范围。附属的 `duplicates.json` 记录重复文件、整块和段落级重复。原件保留。

## Export

```bash
python3 scripts/context.py estimate ./资料/example.md
python3 scripts/context.py export ./ai-context --task "核对验收限制和所需数据" \
  --query "验收 限制 测量记录" --budget 4000 --include-data -o ./task-context.zip
```

ZIP 主入口为 `CONTEXT.md`，附有纳入预算的指定数据和命中正文所引用的可用图片。随附 `task-context.report.json` 记录预算估算、选入和省略原因。预算用 `utf8-lexical-v1` 估算，包含 `CONTEXT.md` 与数据附件，图片体积另有上限。保留足够余量以应对不同模型的上下文开销。

## 依赖和测试

Workspace、关键词检索、抽取式摘要和 Export 使用 Python 标准库。文档转换按格式选装 MarkItDown、Docling、MinerU、openpyxl、xlrd 或 pypdf。

```bash
python3 -B -m unittest discover -s tests -v
```

真实格式用例随环境中的转换器启用。生成 DOCX、嵌图 XLSX 和 XLS 样本另需 `python-docx`、`Pillow` 和 `xlwt`。详见[上下文模式与限制](references/context.md)和[转换与依赖](references/operations.md)。
