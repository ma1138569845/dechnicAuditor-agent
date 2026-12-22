# fixes
> 本文并入 `audit-info-tables-fix.md`、`collector-chain-fixes.md`（2026-09-18 瘦身合并第 5 组，原文件已归档至 `_archive/2026-09-18/energy-audit-report-qa/references/`）；内容逐字保留，仅统一标题层级。

---

## 审计信息三张表修复根因链（原 audit-info-tables-fix）

修复完成态：Agent 生成 docx 的三张表与正式版逐字段一致（机构信息 4 字段 / 审计组 4 人 / 配合 1 人）。

### 数据层（DB）

- 审计组/配合人员直接插表（不依赖 system_users）：
  - `ts_project_audit_user`：name/position(组内职务)/degree/qualifications/major/project_id
  - `ts_project_audited_user`：name/position(职务)/department/sex/group_position(组内职务)/project_id
  - project_id 取 `find_project_by_name` 命中的记录（get_institution_project 过滤 deleted=0、ORDER BY create_time DESC → rows[0]）。烟台法院有效记录 2087807622972936194；同单位 3 条记录里 deleted=1 的是旧测试记录，勿挂
  - id 生成：查 `COALESCE(MAX(id),0)` 后 +1..N 递增即可（应用层雪花 ID 不会冲突）
- 审计机构真实信息不补录（用户决策）：每次生成走提问流程

### 模型层（tools/energy_audit/project_data.py）

- `ProjectBase` 新增：audit_org_name / audit_org_address / audit_org_contact / audit_org_phone / audit_org_contact_hint / audit_org_phone_hint
- 新 dataclass：`TeamMember`（role/name/education/certification/major）、`CoopMember`（role/dept/name/gender/position）
- `AuditProject` 新增：audit_team: List[TeamMember]、cooperation: List[CoopMember]

### 采集层（pg_collector.py / pg_query.py / energy_audit_tool.py）

- `PgDataQuery.get_register_info(credit_code=None, dept_name=None)`：ts_register_dept 按 credit_code 精确 / dept_name ILIKE，ORDER BY update_time DESC
- `_collect_from_pg_impl`：项目装配后按 project_id 查 get_project_dept（ts_project_dept）→ audit_org_name/address/contact/phone；名称/地址缺省时兜底 get_register_info(dept_name=audit_dept_name)；负责人/联系方式仅 ts_project_dept 一源（2026-09-03）_hint/audit_org_phone_hint；无注册记录时 audit_org_name 兜底取 audit_dept_name
- 人员映射（author 写作取值键）：
  - audit_user: position→role、name→name、degree→education、qualifications→certification、major→major
  - audited_user: group_position→role、department→dept、name→name、sex→gender、position→position
- `build_and_save_project`：base 装配 audit_org_*（contact/phone 只从 Excel/用户侧 resolve，PG 无最终值）；audit_team/cooperation 用 `_dataclass_from_dict` 构造
- energy_audit_tool 展示键：team=name/role/certification，audited=name/role/dept/position（旧键 qualification 已废）

### 写作层（author 审计信息表写作）

```python
'institution': {
    'name': b.audit_org_name or b.auditor,   # 审计机构，非被审计单位！
    'address': b.audit_org_address,
    'contact': b.audit_org_contact,
    'phone': b.audit_org_phone,
},
'team_members': [{'role': m.role, 'name': m.name, 'education': m.education,
                  'certification': m.certification, 'major': m.major} for m in project.audit_team],
'cooperation': [{'role': c.role, 'dept': c.dept, 'name': c.name,
                 'gender': c.gender, 'position': c.position} for c in project.cooperation],
```

删除硬编码占位 `[{'role':'待补充',...}]` 与 `{'role':'配合人员',...}`。

### 校验层

- `tools/energy_audit/data_check.py` check_completeness：
  - institution 逐字段查空/占位（address/contact/phone → "审计机构信息表：xxx（缺失或占位）"）
  - team/coop 改为**逐人检查 name 非空非【待补充】**（不再只查列表非空——占位列表恒通过）
- datava V1 `mode_data_check.py`：
  - project_to_report_data 的 team_members 取 `raw['audit_team']`（原错映射 `base.project_manager`——该字段不存在，恒缺失）
  - institution 补 address/contact/phone 映射
  - 严重级别："审计组人员" P2→**P1**；新增 "审计机构名称" P0、"审计机构" P1、"配合人员" P1（关键词优先匹配，长词在前）
