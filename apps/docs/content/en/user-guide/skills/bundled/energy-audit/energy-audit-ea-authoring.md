---
title: "Ea Authoring — 按报告族装配能源审计报告章节并生成 Word 产物（author 角色专用）；第5章补写分析叙述、不重算数值"
sidebar_label: "Ea Authoring"
description: "按报告族装配能源审计报告章节并生成 Word 产物（author 角色专用）；第5章补写分析叙述、不重算数值"
---

<!-- This page is auto-generated from the skill's SKILL.md by apps/docs/scripts/generate-skill-docs.py. Edit the source SKILL.md, not this page. -->

# Ea Authoring

按报告族装配能源审计报告章节并生成 Word 产物（author 角色专用）；第5章补写分析叙述、不重算数值.

## Skill metadata

| | |
|---|---|
| Source | Bundled (installed by default) |
| Path | `skills/energy-audit\ea-authoring` |
| Version | `2.1.0` |
| Author | 马天远 |
| License | MIT |
| Platforms | windows |
| Tags | `energy-audit`, `authoring`, `report-assembly`, `word` |

## Reference: full SKILL.md

:::info
The following is the complete skill definition that Hermes loads when this skill is triggered. This is what the agent sees as instructions when the skill is active.
:::

# 报告编写专属知识（ea-authoring）

## 概述

本技能回答"如何写出 8 章完整、格式规范的能源审计报告 .docx"，只含报告写作/排版环节的深度知识。写作前必须先读 `_context.md` 的报告族与指南路径：

- 山东公共机构、浙江公共机构：`references/chapter-guides-1-4.md` / `chapter-guides-6-8.md`；
- 山东公共建筑、浙江公共建筑：`references/families/public-building/chapter-guides-1-4.md` / `chapter-guides-5-8.md`。

报告族只由 `base.unit_type + base.province` 决定；`indicators.json` 是下游计算产物，不能反向改选报告族。公共建筑当前只接入山东、浙江。

- 山东公共建筑沿用公共建筑章节形态，但定额只用 DB37/T 5076/5078/5079 的约束值/先进值二档；
- 浙江公共建筑饭店的 760 三档在报告中统一写约束值/基准值/引导值，
  评价采用公共机构四档短语；标准原表 3级/2级/1级只用于溯源；
- 浙江公共机构沿用公共机构章节形态，但定额只用 DB33/T 736/737/738 的约束值/基准值/引导值三档；
- 两族没有经用户审核的专属蓝本时，只按章节指南和项目数据写，禁止互借蓝本、定额或评价档位。

**正文写作由 LLM 逐章完成，本技能是唯一写作知识源。** 脚本（tools/energy_audit/）只负责采集、指标计算与图表渲染，**不写任何正文**；任何"跑脚本生成正文"的路径均已废弃（2026-09-04 定，report_generator 正文生成已退役）。

**共享核心（REQUIRED BACKGROUND）：** 8章结构、格式规范、DB37 标准等通用原则在 `energy-audit-core` 技能中，本技能不重复，写作前须先具备该核心知识。

## 最终产物

每个审计项目交付**两个文件**，缺一不可：

| 产物 | 格式 | 说明 |
|------|------|------|
| 能源审计报告 | `.docx` | 8 章正文 + 排版 + 首行缩进 + 单位名水印+页眉/页脚 + 目录（本技能主流程产出） |
| 能源审计报告 | `.pdf` | 由定稿 `.docx` 转换，**默认加盖签章** |

**命名与落盘**：`<单位全称>能源审计报告.docx` / `<单位全称>能源审计报告.pdf`，均落盘到项目 `output/` 目录。

**PDF 生成与签章**：

1. `.docx` 定稿（水印 + 首行缩进全部完成后）转 `.pdf`，走 `office_render(file_id=..., format="pdf")`（内部 `office_to_pdf`）：
   - 首选 **OnlyOffice ConvertService**（`tools/office_onlyoffice.convert_to_pdf`，远程 DocumentServer `HERMES_OFFICE_DS_URL`）
   - 回退 **COM automation**（本地 Word `ExportAsFixedFormat`，`tools/office_pdf_convert.com_to_pdf`）
   - 不用 LibreOffice。
