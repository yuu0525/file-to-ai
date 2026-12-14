# file-to-ai 与相邻公开项目：事实核对笔记

核查日期：2026-12-14。依据项目官方仓库、README 和公开技能文件；未安装运行竞品，也未进行解析质量、性能或召回率测试。本项目栏按维护者提供的功能范围记录，不能视为第三方测试结果。链接指向浮动主分支，后续可能变化。

## 定位比较

| 项目 | 官方资料确认的主要职责 | 与 file-to-ai 的关系 |
|---|---|---|
| [Microsoft MarkItDown](https://github.com/microsoft/markitdown) | 多格式文件转 Markdown 的 Python 工具，提供 CLI、插件及 MCP；面向 LLM 和文本分析管道。部分可选能力依赖托管服务，例如图像描述、语音转录和 Azure 文档服务。 | 更接近转换组件。file-to-ai 在转换之上组织本地资料库、检索入口和任务交付包；可以与转换器互补。不能将 MarkItDown 笼统描述为全部离线或必须使用模型。 |
| [Docling](https://github.com/docling-project/docling) | 多格式解析，统一 DoclingDocument 表示，支持 Markdown 等导出；强调 PDF 布局、阅读顺序、表格、公式及 OCR，并提供本地执行、CLI、MCP 和生态集成。 | 两者都处理多格式资料；Docling 的公开重点是解析与结构化表示，file-to-ai 的范围是转换路由后的资料组织与任务打包。未比较解析准确率。 |
| [MinerU](https://github.com/opendatalab/MinerU) | 当前官方实现已覆盖复杂文档解析及面向 agent 的文档库工作流：搜索已索引内容、缓存结果、watch/scan、按页或块继续读取和稳定引用定位符。 | 与本项目重叠较多，不能只归为 PDF 转 Markdown 工具。file-to-ai 可强调自身明确的 Markdown 索引文件约定，以及关键词、估算预算驱动的 ZIP 交付与遗漏报告；不能宣称本地索引、渐进读取或缓存是独有能力。 |
| [Repomix](https://github.com/yamadashy/repomix) | 将代码仓库打包为 AI 友好文件，支持 token 计数、包含/排除规则、代码压缩、分卷、watch 和生成 Agent Skills。 | 与本项目共享“上下文准备、筛选、打包”的目标。区别在主要输入对象与交付约定：代码仓库对比混合本地资料；具体能力仍有交集。 |
| [Anthropic document skills](https://github.com/anthropics/skills) | 公开的 DOCX、PDF、PPTX、XLSX 技能，用指令与脚本帮助 agent 读取、创建、编辑具体文档类型。 | 更接近单类文档操作工作流；file-to-ai 面向多文件集合的持续组织和任务上下文准备。两者可以串联使用。 |

## 需要特别保留的相似点

MinerU 官方 [mineru skill](https://github.com/opendatalab/MinerU/blob/master/skills/mineru/SKILL.md) 明确写出：它不是 RAG 框架或向量数据库；支持读取已缓存文档、检索已索引内容、长文档续读和页/块定位。因此，“不使用向量库”和“分层按需读取”都不足以单独构成排他性的区别。这里的模型解析/OCR也不等于生成式摘要，不应混为一谈。

Repomix 的 [Agent Skills Generation](https://github.com/yamadashy/repomix#agent-skills-generation) 已生成 `SKILL.md` 和 `references/` 下的概况、目录树、可 grep 的全文、技术栈文件；其 [Explorer skill](https://github.com/yamadashy/repomix#repomix-explorer-skill-agent-skills) 将打包与后续探索结合。不能声称“为 agent 提供多级参考文件”“关键词查找”和“token 感知”本身是 file-to-ai 首创。

Anthropic 的 [PDF skill](https://github.com/anthropics/skills/blob/main/skills/pdf/SKILL.md) 覆盖文本/表格提取和 OCR；[DOCX skill](https://github.com/anthropics/skills/blob/main/skills/docx/SKILL.md) 覆盖读取和编辑；[PPTX skill](https://github.com/anthropics/skills/blob/main/skills/pptx/SKILL.md) 提供按幻灯片提取文本及缩略图；[XLSX skill](https://github.com/anthropics/skills/blob/main/skills/xlsx/SKILL.md) 提供表格读写分析流程。这些是可参考的 agent 工具编排方式，而非统一资料库能力的完整对照。

## 本项目可以准确描述的范围

按当前功能约定，file-to-ai 将本地混合资料转换和索引组织成一套文件工作流：

- L1：`INDEX.md` 与 manifest，供文件发现和状态查看。
- L2：`SECTIONS.md` 提供章节入口和关键词搜索。
- L3：回到原文或转换产物读取内容。
- 增量缓存用于重复处理；按任务关键词选择材料，结合 token 估算预算导出 ZIP，并报告遗漏。
- 当前不使用向量库、embedding 或语义检索，不生成模型摘要；可选摘要属于抽取式内容。

这是一组具体的工作流与产物约定，不是对竞品全部能力的否定。文档未列出某功能，不能据此断言项目绝对不支持该功能。token 数应表述为估算；关键词匹配不能保证语义召回；ZIP 和遗漏报告不能保证所需证据已全部纳入。

## 可用于公开介绍的措辞

> file-to-ai 是一个面向本地混合资料的 Agent Skill 与命令行工作流。它结合多格式转换路由、可增量更新的三级文件索引，以及按任务关键词和估算 token 预算生成的资料 ZIP 与遗漏报告，帮助 agent 逐步定位和读取原文。当前检索以关键词和结构化索引为基础，不依赖向量数据库或 embedding。

相邻项目提供了成熟的转换、文档理解、代码上下文打包和文档技能实践。file-to-ai 的介绍应围绕自己的输入范围、索引约定、执行路径和交付物，避免使用“优于”“独创”“唯一”或未经测试的效果结论。