- datava V3 `mode_report_review.py` check_tables_and_placeholders：占位符扫描 full_text 合并表格单元格文本（`b.obj.rows[].cells[].text`，Block 的表格对象在 `.obj` 不在 `.table`）→ 表内【待补充】报 P0
- `tools/energy_audit/report_qa.py` 同样把 doc.tables 单元格并入 full_text

### 验证方法

- 采集冒烟：`collect_from_pg("烟台经济技术开发区人民法院")` → found.team_members 4 人 / audited_users 1 人 / project.audit_org_name 有值、address None（提问触发点）
- 装配冒烟：`load_project` 后核对 audit_info_tables 三张表数据源有值；模拟用户补全 audit_org_* 后 author 按 office_editor 写表 → docx 表#0-2 与正式版逐字段一致
- V1 校验：project_to_report_data + check_completeness → 有人员时只报审计机构 3 项 P1（人员不再误报）；构造占位 team_members → 报"审计组人员名单"
- V3 校验：对含表内【待补充】的 docx → 报 V3.STRUCT.PLACEHOLDER P0（计数含单元格）
- 回归：repo `tests/tools/energy_audit/`（123 passed）；`ea-validation/scripts/tests/test_datava.py`（73 passed，**断言已更新**：审计组人员缺失 SEV_P2→SEV_P1，新增审计机构/配合人员 P1 断言）

### 同步注意