2. **签章默认启用**：对生成的 `.pdf` 加盖签章，走 `office_render(..., seal_text=<审计机构名>)`：
   - **真实签章图**：存在 `tools/energy_audit/assets/default_seal.png` 时自动使用（真实印章 PNG，`seal_text` 被忽略）；把审计机构印章放到该路径即自动生效
   - **占位章回退**：无该图时，用 `seal_text`（审计机构名）生成红色圆形默认章
   - 盖章位置：封面底部居中（审计机构名称落款处）

## 交付后不入库（2026-10-10 用户定，原 S16a「交付后入库」废止）

**本管线生成的报告不再回灌知识库**——生成完、交付即结束，不做"自我积累"：

- 原因：原 S16a 把每次交付回灌成稿库+向量库，导致写作侧"从蓝本学写法"时**照着自己的旧稿学**，
  本管线自身的瑕疵被当成范文放大（实测：库内混入 4 份自产件，与 12 份外部样板同目录）。
- 动作：**什么都不用跑**。交付件留在 `<项目>/output/交付件/`，**不要**再执行 `sync_report_library.py --add`。
- 护栏：`sync_report_library.py --add` 与 `ingest_kb_files.py` 现会**拒绝自产件**
  （指纹：装配器水印 `EAWatermark` 或作者 `python-docx`）；确需入库（如外部送审稿）加 `--allow-self`。
- 知识库只收**外部正式报告**（他人/公司出的正式稿）；入库走 `ingest_kb_files.py` 投递或人工指定。
- 边界、验收与禁令见 `energy-audit-core/references/knowledge-base-maintenance.md`

## 何时使用 / 不使用

- ✅ 编写任意章节正文、生成/修改 .docx、排版样式、公式、图片与表格嵌入
- ❌ 数据采集、数据校验、入库 → 属于 datacollection Agent 职责（`ea-datacollection`），不要在本技能内解决。
- ❌ **default 主对话/非 author 角色**收到"编制/生成XX能源审计报告"请求 → 先加载
  `energy-audit-routing` 做**双轨分诊**（2026-09-06 定）：单项目/散单数据齐备走 **default 直跑轨**
  （脚本链直跑 + 三批写章，本技能按"卡改批"执行）；批量/多项目走 kanban 轨转 editor。
  勿跳过 routing 直接按本技能动手（本技能仅 author profile 装配 + default 直跑轨借用，
  写作前置数据必须来自上游 caliber 产出）。

## 分卡写作模式（kanban 三卡串行 / 直跑三批等价）

kanban 流水线中报告环节由 author 拆 3 张串行卡完成（2026-09-05 定，取代单卡写 8 章——单卡曾致上下文膨胀 ~50 万 token 与迭代预算耗尽 90/90）。任务卡体会指明你是第几卡，**按卡体职责写作，禁止越界写后续章节**：


> **每批开工第一步（2026-09-18 新增）**：跑 `python <skills>/ea-authoring/scripts/prepare_writing_context.py <项目名>` 生成/刷新接续契约 `<项目>/chapter_md/_context.md`，并**先读它**——它固化了唯一口径、关键数字、已落盘章节、术语与写法。每批收工后重跑一次，刷新"已落盘章节"供下一批接续。

> **每批第二步（2026-09-20 新增，同日升级为"正文注入"）：读契约的蓝本正文**——
> `chapter_md/_context.md` **第五节 5.1** 已按机构类型（法院/党政机关、医院、学校）自动
> 切入 `audit-examples.md` 对应小节的**正文**，不必再另开文件。
> **只学形态**（章节骨架/表格习惯/措辞粒度/固定表述）；里面别的项目的
> 单位名/地址/人数/面积/能耗/费用/设备/定额取值**一律不得沿用**，交付前跑
> `ea-validation/scripts/verify_variables_provenance.py`。

> **"参考什么"以 `energy-audit-core/references/WORKFLOW.md` 第六节为唯一决策表**：形态层（蓝本，人工读）/ 事实层（本项目 data）/ 知识层（本地成稿库 → 向量 → wiki → 图谱）。
> 写章节想找同类写法时：`reference_library.search_local_references(chapter, tags)`（本地、离线可用）优先，其次 `energy_audit_rag_search`；图谱输出**不是报告片段**，不得引用。
> **每查一次都要留痕（2026-09-20 新增，S14 闸门）**：往 `<项目>/chapter_md/_retrieval_log.md`
> 加一行（章 / 检索入口 / 命中来源 / 采用了什么 / 落到哪节）。**查不到也要写
> 「未命中：&lt;原因>」**——空白会被 S14 判 P0（必需章：第3、6、7章）。台账模板由契约
> 自动生成；自检命令 `ea-validation/scripts/verify_retrieval_evidence.py <项目名>`。
> **查依据/条文原文**（"这项定额出自哪一条""规范怎么要求的"）：`energy_audit_rag_search(query, kbs="standards")`
> —— 返回定额标准库 + 技术规范库的**条文**（`kind=standard_clause`）。它是**依据**，不是同类成稿：
> 可以引用条款支撑结论，**不得**照它的行文仿写报告段落（条文与报告的文体完全不同）。
>
> **写第 6/7 章另有一份现成素材（2026-09-20 接入）**：S3 产出的 `<项目>/diagnosis_chapter7_material.txt`
> （逐月/逐年异常已诊断好：问题 + 严重程度 + 推断原因/置信度 + 验证方法 + 措施及节能率）。
> 契约 `_context.md` 第六节给了条目摘要；**写 7.1 前必须打开原文**，并遵守四条纪律
> （推断原因是候选须验证 / 措施区间须对齐实际 / critical·warning 必进 7.1 / 不替代实锤类），
> 详见 `references/chapter-guides-6-8.md` 第7章 7.1 节。

| 卡 | 职责 | LLM 调用 | 写入方式 | 前置 |
|---|---|---|---|---|
| 卡1 基础章 | 封面+审计信息表、第1章（1.1~1.6）、第2/3/4章 | 1~2 次（1-2章一批、3-4章一批） | **只落 md**：`chapter_md/cover.md` + `ch1~ch4.md`；**不建 docx、不做装配** | data.json 等上游产出 |
| 卡2 数据章 | 第5章装配稿叙述补写（数值禁重算）、第6/7章 | 1~2 次（第5章叙述补写 1 次；6-7章一批 1 次） | **只落 md**：`ch5_import.md`（装配唯一输入）+ `ch6/ch7.md`；**图不手工插**——装配链按 `report_images.json` 的图注精确匹配注入 | 卡1 md 落盘 |
| 卡3 收尾章 | 第8章审计结论、附录、**收尾三项（目录域刷新／正文首行缩进／页眉文字+分隔线+水印）**、PDF+签章 | 1 次 | **只落 md**：`ch8.md` + `appendix.md` → 然后跑一次装配主链三命令（见「第 2 步」） | 卡2 md 落盘 |

**三卡铁律（防口径分裂）**：

1. 所有数值一律从 data.json / indicators.json / 装配数据源（chapter5.md → 装配稿 ch5_import.md）读取，**禁止从前序章节文本提取数值**
2. **每卡只产 md，装配只在卡3后做一次**（2026-09-22 定）：`chapter_md/*.md` 是卡与卡之间**唯一**交接物；**禁止在卡1/卡2 建 docx、逐章导入或逐卡装配**——那是 office_editor 慢路径（实测数小时 + 公式压平风险）。卡完成即 `kanban_complete`（或批间压缩上下文）再进下一卡。
3. **正文写入禁用逐段 `doc_insert_paragraph_with_text`**（2026-09-06 定：几百次 MCP 往返是纯 I/O 损耗）。主链由 `build_energy_audit_docx.py` 一次把 md 渲染为 docx，无需逐章导入；**仅备用路径（office_editor）内**才需要 `doc_insert_markdown` 整章导入 + 格式修复链（见 `references/docx-techniques.md`「md 导入与格式修复链」小节）。

## 写作主工作流（LLM 逐章写作 + 装配脚本链；office_editor 备用）

按顺序执行，禁止跳步：

### 第 0 步：加载项目数据（强制前置）

1. 调用 `tools/energy_audit/project_data.py` 的 `load_project(unit_name)` 查询当前审计项目数据。
   - 返回 `AuditProject` **dataclass**（非 dict），用 `.` 属性访问；`None` 表示项目不存在，用 `list_projects()` 确认。
   - 完整字段映射与取值规则见 `references/data-model-reference.md`，写作前必读。
2. 若返回 NULL 或缺少所需数据 → 回退流程，转交 profiles 的 datacollection Agent 获取数据。
3. 若 datacollection 仍无法获取 → **立即终止整个报告编制流程**，提示用户先完善该审计项目的数据。禁止编造数据继续写作。