- **datava 技能单源发布**：repo `skills/energy-audit/ea-validation/` → `scripts/sync_ea_skills.py`（矩阵：ea-validation→datava）→ `profiles/datava/skills/energy-audit/ea-validation/`；回归测试跑 `ea-validation/scripts/tests/test_datava.py`。
- 历史：旧命名 `data_validation` 的副本曾在 `D:\所有的Agent\正式\datava\skills\` 存在（该目录目前在磁盘上仍有残留，不纳入现行发布链；2026-09-17 已定：维持现状、勿动）
- datacollection SOUL.md 数据模型说明已加 audit_org_*/audit_team/cooperation 与采集规则（ts_register_dept 提问兜底）
- energy-audit-imitate SKILL.md spec 示例已加 audit_info_tables 字段说明（repo 权威源 → 同步各 profile）

---

## 采集链路修复记录（原 collector-chain-fixes）

修复 DB + skill 口径后跑 `data_collection_cli.py` 复验，又暴露 10 个 repo 工具链 bug。
每个条目 = 现象（data.json 里的异常）→ 根因 → 修复点。未来对照核查时直接拿现象查 data.json。

### 能耗解析（pg_collector._collect_from_pg_impl 能耗段）

1. **费用全 0**：费用记录（data_type=2）的 `real_value` 恒为 0（只有 `total_value` 有值），
   但解析用 `unit_total_value`（=real_value）→ 全部 0。实物量（dt=1）恰好 real=total 所以对。
   → 费用取 `building_total_value`（=total_value），/10000 转万元。
2. **气费缺键**：cost_map 只有 电/水/热力/柴油/汽油，缺 `天然气`/code `25` → 气费 0。
   → cost_map 补 `'天然气': 'natural_gas_cost_wan', '25': 'natural_gas_cost_wan'`。
3. **热费/油费未解析**：供热费用 data_type=7、交通费用 data_type=8，原代码只有 dt==1/2 分支 → 0。
   → 加 `elif dt == 7 and field=='heating_energy_heat_gj': cost=building_total_value/10000`（同 dt=8 汽油）。
4. **汽油 t→kg 未换算**：dt=5 汽油 DB 单位是 t，petrol_kg 直接取 → 差 1000 倍。
   → `* 1000`。

### 结构/装配（pg_collector 装配段）

5. **energy_monthly 空**：逐月数据只在 energy_yearly[year]['monthly_electricity_kwh']，
   AuditProject 顶层 energy_monthly 未生成。→ `_expand_energy_monthly()` 从 merged energy_yearly 展开 36 行。
6. **auditor 测试值**：PG ts_institution_project.audit_dept_name='同方德诚测试公司-1' 直接落入 base。
   → `_resolve_auditor()`：含"测试"→ 默认'同方德诚（山东）科技股份公司'。
7. **人数 300（默认值）**：people_count 只 resolve Excel/default，未接 PG scene。
   → impl 把 `scene.work_staff` 放 found['people_count']，build 时加入 resolve 链（351）。
8. **BuildingInfo 拒收 build_img**：采图时把 build_img 传给 BuildingInfo（无此字段）→ TypeError。
   → build_img 单独放 found['building_images']，图片段从这里读。

### 设备/指标/渲染

9. **设备功率单位默认 kW**（"40kW 面板灯"的 repo 侧根因）：`_fmt_device` 无 power_unit 列/值时默认 'kW'，
   但 DB 照明/办公表 power 存 W 数值。→ `_default_power_unit(category)`：照明/办公→'W'，
   空调/动力/热水器→'kW'；表有 power_unit 列时优先读列。
10. **indicators.py 内置定额值错**：government 内置 12.8/8.8/6.0、45/35/25、800/600/400（
    与交付报告 20.0/11.9/6.5、67.4/39.5/20、1197.8/781.0/453.7 完全不同）。
    → 改 _DEFAULT_BENCHMARKS['government'] 为互证口径，注明来源。
11. **format_collection_report 渲染 dict 异常**：能耗异常是 str 列表、功率异常是 dict 列表，
    渲染只适配前者 → 输出 "…年 {能源}"。→ 渲染按 `a.get('说明')` 兜底。

### 功率校验分档规则（data_collection_cli.detect_equipment_power_unit_issue）

- TINY_CATS={照明,办公}、TINY_NAMES=(灯,电脑,台式机,云桌面,打印机,复印机,电开水器)：spec 含 kW 且功率>5 → 报警
- MID_NAMES=(电梯)：>100 kW 报警
- 首版统一 100kW 阈值误判（40kW×224 面板灯不触发），必须分档。
- 电梯 120kW：两层根因——(a) 设备分类表也有版本机制，原 _get_device_by_table 无归一 → 设备清单 3 条重复电梯（草稿+PL0401/0402），已修（device_name+power+power_unit 分组，草稿优先）；
  (b) 用户在平台把电梯改 12kW，**只落在草稿版本**（is_draft=1），正式版本 PL0401/0402 仍是 120。
  → 2026-09-04 起版本归一改**草稿优先**：归一后取草稿 12kW（正确新值）；正式版本仍 120 属旧快照，
     需提示用户发布/同步正式版本，避免后续指定版本号取数时回退旧值。
- pg_query.connect() 必须 autocommit=True（否则异常回退查询因事务 aborted 再报 InFailedSqlTransaction，回退分支失效）。

### 供暖电耗数据链路（已闭环，2026-09-02）

- 指标公式已含剔除逻辑（`(electricity_kwh - heating_energy_kwh) × 0.31`）。
- **DB 挂法（用户已录入法院三年值）**：energy_main `data_type=4 + energy_code=45（电）
  + energy_unit=kWh` = 供暖电耗（与 dt=4 热力 GJ 按 code 区分）。2023/2024/2025 =
  159682.5 / 120075 / 78210 kWh。
- **取数链路已打通**（原缺陷：DB 无记录 + pg_collector 从不传 heating_energy_kwh →
  恒 0，预计算偏高 13.27 vs 正确 12.27）：pg_collector 能耗段加
  `dt==4 and field=='electricity_kwh' → yearly_map[year]['heating_energy_kwh']`；
  project_data.EnergyYearly 加 `heating_energy_kwh: float = 0` 字段（_merge_energy
  的 `EnergyYearly(**merged)` 自动带入）；indicators.py
  energy_yearly_to_yearly_energy_data 补传 `heating_energy_kwh=`。
- 验收：data.json 三年 heating_energy_kwh 与正式版一致，2025 非供暖能耗
  = (1040085−78210)×0.31/24300 = 12.27 ✓。
- 注意：用户平台录入的供暖电耗是草稿（is_draft=1）；该业务键组内无正式版本时
  草稿优先可被取到；该业务键无草稿时取 version_code 大者正式版。QA 时
  对比草稿与正式版本值（不一致以账单为准并告警）。

### 供暖电耗缺失检测与提示（2026-09-02 追加）

- `detect_heating_electricity_missing(pg_result)`（data_collection_cli.py，已接入 anomalies）：
  项目有供暖（热力 GJ/供暖费/heat_pay_type/heat_price 任一存在）但逐年
  heating_energy_kwh 全 0 时输出"提示"级告警——指标计算前须由用户提供或按循环泵
  测算，禁止用 0 代入。法院已录数据 → 不触发（"无数据异常"）。
- 供暖信息缺失提示原为捆绑条件 `if not scene.heat_day` → 报"供热面积/供热天数/热价
  未记录"（heat_price=89.61 有值时也误报热价缺失）→ 改为逐项检查拼 missing 项。
- （已并入）ea-calculation/references/chapter5-spec.md《写作逻辑与计算三铁律》口径铁律追加：预计算 indicators 的 heating_energy_kwh 缺失时
  按 0 计入属"未剔除口径"，author 写 5.3 不得直接引用预计算值。
- **审计机构取数口径变更（2026-09-02 用户确认"DB 数据为准"）**：audit_org_contact/phone
  从 project.audit_dept_person/audit_dept_tel 直接采用（不再强制向用户提问）；
  get_institution_project 的 SELECT 需含这两列（历史上未查 → 空）。机构名称含"测试"
  时过滤，取 ts_register_dept（注册单位表，勿用 ts_register_info）同品牌（德诚）
  不含"测试"的最新记录。ts_register_dept 现有正式记录（2026-09-02 用户录入）：
  同方德诚（山东）科技股份公司 / 山东省济南市历下区鲁商国奥城5号楼23楼 /
  吕晓晗 / 15628998185——机构名称/地址/负责人/联系方式均可从 DB 直接取到，
  不再出现地址为空。

### 2026-09-21 三项收口（烟台法院实战验收暴露）

1. **供暖热价落到 data.json（采集链缺口 D9）**
   - 现象：`ts_institution_scene` 的 heat_pay_type/heat_price/measurement_price/
     heat_area/heat_day 在 pg_collector 里**只用于拼"供暖信息未记录"提示**，
     从来不进 `result['found']['metering']`；`MeteringInfo` 也没有这些字段。
     结果：报告 2.2 表2.1「冬季供暖热源」的热价（89.61 元/GJ）没有数据来源，
     只能凭蓝本记忆写，变量闸门记成"未在本项目数据源找到"（P1）。
   - 修法：`pg_query.get_institution_scene` SELECT 补 `measurement_price`；
     `pg_collector` 的 metering 增加 `heat_pay_type/heat_price/heat_measurement_price/
     heat_area/heat_day`；`project_data.MeteringInfo` 增同名字段（有值才落）。
   - 取值链（唯一）：`ts_institution_scene → pg_collector → data.json.metering.heat_*`
     → 2.2 表2.1 / 5.2.3 / 6.1.1；`prepare_writing_context.py` 新增「供暖与热价」小节
     把 7 个供暖口径值写进写章契约。
   - 实证：烟台法院 `heat_price=89.61 元/GJ`、`heat_pay_type='按计量表缴费'`（5 个版本一致，
     `heat_area/heat_day/measurement_price` 为 NULL）。
2. **契约"缺锚点"误报（判据分叉 S13）**
   - 现象：`verify_benchmark_sources.py` 判"可溯源（通过）"，而
     `prepare_writing_context.py` 只看 `benchmark["锚点"]` 是否非空 → 每批写章都告警
     "以下指标的定额值缺原文锚点"（5 项全报）。
   - 修法：`prepare_writing_context.py` 增加 `norm_std/load_std_anchors/resolve_anchor`，
     口径与 verify 脚本对齐（`bench.锚点` 优先，否则按 (标准号, EXPECTED_TABLE[指标])
     在 standards-values.md 定位）；只有真缺才告警，否则打印 ✅。
3. **入库脚本"成功却 exit=1"（P5）**
   - 现象：`ingest_kb_files.py` 打印 `✓ 向量化完成…` 在 GBK 控制台抛
     UnicodeEncodeError → exit=1 → S16a 被上层判为失败。
   - 修法：`ingest_kb_files.py` / `sync_report_library.py` / `verify_knowledge_assets.py`
     在 import 时做 `_utf8_stdout()`（reconfigure utf-8 + errors=replace）。

### 2026-09-22 床位 + 用能人数口径接入（采集链缺口 D10）

**（同日追加）用能人数四要素接通**（用户口径：医疗机构用能人数 = 在岗在编 + 各类编外 + 门诊人数 + 床位数）：
- 关键发现：`ts_institution_scene` 里**门诊人数字段叫 `clinic_num`**（列注释"门诊人数"）——
  此前几轮只搜 `staff/flow` 关键词，漏了 `clinic`，一度误判"门诊量 DB 无字段"。
- 改动：`pg_query.get_institution_scene` SELECT 补 `logistics_staff / clinic_num / flow_staff`；
  `pg_collector` 场景块落 `found['staff_parts']`（在岗/编外/门诊/床位/流动 五值）；
  新增 `_pg_people_count()`：**医疗机构 people_count = work_staff + logistics_staff + clinic_num + bed_num**，
  其他机构类型当时仍取 work_staff（2026-12-17 已补为 work_staff + logistics_staff）；
  `ProjectBase` 增 `work_staff/logistics_staff/clinic_num/flow_staff` 四字段（分项落 data.json 可审计）。
- 实证（中医医院）：在岗 300 + 编外 50 + 门诊 470 + 床位 260 = **1080**（此前人工填 820；
  若按旧行为"只取在岗"则为 300 → 人均综合能耗虚高约 3.6 倍，评价会从"低于约束值"翻成"高于约束值"）。
- 口径依据：`ea-calculation/SKILL.md` 指标表 + `standards-values.md`《医院用能人数计算规则》；
  严格式还含"床位占用比例""年门诊人次/365"，DB 无列 → 采集侧等价要素求和，报告按此口径表述。
- 未纳入：`flow_staff`（流动人员数量）已采集但不计入当前口径（用户明确列的四项不含它）。

### 2026-12-17 用能人数年度化（修复年度指标共用最新年人数）

- 现象：广饶县广饶街道办事处源表用能人数为 2023 年 228、2024 年 229、2025 年 234，
  但表 5.4 三列均写 234，2023/2024 人均指标分母也随之算错。
- 根因：`ts_institution_scene` 已按年保存人数要素，但采集器只选一个场景写入
  `base.people_count`；`EnergyYearly` 无年度人数字段，Chapter5 又将同一个 `people`
  复制到每个 `YearlyEnergyData`。
- 修复：`EnergyYearly` 新增 `people_count`；采集器用 `_pg_people_by_year()` 将全部场景年度
  汇总写入 `energy_yearly[].people_count`（医疗四要素、其他在岗+编外）；指标转换、
  `caliber_agent`、Chapter5 表 5.4/5.3.4 均按当年人数计算；旧数据当年人数为 0 时回退
  `base.people_count`。旧项目需重新采集生成新 `data.json` 后才具备年度人数。

- 现象（用户在报告生成时收到提示"床位数据在PG有记录但采集链未接入"，查证属实）：
  `ts_institution_scene.bed_num` 有值（中医医院 customer 2100168253474533377 = **260**，
  3 草稿 + 3 正式 `PL2026092001` 共 6 行全有），但
  ① `pg_query.get_institution_scene` 的 SELECT 没有 `bed_num`；
  ② `pg_collector` 的 `beds_count=sr.resolve('beds_count', ('Excel', excel_data), ('default', 0))`
     **没有 PG 候选**；
  ③ 全仓 `.py` 搜 `bed_num` **零命中**。
  → 医院项目 `base.beds_count` 只能人工/公开资料补写，`data_sources.beds_count` 还会标成
  `default`（该标签本应只在"候选全未命中、值为 0"时出现，值是 260 却标 default = 人工补录的铁证）。
- 影响：5.3.4 单位开放床日用水量（4452 式(5)）、2.1 概况床位数、datava V2
  「医疗机构缺床位数」告警（`indicators.py` 缺床位时不再降级人均口径，直接报缺）。
- 修法（**只接床位，用能人数口径维持现状**，2026-09-22 用户确认方案 1）：
  `pg_query.get_institution_scene` SELECT 补 `s.bed_num`；
  `pg_collector` 场景块把 `bed_num` 落进 `result['found']['bed_num']`（有值才落）；
  `beds_count` 解析链改为 `('PG', found['bed_num']) → ('Excel') → ('default', 0)`。
  未接：`flow_staff` / `logistics_staff`（医院用能人数折算法需要它们 + 床位占用率 + 门诊量，
  其中占用率/门诊量 DB 无字段）——属待决，不在本次范围。
- 验证：当时用**草稿区** `energy-audit-v2/_changes/` 下的探针（`probe_bed_fields.py` / `verify_bed_chain.py`，**不在技能包内**〔草稿区 `energy-audit-v2/_changes/` 已于 2026-09-23 清空，旧文件打包在 `energy-audit-v2/_archive_drafts_20260923.zip`，解压即恢复〕）；
  `collect_from_pg` 返回 `found['bed_num']=260`，解析链命中 `('PG', 260)`；
  既有项目 `中医医院/data.json` 不回采（避免覆盖人工补写的 `people_count=821` 与
  `basic_situation`）。

### 2026-10-21 按面积供暖不得误写为热量计量缺陷

- 现象：市政集中供暖、按建筑面积缴费的项目仍被写成“未安装热量计量表、供热量无法单独计量、热力实物量数据缺失”，并可能继续进入待核实项、问题卡和整改建议。
- 业务边界：按面积计费不要求安装热量表，也不要求取得供热量。热量表与供热量不属于该计费方式下必须取得的审计数据，不能据此判断计量缺陷。
- 写作口径：第5章 5.2.3 和第6章 6.3 只客观说明供暖热源、供暖面积、计费单价和供暖费用；第7章 7.1.1 只说明“供暖按建筑面积计缴热费”，不评价未装表。
- 落地链路：
  - `ea-authoring/references/chapter-guides-6-8.md`：删除错误模板，补齐 6.3 和 7.1.1 分叉规则；
  - `ea-calculation/references/chapter5-spec.md`：删除“热力数据缺口在后续章节交代”的残留口径；
  - `ea-authoring/scripts/prepare_writing_context.py`：按面积缴费时把禁止错误定性直接注入写章契约；
  - `ea-validation/scripts/datava/mode_report_review.py`：新增 `V3.STRUCT.HEATING_AREA_BILLING`（P1），扫描全文段落与表格，仅在缴费方式明确为按面积时触发；
  - `ea-validation/scripts/tests/test_datava.py`：覆盖错误命中、正确事实、按计量缴费、缴费方式未知四种分支。

### 2026-10-21 7.1.1 空计量字段不得改写为“现场未获取/待核实”

- 现象：报告的 `7.1.1 能耗监测系统` 把没有计量状态证据的厨房用水、灌溉用水、空调供暖补水和燃气用途，写成“现场未获取到……单独计量资料”“……单独计量情况待进一步核实【待核实】”，并导致整段标红。
- 根因：
  - 章节指南同时保留了“空值省略”和“数据不足写待核实/改用现场未获取到”两套冲突口径；
  - 写章契约没有把 `0/1/空` 三态直接摆到作者面前；
  - V3 没有拦截 7.1.1 的推断性改写；
  - Word 标红只按 `。；` 切句，逗号连接的事实和核实项会被整句染色。
- 业务口径：`0=明确未单独计量`，`1=明确已单独计量`，空值=`本次无该项状态证据`。空值只省略对应用途，不推断“未计量”、不写“未获取到资料”、不生成“待核实”。只有两个证据确实冲突且已提请单位确认时，才写清矛盾并标红【待核实】。
- 落地链路：
  - `ea-authoring/references/chapter-guides-6-8.md`：用水、用燃气统一三态规则，删除两项无记录时固定写待核实的模板，重写第7章禁编红线；
  - `ea-authoring/references/data-model-reference.md`：补充 7.1.1 可用字段与三态语义；
  - `ea-authoring/scripts/prepare_writing_context.py`：每批写章契约直接列出当前项目的水/燃气计量状态和强制口径；
  - `ea-validation/scripts/datava/mode_report_review.py`：新增 `V3.STRUCT.CHAPTER7_711_METERING_SPECULATION`（P1），只扫描 7.1.1，保留有字段支撑的“未单独计量”事实句；7.1.1 覆盖检查改为按 `data.json` 实际能源类别动态校验，不再强制无燃气/无供热的项目补写空类别；
  - `energy-audit-report/scripts/build_energy_audit_docx.py`：标红切分扩展至中英文逗号，事实子句保持黑字；
  - `ea-validation/scripts/tests/test_datava.py`：覆盖用水误写、燃气误写、仅明确事实、7.1.1 范围外合法待核实四种分支。

### 2026-10-21 报告日期补采后为空导致封面落款消失

- 现象：数据补采重写 `data.json` 后，`base.report_date` 变为空字符串，装配器按空值跳过封面日期行，封面只剩审计机构名称。
- 根因：`pg_collector` 只从 Excel 取 `report_date`，来源为空时写入 `""`；装配器直接信任空值，且交付断言没有检查封面日期。
- 修法：
  - `pg_collector.py`：`report_date` 依次回落到 `audit_end`、当前年月；
  - `build_energy_audit_docx.py`：装配时再次按 `report_date → audit_end → 当前年月` 兜底；
  - `ea_docx_asserts.py`：新增硬检查 `cover_date_present`，封面落款缺“YYYY年M月”即阻断交付；
  - `ea-validation/scripts/datava/mode_report_review.py`：新增 `check_cover_consistency`，将封面单位名称、报告名称、审计机构和报告日期与 `data.json` 交叉核对，缺失或不一致均为 P0；
  - `ea-validation/scripts/tests/test_datava.py`：覆盖完整封面、缺日期、日期不一致三种分支。