### 第 1 步：分卡章节 md 生成（LLM 生成正文，禁止脚本）

按任务卡体指定的章节范围，**每一章读对应 reference 后用 LLM 撰写章节 markdown，落盘项目 `chapter_md/chN.md`**（第5章：表格/数值由 caliber 产出、`prepare_chapter_md.py` 就位为装配稿 `chapter_md/ch5_import.md`；author **在装配稿上补写分析叙述段**，数值不重算）：

| 卡 | 章节 | 参考文件 | 写法 |
|---|------|---------|------|
| 卡1 | 封面/审计信息表 | `references/chapter-guides-1-4.md`、`references/docx-techniques.md` | 模板占位注入（不落 chapter_md） |
| 卡1 | 第1章 | `references/chapter-guides-1-4.md` | 模板替换式（占位符→实际值，1.1~1.6），落 `chapter_md/ch1.md` |
| 卡1 | 第2章 | `references/chapter-guides-1-4.md` | LLM 生成 + 建筑参数表/图片，落 `chapter_md/ch2.md` |
| 卡1 | 第3章 | `references/chapter-guides-1-4.md` | LLM 生成（制度/痛点/成效），落 `chapter_md/ch3.md` |
| 卡1 | 第4章 | `references/chapter-guides-1-4.md` | LLM 生成（4.1 固定文字 / 4.2 计量配备+表4.1+图4.1 / 4.3 统计成效及问题），落 `chapter_md/ch4.md`；**只三节，无 4.4** |
| 卡2 | 第5章 | `ea-calculation`（caliber 产出 chapter5.md + 图表；装配稿 `chapter_md/ch5_import.md` 由 `prepare_chapter_md.py` 就位，见 `ea-calculation/SKILL.md`） | **在装配稿上补写分析叙述段后落 md（不导入 docx），数值禁重算**（5.2 四段式 / 5.4 规则段+逐品种推导）；**5.3 的定义段、公式符号、式中变量说明、标准注、用能人数说明、表后结论句已由 caliber/chapter5_agent 按 chapter5_53_templates.py 确定性生成并逐字锁定，author 不得改写/补写/删减/重排**（ea_docx_asserts.py::ch5_53_template 阻断级校验）；计算与写作口径见 `ea-calculation/references/chapter5-spec.md` + `chapter5-templates.md`（author 已装配该技能供只读引用，**禁止运行其 scripts/ 重算任何数值**） |
| 卡2 | 第6章 | `references/chapter-guides-6-8.md` | LLM 生成（分系统详述），落 `chapter_md/ch6.md` |
| 卡2 | 第7章 | `references/chapter-guides-6-8.md` | LLM 生成（问题-措施映射），落 `chapter_md/ch7.md` |
| 卡3 | 第8章 | `references/chapter-guides-6-8.md` | 聚合复用第5/7章结论，落 `chapter_md/ch8.md` |

**LLM 调用批次**：卡1 分 1~2 次（1-2章一批、3-4章一批）；卡2 分 1~2 次（第5章装配稿叙述补写 1 次；6-7章一批 1 次）；卡3 分 1 次（第8章）。每批 prompt 内嵌该批章节的格式规范摘要（防长输出后半段丢格式）。批内各章分别落盘。

> **本批读哪份指南（2026-09-18 合并后）**：卡1（批1）→ `references/chapter-guides-1-4.md`；卡2/卡3（批2、批3）→ `references/chapter-guides-6-8.md`。两份文件开头都有"章节索引"表，先看索引再读对应章一节。

**第6章参考文件**（2026-10-21 重构，唯一权威）：

- `references/chapter-guides-6-8.md`《第6章 主要能源资源利用系统分析》：
  6.1 用电（（1）~（n）动态系统）/ 6.2 用水 / 6.3 用热 / 6.4 用燃气 / 6.5 其他用能 / 室内环境（按条件）。
- 结构、编号、设备表、图注、禁词、缺数据口径全部以该指南为准。

第6章章节号口径（2026-10-21 用户定）：章标题"第6章 主要能源资源利用系统分析"；6.1 内用（1）（2）…编号，系统名不进目录。旧 R7 口径（6.1 系统运行 / 6.2 设备统计 / 6.3 运行评价）已废止。

### 第 2 步：Word 组装

> **主链（2026-09-17 起）＝装配脚本链**：`build_energy_audit_docx.py`（一次构建：封面/信息表/目录/8章/附录/页眉水印页脚）→ `finalize_energy_audit_pdf.py`（Word COM 刷目录 + 导出签章 PDF）→ `ea_docx_asserts.py`（交付断言）。见 `energy-audit-report/references/script-assembly-chain.md`。实测单份 ≈30 秒（不含写章）；法院 45 页终稿对照文本 diff=0。
> **以下 office_editor 步骤降为备用路径**（存量报告定点修改、脚本链不适用时应急）。

#### 备用路径：office_editor 逐章导入 + 格式修复链

章节 md 用 **office_editor 工具集**以 `doc_insert_markdown` 整章导入 .docx（**禁用逐段 `doc_insert_paragraph_with_text` 写正文**，2026-09-06 定）：

1. 卡1：`office_create(doc_type="doc", file_path="<绝对路径>/<项目名>能源审计报告.docx")` → `file_id`；卡2/卡3：`office_open(file_path="<绝对路径>")` 接续
2. `office_edit(operation="doc_insert_markdown", arguments={"idx": <文档末尾位置>, "markdown": <章节 md 全文>})` 整章导入（**operation 是 MCP 操作名**，不是自定义方法名）：
   - idx 用 `doc_get_last_operable_pos().position`（勿硬编码大数）
   - 每章 1 次调用；表格随 md 表格语法一起导入，大表可用 `doc_insert_table_by_csv`
   - 第5章用装配稿 chapter_md/ch5_import.md（author 已补写分析叙述段）直接导入
   - 图片仍单独 `doc_insert_image` 嵌入（第2章建筑图/第3章管理文件·荣誉证书/第4章计量器具照片/第6章设备照片），图注用 md 段落写入
   - 封面/审计信息表维持模板占位注入
3. **格式修复链（每章导入后或每卡导入完成后统一跑）**：md 导入的默认样式 ≠ 格式规范，按序修复——操作序列与参数见 `references/docx-techniques.md`「md 导入与格式修复链」小节：
   - `doc_get_outline` 定位标题/表格 → `doc_modify_paragraph` 批量设 Heading 样式 → `doc_update_text_property` 批量设宋体/字号/加粗 → `doc_set_table_properties`/`doc_set_table_layout` 批量设表格格式
   - 此修复链是**固定操作序列**（author 调用 office_editor 工具），不是脚本，不触红线4
4. `office_save(file_id=..., save_path="<绝对路径>")` 落盘（高层参数是 `save_path`，handler 内部映射为 editor_sdk 的 `file_path`）
5. **正文首行缩进（强制）**：对刚保存的 .docx，用 **`office_cli_command`（officecli）** 给正文自然段设 `firstLineChars=200`（可加 `firstLineIndent=24pt`）。做法见 `references/docx-techniques.md`。禁止 python-docx。标题/表题/图注/单元格/列表不缩进。无缩进不得交付。
6. **加水印（强制）**：注入被审计单位名称水印，再预览。做法见 `references/docx-techniques.md`。无水印不得交付。
7. 排版预览用 `office_preview`；确认引擎用 `office_status`

**附录编写（office_editor 路径；主链走脚本渲染 appendix.md，2026-09-17）**：附录 7 个固定清单——附录1 建筑基本信息及设备统计表（每栋建筑一张表，表1起；字段清单见 `references/chapter-guides-1-4.md` §7 v4.0）/附录2 建筑能耗数据信息表（每年一张表，表1起）/附录3 能源计量器具配备情况表（表1）/附录4 室内环境测量与室内空气质量评价说明（无实测则写说明文字，有实测则写表1）/附录5 空气质量判定方法（表1 A/B/C/D）/附录6 室内空气质量指标及要求（表1）/附录7 各种能源折标准煤参考系数（表1）。**有发票照片时**在附录3 前插入"电费水费油费燃气费充值发票"附录，后续序号顺延。用 `office_cli_command` 追加——`add ... --type paragraph --prop style=HeadingN/--type table` + `set ... --prop text/width`，格式 Table Grid、12pt 宋体居中、行高 1.01cm。**标题格式对齐正式报告**：第8章后先加"附录："总目录页（H1 样式但宋体12pt 不加粗 + Normal 清单逐条列"附录N：名称"），各附录标题用 **H2 宋体14pt 加粗、中文冒号**（`附录1：建筑基本信息及设备统计表`，不是空格）。**附录内表格标题统一写 `表N 表名`：每个附录从表1重新计数，不写"附表"或附录号，不使用 `表1-1`、`表1.1`，也不跨附录连续编号。** **本路径禁用 python-docx**（脚本装配链不受限）。清单与数据来源详见 `energy-audit-report/references/script-assembly-chain.md`。附录4 如有室内环境测量表的附件图片则展示。

> **附录2 专项（2026-09-28 用户定）**：附录2 是 7 列表——`月份｜水量(m³)｜水费(元)｜水单价(元/m³)｜电量(kWh)｜电费(元)｜电单价(元/kWh)`，12 月 + 合计行（单价列写"—"）；该年有逐月天然气时可追加 1 列。
> **尾差口径（2026-09-29 用户定，选项 C）**：逐月明细（元）与年度登记值（万元）精度不同，**合计行一律取年度登记值，尾差调进 12 月**（实测最大 7.00 元）。生成/自检用 `energy-audit-report/scripts/build_appendix2.py`（`--check` 只校验），**改了费用或用量数据后必须重跑**。
> **整节用 A4 横向页，且只有这一处横向**（其余章节与附录保持纵向；装配器在 `## 附录2：` 前插横向分节符、在下一个 `## 附录N：` 前切回纵向，**写作侧不用管纸张**）。
> 表题固定 `表N XXXX年逐月能源资源消耗及费用统计表`（N 为本附录内顺序，从1起）；数据 = 用量 `energy_yearly[].monthly_*` + 费用 `energy_yearly[].monthly_*_cost`（元），单价现算（保留 2 位）；
> **合计必须与第5章费用表及年度用量一致**。列序与横向规则见 `energy-audit-report/references/script-assembly-chain.md`；自检项 `apx2_landscape` / `apx2_table`。

**引擎与回退**：
- 首选 **editor_sdk**（本地二进制，MCP 协议）：`office_edit` 的 199 个 MCP 编辑操作全可用。
- **editor_sdk 缺失**（`office_status` 报不可用）→ officecli 回退：MCP 操作**不会自动翻译**，须改用 `office_cli_command` 工具按 officecli 原生语法（`add <file> /body --type paragraph --prop text="..."` 等）编辑，能力受限。

**坑位（勿回退）**：
- `office_edit` 的 operation 必须是 MCP 工具名（如 `doc_insert_text`）；把工具名直接当 method 会报 `-32601 Method not found`。
- `office_save` 传 `save_path`（高层工具参数），不要直接传 `file_path` 之外的字段。
- 既有 .docx（如已生成的报告含第2章图片/表格）用 `office_open(file_path)` 打开后，对占位/待修段落做**定点 `office_edit`**，不必全文重建。

### 第 3 步：图表嵌入（脚本渲染，禁止 LLM 画图）

第5章图表（流向图/饼图/趋势图）由 caliber 用 `chapter5_agent.py` 一次生成 PNG、图注和 `chapter5_figures.json`；主链装配器按该清单注入，author 不得自绘、重算或手写第5章 `report_images.json` 条目。author 补完 `ch5_import.md` 后、装配前必须运行
`ea-authoring/scripts/prepare_chapter5_figures.py <项目名>`，把可信图5条目同步进 `report_images.json` 并写入 SHA-256。默认策略下缺图/哈希/图注异常只登记到 `chapter5_figure_issues.json` 与 `missing_items.json`，不覆盖成旧图；装配器在 Word 中写红色“暂缺”说明并继续。只有最终严格审核才加 `--policy strict` / `--figure-policy strict`，由 exit 2 阻断。

## 排版技术

| 技术 | 参考文件 |
|------|---------|
| office_editor 工具集 | 见「Office 编辑（office_editor 工具集）」节 |
| OMML 公式（doc_insert_math 原生路径） | `references/docx-tools.md` |
| OfficeCLI 集成 | `references/docx-tools.md`（目录/页眉页脚，python-docx 的替代工具；⚠ equation 元素不支持分式，第5章公式禁用） |
| Word 生成技巧 | `references/docx-techniques.md` |
| 正文首行缩进 2 字符 | `references/docx-techniques.md`（落盘后、加水印前必做） |
| 项目名称水印（OnlyOffice 兼容） | `references/docx-techniques.md`（落盘前必做） |
| 辅助视觉（图片识别：设备铭牌/仪表/图纸） | `energy-audit-core/references/deployment-ops.md`《辅助视觉模型配置》一节（2026-09-18 合并） |

## 架构与历史参考

| 文件 | 内容 |
|------|------|

## 关键规则（红线）

1. **第6章结构（2026-10-21 重构）**：6.1 用电（（1）~（n）动态系统）/ 6.2 用水 / 6.3 用热 / 6.4 用燃气 / 6.5 其他用能 / 室内环境（按条件生成）；结构、编号、表图、禁词一律以 `references/chapter-guides-6-8.md`《第6章》为准。
2. **第4章 4.2 计量配备判定、4.3 统计成效及问题、第7章问题必须从实际数据推断**（基于 `proj.metering` / `proj.equipment` / `proj.buildings`），禁止写虚假问题；已采集的独立计量禁止再向用户索取，只有当相关数据缺失的时候才可向用户询问。
3. **格式规范**：H1宋体15pt居中 / H2宋体14pt / H3宋体12pt / 正文12pt宋体+TNR、1.5倍行距、两端对齐、**首行缩进2字符**。细则见 `references/docx-techniques.md`。
   **图表规范（2026-09-20 定；照片类 2026-10-13 补，照片事实目录 2026-10-22 接入）**：正文每张表必须有 `表X.Y 标题` 行（章内连号）；附录每张表必须有 `表N 标题` 行（每个附录从表1重新计数）。两类表题均独占一行、紧邻表格上方；每张图必须有 `图X.Y 说明（单位：xx）` 图注并与 `report_images.json` 的 caption 逐字一致——**缺表题会被 V3 记 P2**。第5章图注只能来自 `chapter5_figures.json`，装配稿使用裸图注行（禁 `![图5...]()`），并由 `prepare_chapter5_figures.py` 只重建可信图5清单；缺图时 Word 写红色“暂缺”说明，V3 记 P1 不阻断。`chapter5_figure_issues.json` 记录技术问题，`missing_items.json` 记录业务缺项。**照片类图注不写"（单位：xx）"、编号一律用点号**：2.1 写 `图2.1 {单位简称}单位整体外观`，2.2 图区写 `图2.N {楼名}总体外观`，第3章写 `图3.N {照片说明}`（管理文件截图放 3.2 末、荣誉证书放 3.3 末），第4章在 4.2 表4.1 后写 `图4.1 计量器具照片`（图注须与照片内容相符）。**写章前**先跑 `prepare_report_photos.py <项目名> --catalog-only --vision`，再读 `_context.md` 的“照片事实目录”；只有 `核验状态=pass` 才能写图片内可见的品牌、型号、灯型或证书名，否则只能用数据库绑定支撑的中性图注。**章节 Markdown 写完后**再跑 `prepare_report_photos.py <项目名>` 归置副本与清单；author 只写图注行，不手工复制照片、不手写清单条目。孤立副本先用 `--prune report` 查看，确认后再用 `--prune apply` 移入项目回收区；归置告警未清或清单缺失时禁止 apply。第3章证书采用“数据库名称/年份/file_id 唯一绑定 + `deepseek-flash` 视觉复核”：歧义停止配图；视觉冲突默认保留数据库候选并告警，`--certificate-policy strict` 才排除；API 不可用时保留确定性候选并提示，不凭文件顺序猜图。第6章按 `equipment[].img_fields[].ids[]` 逐附件建立槽位；一个字段有两个附件就写两条连续图注。动力、特殊设备以及公共建筑四类供暖空调来源（冷热源、输配、末端、冷却塔/空调系统补水装置）都从数据库反向检查配图，Markdown 设备表漏写设备不能成为免检理由。公共建筑四类来源按“冷热源→输配→末端→冷却塔/补水装置”排列，燃气/燃油型冷热源照片仍归 6.1；公共机构燃气路由不变。缺本地文件只告警并继续装配。
4. **禁止用脚本生成正文**：`report_generator.py` 的正文生成（build_chapter1~8）已于 2026-09-04 退役，任何"调用脚本出正文"的做法都是错的；正文只能由 LLM 按本技能逐章写。
5. **落盘前必须有项目名称水印**：文案用 `proj.base.unit_name`，写入各节**页眉 DrawingML**（`behindDoc=1`）。禁止 VML `textpath`。细则见 `references/docx-techniques.md`。
6. **落盘后、加水印前必须有正文首行缩进**（office_editor 路径）：用 `office_cli_command` 只给正文自然段设 `firstLineChars=200`（可加 `firstLineIndent=24pt`）。**python-docx 禁令适用域 = office_editor 路径内**（2026-09-17 方案确认，脚本装配链自带缩进、不受此限）。禁止全角空格假装缩进，禁止给标题/表题/图注/单元格/列表缩进。细则见 `references/docx-techniques.md`。
7. **页眉必须：单段落文字（单位全称+两空格+"能源审计报告"，右对齐宋体10.5pt）+ 下方分隔线**。分隔线用 `officecli set <docx> /header/p[N] --prop pbdr.bottom=single\;6\;000000`（或 OOXML `<w:pBdr><w:bottom w:val="single" w:color="000000" w:sz="6"/></w:pBdr>`）。交付前 `officecli get <docx> /header` 自检：单段落、`pbdr.bottom=single`、无重复单位名。细则见 `references/docx-techniques.md` 页眉小节。

## 常见错误

| 错误 | 后果 | 正确做法 |
|------|------|---------|
| 脚本链可用时仍走 office_editor 逐操作装配 | 慢（数小时）+ 编辑器 bug 面（公式压平/表格复制） | 默认走**装配脚本链**（`build→finalize→asserts`，见 `energy-audit-report/references/script-assembly-chain.md`）；编辑器仅备用 |
| Word COM 传相对路径（收尾/转换） | 报"找不到您的文件"（按 Word 自身工作目录解析） | COM 一律**绝对路径** |
| 数据缺失时编造内容继续写 | 报告含虚假数据，审计无效 | 走"输入内容"回退流程，仍缺则终止并提示用户 |
| 调用脚本（report_generator 等）生成正文 | 正文无泛化能力，换项目即失效 | LLM 逐章按 references 写作（红线4） |
| 逐段 `doc_insert_paragraph_with_text` 写正文 | 几百次 MCP 往返，纯 I/O 损耗（单报告 30-60 min） | `doc_insert_markdown` 整章导入（仅图片/占位替换/封面表例外，铁律4） |
| md 导入后不跑格式修复链 | 标题/表格样式不符格式规范（非宋体15pt/12pt 等） | 按 `docx-techniques.md`「md 导入与格式修复链」逐项修复 |
| 第4章已有独立计量仍问用户 | 与 data.json 矛盾或漏写已计量设备 | 4.2/4.3 先算 `has_ok`/`has_no`，见 `chapter-guides-1-4.md` |
| 第7章凭经验罗列通用问题 | 与实际数据矛盾 | 仅从 metering/equipment/building 字段推断（红线2） |
| 使用"OfficeCLI"独立工具编辑 | 工具已废弃/不指向正确引擎 | 用 `office_editor` 工具集（office_edit 走 editor_sdk MCP；officecli 回退走 `office_cli_command`） |
| `office_edit` 把操作名直接当 method | `-32601 Method not found` | operation 用 MCP 工具名（`doc_insert_text` 等），走 `tools/call` 格式 |
| `office_save` 传非 `save_path` 字段 | editor_sdk 的 `save_file` 认 `file_path` | 高层工具统一传 `save_path`，由 handler 映射 |
| 落盘无水印或用 VML `textpath` | OnlyOffice 不显示；再保存会破坏 Word 水印 | 页眉 DrawingML，文案 `proj.base.unit_name`（见 `docx-techniques.md`） |
| 水印写成 `proj.base.name` 或正文灰字 | 文案带「能源审计」后缀 / 破坏排版 | 只用单位全称；注入页眉，不进正文 |
| 插入段落不设首行缩进 | 正文顶格，不符合报告体例 | `office_save` 后用 `office_cli_command` 按 `docx-techniques.md` 批处理 |
| 给标题/列表/表题/单元格也缩进 | 标题不顶格、列表错位 | 只缩进正文自然段；例外见格式规范 §五 / §七 |
| 用全角空格假装缩进 | 复制/再排版会乱，不是真正的段落格式 | `officecli set`：`firstLineChars=200` |
