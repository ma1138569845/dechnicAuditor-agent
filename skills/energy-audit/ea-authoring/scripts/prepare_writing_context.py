#!/usr/bin/env python3
"""prepare_writing_context.py — 生成/刷新"三批写章接续契约" <项目>/chapter_md/_context.md

用途（2026-09-18 新增）：三批写章采用"批间不信上文、只信文件"的策略，本文件就是
**每批开工必读的那份文件**——把"唯一口径 + 关键数字 + 已落盘章节 + 术语与写法"固化下来，
解决分批写章容易出现的"软一致性漂移"（措辞/术语/口径）。

用法:
    python prepare_writing_context.py <项目名|项目目录> [--quiet]

退出码:
    0  正常（已生成/刷新）
    1  缺 data.json（先跑采集）

产物: <项目>/chapter_md/_context.md（幂等，可反复运行；每批收工后重跑以刷新"已落盘章节"）
"""
import argparse
import importlib.util
import json
import os
import sys
from datetime import datetime

INDICATOR_LABELS = [
    ("unit_area_non_heating_energy", "单位建筑面积非供暖能耗", "kgce/(m²·a)"),
    ("unit_area_heating", "单位采暖建筑面积供暖能耗", "kgce/(m²·a)"),
    ("unit_area_electricity", "常规用能系统单位建筑面积电耗", "kWh/(m²·a)"),
    ("per_capita_energy", "人均综合能耗", "kgce/(p·a)"),
    ("water_indicator", "取水指标（按机构类型自适应）", "见指标定义"),
]

VALUE_KEYS = (
    "kgce_per_m2", "kgce_per_person", "kwh_per_m2", "kwh_per_person",
    "m3_per_person", "m3_per_bed", "value", "v", "water_value",
)


def management_context_lines(data: dict) -> list[str]:
    """把第3章管理制度附件的事实与处理状态注入写作契约。

    作者必须区分“未收到文件”和“文件已收到但当前无法解析”。本函数只陈述
    业务数据与处理状态，不在缺资料时生成任何管理机制存在或不存在的结论。
    """
    def _safe_int(value) -> int:
        try:
            return int(float(value or 0))
        except (TypeError, ValueError):
            return 0

    def _is_one(value) -> bool:
        return str(value).strip().lower() in {"1", "true", "是", "有"}

    def _is_zero(value) -> bool:
        return str(value).strip().lower() in {"0", "false", "否", "无"}

    def _cell(value, limit: int = 160) -> str:
        return str(value or "—").replace("|", "／").replace("\n", " ")[:limit]

    management = data.get("management") or {}
    savings = [
        row for row in (data.get("energy_saving") or [])
        if isinstance(row, dict)
    ]
    savings.sort(
        key=lambda row: _safe_int(row.get("statistical_year")),
        reverse=True,
    )
    target = next(
        (
            row for row in savings
            if _is_one(row.get("energy_management"))
            and str(row.get("management_files") or "").strip()
        ),
        savings[0] if savings else {},
    )

    flag = management.get("source_management_flag")
    if flag is None:
        flag = target.get("energy_management")
    files = str(
        management.get("source_management_files")
        or target.get("management_files")
        or ""
    ).strip()
    names = [
        str(name).strip()
        for name in (management.get("source_attachment_names") or [])
        if str(name).strip()
    ]
    diagnostics = [
        row for row in (management.get("attachment_diagnostics") or [])
        if isinstance(row, dict)
    ]
    if not names:
        names = [
            str(row.get("name") or "").strip()
            for row in diagnostics
            if str(row.get("name") or "").strip()
        ]
    status = str(management.get("attachment_processing_status") or "").strip()
    if files and not status:
        status = "unprocessed"

    org = str(management.get("management_org") or "").strip()
    policy = str(management.get("management_policy") or "").strip()
    excerpt = str(management.get("management_document_excerpt") or "").strip()
    chars = _safe_int(management.get("management_document_chars"))
    ocr_used = _is_one(management.get("management_document_ocr_used"))

    if (
        flag is None
        and not files
        and not org
        and not policy
        and not status
        and not diagnostics
    ):
        return []

    status_labels = {
        "processed": "全文提炼完成",
        "text_extracted": "文字已提取，等待作者据原文写作",
        "text_extracted_partial": "部分附件文字已提取，仍有附件未完成",
        "source_unavailable": "文件地址未配置，未下载",
        "resolve_failed": "附件文件未解析到",
        "download_failed": "附件下载失败",
        "unsupported_type": "附件类型不支持文字提取",
        "extract_failed": "附件已收到，但文字提取失败",
        "unprocessed": "附件尚未进入文字提取",
        "no_attachment": "已填写有制度，但制度文件 ID 为空",
    }
    status_text = status_labels.get(status, status or "未处理")
    document_text = _cell("、".join(names) or files or "未填写附件", limit=300)
    flag_text = (
        "1（有制度）"
        if _is_one(flag)
        else "0（无制度）"
        if _is_zero(flag)
        else "空（未填写）"
    )

    lines = [
        "### 第3章管理事实（硬约束）",
        "",
        "> 本表是第3章写作的事实门。附件存在性、下载/提取状态与已提炼字段均只"
        "取自已保存的项目数据；状态缺失按“未处理”处理，不得自行补全。",
        "",
        "| 项 | 值 |",
        "|---|---|",
        f"| 制度字段 | {flag_text} |",
        f"| 制度文件 | {document_text} |",
        f"| 附件处理状态 | {status_text} |",
        f"| 原文提取 | {chars} 字符；OCR={'是' if ocr_used else '否'} |",
        f"| 已提炼机构职责 | {_cell(org, limit=300)} |",
        f"| 已提炼目标方针 | {_cell(policy, limit=300)} |",
        "",
    ]

    if _is_one(flag) and files:
        lines += [
            "> 已确认制度文件存在。**不得写“未见制度”“未建立制度”"
            "“未制定能源管理制度”**。提取失败只表示当前无法核对正文，"
            "应写清已收到文件及【待核实】/【待补充数据】，不能据此反推制度不存在。",
            "",
        ]
    if status in {
        "source_unavailable",
        "resolve_failed",
        "download_failed",
        "unsupported_type",
        "extract_failed",
        "unprocessed",
        "text_extracted_partial",
    }:
        lines += [
            f"> 当前附件处理状态为“{status_text}”。不得据此写机构、岗位、目标或"
            "制度不存在的否定结论；正文只可写文件名称、已收到事实，并将无法核对"
            "的具体内容标为【待核实】或【待补充数据】。",
            "",
        ]

    if diagnostics:
        lines += [
            "| 附件 | 下载 | 提取 | 字符数 | OCR | 错误 |",
            "|---|---|---|---|---|---|",
        ]
        for row in diagnostics[:8]:
            lines.append(
                f"| {_cell(row.get('name') or row.get('group_id'))} "
                f"| {_cell(row.get('download_status'))} "
                f"| {_cell(row.get('extraction_status'))} "
                f"| {row.get('text_chars') or 0} "
                f"| {'是' if row.get('ocr_used') else '否'} "
                f"| {_cell(row.get('error'))} |"
            )
        if len(diagnostics) > 8:
            lines.append(f"\n> 另有 {len(diagnostics) - 8} 条附件诊断未展开。")
        lines.append("")

    if org:
        lines += [
            "**已提炼的机构职责事实**：",
            "",
            f"> {org}",
            "",
        ]
    if policy:
        lines += [
            "**已提炼的目标方针事实**：",
            "",
            f"> {policy}",
            "",
        ]
    if excerpt:
        lines += [
            "**制度原文节选（可直接支持 3.1/3.2，不得超出原文扩写）**：",
            "",
            "```text",
            excerpt,
            "```",
            "",
        ]
    return lines


def _load_chapter6_contracts():
    path = os.path.abspath(__file__)
    while True:
        target = os.path.join(
            path,
            "tools",
            "energy_audit",
            "project_data.py",
        )
        if os.path.isfile(target):
            spec = importlib.util.spec_from_file_location(
                "writing_context_project_data", target
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return (
                module.CHAPTER6_SECTIONS,
                module.chapter6_route_for_equipment,
                module.equipment_photo_slots,
                module.public_building_hvac_photo_rank,
            )
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    try:
        from tools.energy_audit.project_data import (  # type: ignore
            CHAPTER6_SECTIONS,
            chapter6_route_for_equipment,
            equipment_photo_slots,
            public_building_hvac_photo_rank,
        )
        return (
            CHAPTER6_SECTIONS,
            chapter6_route_for_equipment,
            equipment_photo_slots,
            public_building_hvac_photo_rank,
        )
    except ImportError as exc:
        raise ImportError("无法加载第6章设备小节路由") from exc


def _load_report_family_contracts():
    """从 repo 的 tools/energy_audit 加载唯一报告族路由。"""
    path = os.path.abspath(__file__)
    while True:
        target = os.path.join(
            path,
            "tools",
            "energy_audit",
            "report_family.py",
        )
        if os.path.isfile(target):
            spec = importlib.util.spec_from_file_location(
                "writing_context_report_family", target
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module.resolve_report_family, module.ReportFamilyUnsupported
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    try:
        from tools.energy_audit.report_family import (  # type: ignore
            ReportFamilyUnsupported,
            resolve_report_family,
        )
        return resolve_report_family, ReportFamilyUnsupported
    except ImportError as exc:
        raise ImportError("无法加载报告族路由") from exc


def _load_dictionary_contracts():
    """从 repo 的 tools/energy_audit 加载唯一单位类型字典解析器。"""
    path = os.path.abspath(__file__)
    while True:
        target = os.path.join(
            path,
            "tools",
            "energy_audit",
            "dept_dict.py",
        )
        if os.path.isfile(target):
            spec = importlib.util.spec_from_file_location(
                "writing_context_dept_dict", target
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module.resolve_unit_codes, module.DictionaryCodeError
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    try:
        from tools.energy_audit.dept_dict import (  # type: ignore
            DictionaryCodeError,
            resolve_unit_codes,
        )
        return resolve_unit_codes, DictionaryCodeError
    except ImportError as exc:
        raise ImportError("无法加载单位类型字典解析器") from exc


def _load_public_building_table_contracts():
    """从 repo 的 tools/energy_audit 加载公共建筑建筑信息表唯一字段目录。"""
    path = os.path.abspath(__file__)
    while True:
        target = os.path.join(
            path,
            "tools",
            "energy_audit",
            "public_building_table.py",
        )
        if os.path.isfile(target):
            spec = importlib.util.spec_from_file_location(
                "writing_context_public_building_table", target
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    try:
        from tools.energy_audit import public_building_table  # type: ignore
        return public_building_table
    except ImportError as exc:
        raise ImportError("无法加载公共建筑建筑信息统计表字段目录") from exc


def _load_public_building_audit_basis_contracts():
    """从 repo 的 tools/energy_audit 加载公共建筑审计依据选择器。"""
    path = os.path.abspath(__file__)
    while True:
        target = os.path.join(
            path,
            "tools",
            "energy_audit",
            "public_building_audit_basis.py",
        )
        if os.path.isfile(target):
            spec = importlib.util.spec_from_file_location(
                "writing_context_public_building_audit_basis", target
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    try:
        from tools.energy_audit import (  # type: ignore
            public_building_audit_basis,
        )

        return public_building_audit_basis
    except ImportError as exc:
        raise ImportError("无法加载公共建筑审计依据选择器") from exc


(
    CHAPTER6_SECTIONS,
    chapter6_route_for_equipment,
    equipment_photo_slots,
    public_building_hvac_photo_rank,
) = _load_chapter6_contracts()
(
    resolve_report_family,
    ReportFamilyUnsupported,
) = _load_report_family_contracts()
(
    resolve_unit_codes,
    DictionaryCodeError,
) = _load_dictionary_contracts()
PUBLIC_BUILDING_TABLE = _load_public_building_table_contracts()
PUBLIC_BUILDING_AUDIT_BASIS = _load_public_building_audit_basis_contracts()
CHAPTER6_PREFIX = {
    "air_heating": "6.1",
    "lighting": "6.1",
    "office": "6.1",
    "information_room": "6.1",
    "medical_equipment": "6.1",
    "substation": "6.1",
    "other_energy": "6.1",
    "water_system": "6.2",
    "gas_system": "6.4",
}


def public_building_table_context_lines(buildings) -> list[str]:
    """Render the approved 16-field table contract for public-building writers."""
    raw_buildings = [item for item in (buildings or []) if isinstance(item, dict)]
    entries = raw_buildings or [{}]
    lines = [
        "### 2.2 建筑信息统计表（固定 16 字段、4 列、8 行）",
        "",
        "> 仅公共建筑报告族使用。逐栋一张表，表题固定为"
        " `表2.N {建筑名}建筑信息统计`；表中无表头，字段顺序不得变化，"
        "值照录 `data.json`，空值和未解析模板统一写 `—`。",
        "",
    ]
    for index, raw_building in enumerate(entries, 1):
        values = PUBLIC_BUILDING_TABLE.format_public_building_table_values(
            raw_building
        )
        building_name = values["name"]
        if building_name == "—":
            building_name = "【待补充数据】"
        caption = f"表2.{index} {building_name}建筑信息统计"
        lines += [
            f"**{caption}**",
            "",
            "```markdown",
            caption,
            "",
        ]
        lines += [
            "| " + " | ".join(row) + " |"
            for row in PUBLIC_BUILDING_TABLE.table_rows(raw_building)
        ]
        lines += [
            "```",
            "",
        ]

        if not raw_buildings:
            missing = [
                field.label
                for field in PUBLIC_BUILDING_TABLE.PUBLIC_BUILDING_TABLE_FIELDS
            ]
        else:
            missing = [
                field.label
                for field in PUBLIC_BUILDING_TABLE.PUBLIC_BUILDING_TABLE_FIELDS
                if values[field.key] == "—"
            ]
        lines += [
            f"- 缺失字段：{'、'.join(missing) if missing else '无'}",
            "",
        ]
    return lines


def public_building_ch1_context_lines(base, data) -> list[str]:
    """Render the chapter 1 period and applicable audit-basis contract."""
    base = base or {}
    data = data or {}
    periods = PUBLIC_BUILDING_AUDIT_BASIS.normalize_public_building_periods(base)
    audit_time = periods["audit_time"] or "【待补充数据】"
    audit_cycle = periods["audit_cycle"] or "【待补充数据】"
    base_period = periods["base_period"] or "【待补充数据】"

    lines = [
        "### 1.3 审计周期（固定三段）",
        "",
        "> `1.3` 只照写以下三个标签。第三段标签固定为 `基准期：`，"
        "不得增补其他前缀。",
        "",
        "```text",
        f"审计时间：{audit_time}",
        f"审计周期：{audit_cycle}",
        f"基准期：{base_period}",
        "```",
        "",
        "### 1.6 审计依据（动态适用）",
        "",
        "> 以下清单已按本项目的地区、建筑类型、用水/供暖空调/用电系统和"
        "既有建筑改造范围筛选。正文从该清单逐项照写为 Markdown 无序列表"
        "（每行以 `- ` 开头），不得添加“国家法规与导则”“浙江省规章”等"
        "分组标题，不得改成数字序号。`参照`对象必须保留“参照”二字。",
        "",
    ]
    lines.extend(PUBLIC_BUILDING_AUDIT_BASIS.render_public_building_audit_basis(data))
    lines.append("")
    return lines


def chapter6_section_label(key: str, title: str) -> str:
    prefix = CHAPTER6_PREFIX.get(str(key or ""), "")
    text = str(title or "").strip()
    return f"{prefix} {text}".strip()

# 公共建筑（浙江）指标标签：与公共机构 5 项不同，单独一套。
PUBLIC_BUILDING_OFFICE_LABELS = [
    ("unit_area_non_heating_energy", "单位建筑面积能耗", "kgce/m²"),
    ("unit_area_electricity", "常规用能系统单位建筑面积电耗", "kWh/m²"),
    ("per_capita_energy", "人均综合能耗", "kgce/per"),
    ("per_capita_electricity", "人均电耗", "kWh/per"),
    ("water_indicator", "单位用水量", "m³/(p·a)"),
]

PUBLIC_BUILDING_HOTEL_LABELS = [
    ("unit_comparable_energy", "单位可比综合能耗", "kgce/m²"),
    ("water_indicator", "单位床年用水量", "m³/(床·年)"),
]

SHANDONG_PUBLIC_BUILDING_LABELS = {
    "business_office": [
        ("unit_area_heating_energy", "单位建筑面积供暖能耗", "kgce/(m²·a)"),
        (
            "unit_area_non_heating_electricity",
            "单位建筑面积非供暖电耗",
            "kWh/(m²·a)",
        ),
    ],
    "hotel": [
        ("unit_area_heating_energy", "单位建筑面积供暖能耗", "kgce/(m²·a)"),
        (
            "unit_area_non_heating_electricity",
            "单位建筑面积非供暖电耗",
            "kWh/(m²·a)",
        ),
    ],
    "hospital": [
        ("unit_area_heating_energy", "单位建筑面积供暖能耗", "kgce/(m²·a)"),
        (
            "unit_area_non_heating_electricity",
            "单位建筑面积非供暖电耗",
            "kWh/(m²·a)",
        ),
        (
            "per_bed_non_heating_electricity",
            "单位床位非供暖电耗",
            "10³ kWh/(床·a)",
        ),
    ],
}

ZHEJIANG_PUBLIC_INSTITUTION_LABELS = [
    ("unit_area_energy", "单位建筑面积能耗", "kgce/(m²·a)"),
    ("per_capita_energy", "人均综合能耗", "kgce/(人·a)"),
    ("unit_area_electricity", "常规用能系统单位建筑面积电耗", "kWh/(m²·a)"),
    ("per_capita_electricity", "人均电耗", "kWh/(人·a)"),
    ("comparable_unit_area_energy", "可比单位建筑面积能耗", "kgce/(m²·a)"),
    ("eeue", "数据中心机房 EEUE", ""),
    ("water_indicator", "人均用水量", "m³/(人·a)"),
]

# 指标 → 定额标准中的期望表号（与 ea-calculation/scripts/verify_benchmark_sources.py 同一口径；
#   两处口径若不一致，契约会误报「缺锚点」——2026-09-21 修的正是这个分叉）。
EXPECTED_TABLE = {
    "unit_area_non_heating_energy": "1",
    "unit_area_heating": "2",
    "unit_area_electricity": "4",
    "per_capita_energy": "3",
    "water_indicator": "2",
}

# 权威单点（★来源锚点的唯一出处）
STD_ANCHORS_FILE = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "..", "energy-audit-core", "references", "standards-values.md",
))


def _utf8_stdout() -> None:
    """Windows 控制台编码兜底：GBK 控制台下打印 ✓/⚠️/✅ 会抛 UnicodeEncodeError。

    这类崩溃发生在**成功路径的最后一行输出**，会把 exit code 变成 1，
    让上层把"成功"判成"失败"（2026-09-21 实测：入库 / profiles 同步 / 写章契约）。
    """
    for stream in ("stdout", "stderr"):
        fh = getattr(sys, stream, None)
        if fh is None:
            continue
        try:
            fh.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[attr-defined]
        except Exception:
            try:
                fh.reconfigure(errors="replace")                 # type: ignore[attr-defined]
            except Exception:
                pass


_utf8_stdout()


def norm_std(text) -> str:
    """标准名归一成可比较的号，如 DB37/T2672-2019（与 verify_benchmark_sources 同实现）。"""
    import re
    t = str(text or "").replace(" ", "").replace("—", "-").replace("–", "-")
    m = re.search(r"(DB\d+/T\d+-\d{4}|GB/?T?\d+[-.]?\d*)", t)
    return m.group(1).replace("GBT", "GB/T") if m else ""


def load_std_anchors(path: str | None = None) -> set:
    """解析 standards-values.md 的 ★来源锚点 → {(标准号, 表号)}。"""
    import re
    anchors = set()
    path = path or STD_ANCHORS_FILE
    if not os.path.isfile(path):
        return anchors
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if "★来源锚点" not in line:
                continue
            m = re.search(r"表\s*(\d+)", line)
            anchors.add((norm_std(line), m.group(1) if m else ""))
    return anchors


def resolve_anchor(key: str, bench: dict, anchors: set):
    """返回 (锚点展示串, 是否可溯源)。

    优先用 benchmark 自带的「锚点」字段；没有时按 (标准号, 期望表号) 去权威单点定位——
    与 verify_benchmark_sources.py 的 derivable 判定一致，避免"数值明明可溯源却报缺锚点"。
    """
    explicit = bench.get("锚点") or bench.get("原文锚点")
    if explicit:
        return str(explicit), True
    std = norm_std(bench.get("标准"))
    exp = EXPECTED_TABLE.get(key, "")
    if std and (std, exp) in anchors:
        return f"表{exp}（已由 standards-values.md 锚点定位）", True
    return "【缺锚点】", False


# 本批蓝本：机构类型 → audit-examples.md 里的 `##` 小节（2026-09-20 改"正文注入"）
#   改之前：契约只给"文件路径 + 小节名"两个字符串 —— 模型不真去读就绕过去了，
#   于是报告形态实际由 chapter-guides（规则）决定，蓝本形同虚设（这就是"钩子 1"）。
#   改之后：把小节**正文**直接切进契约，读不读都不再是选择。
BLUEPRINT_SECTIONS = {
    # 2026-09-29 抽蓝本：新增三节（政务服务中心 / 高校·托管 / 医院·托管），
    # 托管类项目另见对应小节（判据＝项目性质，字段尚未接入 → 先用 note 提示写作侧自查）。
    "medical": ("医院实例", "托管类医院（能源费用托管）另见 §医院·能源费用托管实例"),
    "government": ("法院/党政机关实例", ""),
    "education": ("学校实例模板", "托管类高校（能源费用托管）另见 §高校·能源费用托管实例"),
    "venue": ("法院/党政机关实例", "场馆类暂无专用蓝本，形态参照机关"),
    "service": ("政务服务中心实例", ""),
}

DEFAULT_BLUEPRINT_LIMIT = 9000        # 注入正文字符上限（超了截断并显式告警）

# 参考证据台账（2026-09-20「钩子 2」）：契约生成模板，S14 由
# ea-validation/scripts/verify_retrieval_evidence.py 检查。
EVIDENCE_LOG_NAME = "_retrieval_log.md"
REQUIRED_EVIDENCE_CHAPTERS = ("第3章", "第6章", "第7章")


def ensure_evidence_log(md_dir: str) -> str:
    """没有就建（有则**不动**，避免覆盖已登记内容）。返回台账路径。"""
    path = os.path.join(md_dir, EVIDENCE_LOG_NAME)
    if os.path.isfile(path):
        return path
    rows = "\n".join(f"| {c} |  |  |  |  |" for c in REQUIRED_EVIDENCE_CHAPTERS)
    template = f"""# 参考证据台账（写章时逐条登记）

> 用途：留痕「这一章到底参考了什么」。交付前 S14 由
> `ea-validation/scripts/verify_retrieval_evidence.py` 检查。
> **必需登记章节：{'、'.join(REQUIRED_EVIDENCE_CHAPTERS)}**
> 规则：命中就写来源；**查不到也要写「未命中：<原因>」**——
> 空白区分不出「没查」和「忘了填」，空白记 P0。

| 章 | 检索入口 | 命中来源（文件/库） | 采用了什么 | 落到哪节 |
|---|---|---|---|---|
{rows}

## 可用入口（照抄其一填到「检索入口」列）

- 同类成稿（本地、离线永远可用）：`reference_library.search_local_references(chapter, tags)`
- 报告向量库 / 标准条文库：`energy_audit_rag_search(query, ...)`；
  查定额/规范**条文原文**用 `kbs="standards"`
- 第7章诊断素材：`<项目>/diagnosis_chapter7_material.txt`（S3 产出，写 7.1 前必读原文）
- 蓝本形态参照：契约第五节 5.1（已注入，**不算**"检索"，不必登记）
"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(template)
    return path


def evidence_log_state(pdir: str):
    """返回 (台账路径, {章: 行数}, 文件是否存在)。"""
    path = os.path.join(pdir, "chapter_md", EVIDENCE_LOG_NAME)
    counts = {c: 0 for c in REQUIRED_EVIDENCE_CHAPTERS}
    if not os.path.isfile(path):
        return path, counts, False
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return path, counts, True
    started = False
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not started:                       # 第一行是表头
            started = True
            continue
        if all(c.startswith("-") or not c for c in cells):
            continue
        if not cells:
            continue
        ch = cells[0]
        if ch in counts and len(cells) > 1 and any(c for c in cells[1:]):
            counts[ch] += 1
    return path, counts, True


def blueprint_key(inst_type: str, category: str) -> str:
    key = (inst_type or "").strip().lower()
    if not key:
        cat = category or ""
        if "医" in cat:
            key = "medical"
        elif any(k in cat for k in ("教育", "学校", "高校", "学院")):
            key = "education"
        elif any(k in cat for k in ("场馆", "体育", "文化", "图书馆")):
            key = "venue"
        elif "政务" in cat:
            key = "service"
        else:
            key = "government"
    return key if key in BLUEPRINT_SECTIONS else "government"


def blueprint_section(inst_type: str, category: str) -> str:
    """给契约表格用的"小节名（+备选说明）"文案。"""
    name, note = BLUEPRINT_SECTIONS[blueprint_key(inst_type, category)]
    return f"§{name}" + (f"（{note}）" if note else "")


def blueprint_path() -> str:
    """audit-examples.md 的绝对路径：env 覆盖 → 同技能包内相对定位。"""
    env = os.environ.get("EA_BLUEPRINT_FILE")
    if env and os.path.isfile(env):
        return env
    here = os.path.dirname(os.path.abspath(__file__))              # …/ea-authoring/scripts
    pkg = os.path.dirname(os.path.dirname(here))                   # …/skills/energy-audit
    cand = os.path.join(pkg, "energy-audit-report", "references", "audit-examples.md")
    return cand if os.path.isfile(cand) else ""


def extract_section(md_text: str, name: str):
    """切出 `## …name…` 到下一个 `##` 之间的正文。返回 (标题, 正文)；找不到返回 ("", "")。"""
    lines = md_text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith("## ") and name in ln[3:]:
            start = i
            break
    if start is None:
        return "", ""
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    return lines[start], "\n".join(lines[start:end]).rstrip()


def blueprint_body(inst_type: str, category: str, limit: int):
    """返回 (小节标题, 正文, 是否截断, 告警文本)。任何一步失败都返回可解释的告警，不抛。"""
    name, _note = BLUEPRINT_SECTIONS[blueprint_key(inst_type, category)]
    path = blueprint_path()
    if not path:
        return "", "", False, ("⚠️ 找不到蓝本文件 `audit-examples.md`"
                              "（可用 EA_BLUEPRINT_FILE 指定）——本批按 chapter-guides 规则写，"
                              "形态无样板可参照。")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError as exc:
        return "", "", False, f"⚠️ 蓝本文件读不到（{exc}）——本批按 chapter-guides 规则写。"
    head, body = extract_section(text, name)
    if not body:
        return "", "", False, (f"⚠️ 蓝本里没有 `§{name}` 小节——本批按 chapter-guides 规则写，"
                              "形态无样板可参照。")
    truncated = len(body) > limit
    if truncated:
        body = body[:limit].rstrip() + "\n…（本节剩余部分已截断）"
    return head, body, truncated, ""


def is_public_building(base: dict, ind: dict) -> bool:
    return resolve_project_family(base, ind).is_public_building


def resolve_project_family(base: dict, ind: dict):
    """只按 data.json 的项目级字段分诊。

    ``indicators.json`` 是计算产物，不能反过来决定报告族；否则写作、计算、
    装配和 QA 会在缺字段的旧项目上得到不同分支。
    """
    del ind
    return resolve_report_family(base or {})


def resolve_public_building_type(base: dict) -> dict:
    """按平台单位类型、省份、一级码和二级码解析公共建筑。"""
    return resolve_unit_codes(
        str((base or {}).get("unit_func") or ""),
        str((base or {}).get("children_func") or ""),
        unit_type="公共建筑",
        province=str((base or {}).get("province") or ""),
    )


def public_building_subtype(base: dict, ind: dict) -> str:
    del ind
    return resolve_public_building_type(base)["public_building_subtype"]


def public_building_dictionary_rows(resolved: dict) -> list[tuple[str, str]]:
    """把字典解析结果转成写章时必须遵守的元数据。"""
    subtype_labels = {
        "hotel": (
            "宾馆酒店"
            if resolved.get("dictionary_type") == "public_build_type"
            else "旅游饭店"
        ),
        "agency_office": "机关办公",
        "business_office": "商务办公",
        "hospital": "医院",
    }
    star_labels = {"5": "五星级", "4": "四星级", "3": "三星级"}
    hospital_level_labels = {"3": "三级", "<=2": "二级及以下"}
    hospital_specialty_labels = {"general": "综合", "specialty": "专科"}
    agency_level_labels = {
        "province": "省级",
        "city": "市级",
        "county": "县级及以下",
    }
    venue_type_labels = {
        "science": "科技馆",
        "culture": "文化馆",
        "museum": "博物馆",
    }
    subtype = str(resolved.get("public_building_subtype") or "")
    rows = [
        ("dictionary_type", str(resolved.get("dictionary_type") or "")),
        (
            "public_building_subtype",
            f"{subtype}（{subtype_labels.get(subtype, '')}）",
        ),
    ]
    for key, labels in (
        ("star", star_labels),
        ("hospital_level", hospital_level_labels),
        ("hospital_specialty", hospital_specialty_labels),
        ("agency_level", agency_level_labels),
        ("venue_type", venue_type_labels),
    ):
        value = str(resolved.get(key) or "")
        if value:
            rows.append((key, f"{value}（{labels.get(value, '')}）"))
    return rows


def public_building_blueprint_path(region: str = "浙江") -> str:
    env_name = (
        "EA_SHANDONG_PUBLIC_BUILDING_BLUEPRINT"
        if region == "山东"
        else "EA_PUBLIC_BUILDING_BLUEPRINT"
    )
    env = os.environ.get(env_name)
    if env and os.path.isfile(env):
        return env
    if region == "山东":
        # 山东公共建筑尚无经用户审核的专属蓝本；不得以浙江蓝本代替。
        return ""
    here = os.path.dirname(os.path.abspath(__file__))
    pkg = os.path.dirname(os.path.dirname(here))
    cand = os.path.join(
        pkg, "energy-audit-report", "references", "families",
        "public-building", "blueprint.md",
    )
    return cand if os.path.isfile(cand) else ""


def public_building_blueprint_body(limit: int, region: str = "浙江"):
    """整篇注入公共建筑蓝本（已去事实化）。"""
    path = public_building_blueprint_path(region)
    if not path:
        return "", "", False, (
            f"⚠️ {region}公共建筑暂无专属蓝本；本次只按本族章节指南和"
            "项目数据写作，禁止借用其他省份蓝本。"
        )
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            body = fh.read()
    except OSError as exc:
        return "", "", False, f"⚠️ 公共建筑蓝本读不到（{exc}）。"
    truncated = len(body) > limit
    if truncated:
        body = body[:limit].rstrip() + "\n…（蓝本剩余部分已截断）"
    return f"# 公共建筑（{region}）蓝本", body.strip(), truncated, ""


def projects_root() -> str:
    return os.environ.get("HERMES_PROJECTS_ROOT") or os.path.join(
        os.path.expanduser("~"), "projects", "energy-audit"
    )


def resolve_project_dir(arg: str) -> str:
    if os.path.isdir(arg):
        return os.path.abspath(arg)
    cand = os.path.join(projects_root(), arg)
    return os.path.abspath(cand) if os.path.isdir(cand) else ""


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def pick_value(node: dict):
    for key in VALUE_KEYS:
        if isinstance(node.get(key), (int, float)):
            return node[key], key
    return None, None


def first_heading(md_path: str) -> str:
    try:
        with open(md_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("#"):
                    return line.lstrip("#").strip()
    except OSError:
        pass
    return ""


# S3（datava V1 DATA_CHECK）产出的第7章写作素材。2026-09-20 接入契约：
# 此前它只在 datava 侧落盘、author 侧**没有任何指令去读**（P3-2 的缺口）。
DIAGNOSIS_FILE = "diagnosis_chapter7_material.txt"


def diagnosis_digest(pdir: str, limit: int = 8):
    """解析第7章素材 → [(问题标题, 严重程度)]，按严重程度排序（critical 优先）。"""
    path = os.path.join(pdir, DIAGNOSIS_FILE)
    if not os.path.isfile(path):
        return []
    rows, cur = [], ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                s = raw.strip()
                if s.startswith("### "):
                    cur = s[4:].strip()
                elif cur and s.startswith("- 严重程度"):
                    rows.append((cur, s.split(":", 1)[-1].strip()))
                    cur = ""
    except OSError:
        return []
    order = {"critical": 0, "warning": 1, "info": 2}
    rows.sort(key=lambda r: order.get(r[1], 3))
    return rows[:limit]


def equipment_photo_contract(data: dict) -> list:
    """第6章设备配图硬清单：每个附件对应一条图注。"""
    by_file_id = {
        str(im.get("file_id")): str(im.get("path") or "")
        for im in (data.get("images") or [])
        if im.get("file_id") not in (None, "")
    }
    base = data.get("base") or {}
    equipment = list(data.get("equipment") or [])
    if str(base.get("unit_type") or "").strip() == "公共建筑":
        ranked = []
        unranked = []
        for index, eq in enumerate(equipment):
            rank = public_building_hvac_photo_rank(eq)
            if rank is None:
                unranked.append(eq)
            else:
                ranked.append((rank, index, eq))
        ranked.sort(key=lambda item: (item[0], item[1]))
        equipment = [eq for _rank, _index, eq in ranked] + unranked
    rows = []
    for eq in equipment:
        route = chapter6_route_for_equipment(
            eq,
            unit_func=str(base.get("unit_func") or ""),
            children_func=str(base.get("children_func") or ""),
            institution_category=str(base.get("institution_category") or ""),
            unit_name=str(base.get("unit_name") or ""),
            unit_type=str(base.get("unit_type") or ""),
        )
        section_label = chapter6_section_label(
            route.get("photo_section_key", ""),
            route.get("photo_section_title", ""),
        )
        for slot in equipment_photo_slots(eq):
            file_id = slot["file_id"]
            path = by_file_id.get(file_id, "")
            rows.append((
                slot["caption_label"],
                slot["name"],
                slot["category"],
                section_label,
                slot["field"],
                file_id,
                os.path.basename(path) if path else "【缺本地文件】",
            ))
    return rows


def photo_catalog_context(project_dir: str, limit: int = 60) -> tuple:
    """读取写作前照片目录，返回 (状态, 行, 告警文本)。

    ``_context.md`` 只给作者可核验的事实。视觉状态为 review/unverified 时
    不展示模型猜测的品牌/型号，要求退回数据库绑定或中性图注。
    """
    path = os.path.join(project_dir, "photo_catalog.json")
    if not os.path.isfile(path):
        return "", [], "missing"
    catalog = load_json(path)
    if not isinstance(catalog, dict):
        return "", [], "invalid"

    rows = []
    for candidate in (catalog.get("candidates") or [])[:limit]:
        bindings = candidate.get("bindings") or []
        chapters = "、".join(sorted({
            str(binding.get("chapter") or "").strip()
            for binding in bindings
            if str(binding.get("chapter") or "").strip()
        })) or "—"
        binding_text = "；".join(
            f"{binding.get('chapter') or '—'}："
            f"{binding.get('ref') or '—'} → {binding.get('label') or '—'}"
            + (
                "（"
                + chapter6_section_label(
                    str(binding.get("photo_section_key") or ""),
                    str(binding.get("photo_section_title") or ""),
                )
                + "）"
                if binding.get("photo_section_title")
                else ""
            )
            for binding in bindings
        ) or "—"
        visual = candidate.get("visual") or {}
        status = str(visual.get("status") or "unverified").strip()
        observed = visual.get("observed") or {}
        if status == "pass":
            labels = "、".join(
                str(label) for label in (observed.get("object_labels") or [])
                if str(label).strip()
            )
            parts = [
                str(observed.get("visible_title") or "").strip(),
                labels,
                str(observed.get("brand") or "").strip(),
                str(observed.get("model") or "").strip(),
            ]
            parts = [part for part in parts if part]
            if observed.get("confidence") not in (None, ""):
                parts.append(f"置信度 {observed.get('confidence')}")
            visual_text = "；".join(parts) or "未识别到可用于具体图注的可见文字"
        elif status in {"review", "unverified"}:
            visual_text = "—（核验未通过，仅用中性数据绑定图注）"
        else:
            visual_text = f"—（{status}）"
        rows.append((
            str(candidate.get("candidate_id") or "—"),
            chapters,
            binding_text,
            visual_text,
            str(candidate.get("suggested_caption") or "—"),
            status,
        ))
    warning = ""
    if len(catalog.get("candidates") or []) > limit:
        warning = (
            f"照片目录共 {len(catalog.get('candidates') or [])} 条，"
            f"本契约只展示前 {limit} 条；需要更多时直接打开 `photo_catalog.json`。"
        )
    return "present", rows, warning


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成写章接续契约 _context.md")
    ap.add_argument("project", help="项目名（对应 ~/projects/energy-audit/<项目名>/）或项目目录")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--blueprint-limit", type=int, default=DEFAULT_BLUEPRINT_LIMIT,
                    help=f"注入蓝本正文的字符上限（默认 {DEFAULT_BLUEPRINT_LIMIT}）")
    ap.add_argument("--no-blueprint-body", action="store_true",
                    help="不注入蓝本正文，只给文件路径与小节名（旧行为，排障用）")
    args = ap.parse_args(argv)

    pdir = resolve_project_dir(args.project)
    if not pdir:
        print(f"[错误] 项目目录不存在：{args.project}（查找根 {projects_root()}）")
        return 1
    data = load_json(os.path.join(pdir, "data.json"))
    if not data:
        print(f"[错误] 缺 data.json：{pdir}（先跑采集）")
        return 1

    base = data.get("base") or {}
    ind = load_json(os.path.join(pdir, "indicators.json")) or {}
    try:
        family = resolve_project_family(base, ind)
    except ReportFamilyUnsupported as exc:
        print(f"[错误] {exc}")
        return 1
    is_pb = family.is_public_building
    is_shandong_pb = family.is_shandong_public_building
    is_zhejiang_pb = family.is_zhejiang_public_building
    is_zhejiang_pi = family.is_zhejiang_public_institution
    public_building_periods = (
        PUBLIC_BUILDING_AUDIT_BASIS.normalize_public_building_periods(base)
        if is_zhejiang_pb
        else {}
    )
    if is_zhejiang_pb and not public_building_periods["audit_time"]:
        print(
            "[错误] 浙江公共建筑 1.3 审计时间无效："
            "audit_start/audit_end 缺失或无法解析；"
            "不得改用 audit_period。"
        )
        return 1
    try:
        pb_resolved = resolve_public_building_type(base) if is_pb else {}
    except DictionaryCodeError as exc:
        print(f"[错误] {exc}")
        return 1
    pb_subtype = (
        str(pb_resolved.get("public_building_subtype") or "") if is_pb else ""
    )
    anchors = load_std_anchors()          # ★来源锚点（定额可溯源性判定，见 resolve_anchor）
    md_dir = os.path.join(pdir, "chapter_md")
    os.makedirs(md_dir, exist_ok=True)

    lines = [
        "# 接续契约（写章三批开工必读）",
        "",
        f"> 生成时间：{datetime.now():%Y-%m-%d %H:%M}　来源：`data.json` + `indicators.json` + `chapter_md/`。",
        "> 三批写章策略是「批间不信上文、只信文件」——**本文件就是每批开工第一步要读的文件**；",
        "> 每批收工后重跑本脚本，刷新「已落盘章节」一节，供下一批接续。",
        "",
        "## 一、唯一口径（数值只从这里取，禁从会话上下文或前序章节文本提取）",
        "",
        "| 项 | 值 | 来源 |",
        "|---|---|---|",
        f"| 单位全称 | {base.get('unit_name') or '【待补充数据】'} | data.json → base.unit_name |",
        # 委托单位（2026-09-29 接线）：1.1 委托句**只认这个值**；无值就写"委托……对该单位"，
        # 禁止凭记忆补专名（烟台曾写出无源区名被判 P0）。口径＝直接用平台数据，不做质量过滤。
        f"| 委托单位 | {base.get('entrust_unit') or '（未取得 → 1.1 写“委托……对该单位”，不写单位名）'}"
        " | data.json → base.entrust_unit |",
        f"| 审计期 | {base.get('audit_period') or '【待补充数据】'} | data.json → base.audit_period |",
        f"| 基准期 | {base.get('base_period') or '【待补充数据】'} | data.json → base.base_period |",
        f"| 建筑面积（m²） | {base.get('building_area') or '【待补充数据】'} | data.json → base.building_area |",
        f"| 用能人数 | {base.get('people_count') or '【待补充数据】'} | data.json → base.people_count |",
        (f"| 机构类型 | 公共建筑（{family.region}） / {pb_subtype} | data.json / indicators.json |"
         if is_pb else
         (f"| 机构类型 | 公共机构（浙江） / "
          f"{(ind.get('public_institution') or {}).get('subtype') or '【待补充数据】'} "
          "| data.json / indicators.json |"
          if is_zhejiang_pi else
         f"| 机构类型 | {ind.get('institution_type') or base.get('institution_category') or '【待补充数据】'} | data.json / indicators.json |")),
        f"| 报告族 | {family.label} | data.json → base.unit_type + base.province / indicators.json |",
        f"| 标准包 | {family.standard_pack or 'energy-audit-core/references/standards-values.md（山东公共机构）'} | 报告族路由 |",
    ]
    yearly_people = [
        f"{row.get('year')}年 {row.get('people_count')} 人"
        for row in (data.get("energy_yearly") or [])
        if isinstance(row, dict) and row.get("people_count")
    ]
    if yearly_people:
        lines.insert(
            len(lines) - 1,
            f"| 年度用能人数 | {'；'.join(yearly_people)} | "
            "data.json → energy_yearly[].people_count |",
        )
    if is_pb:
        lines += [
            f"| {key} | {value} | data.json → base.unit_func + base.children_func |"
            for key, value in public_building_dictionary_rows(pb_resolved)
        ]
        standard_id = {
            "agency_office": "DB37/T 5077-2016",
            "business_office": "DB37/T 5078-2024",
            "hotel": (
                "DB37/T 5076-2024"
                if is_shandong_pb
                else "DB33/T 760-2023"
            ),
            "hospital": "DB37/T 5079-2024",
        }.get(pb_subtype)
        if standard_id:
            lines.append(f"| standard_id | {standard_id} | 标准路由（内部标识） |")
            if not is_shandong_pb and pb_subtype == "hotel":
                lines += [
                    (
                        "| standard_name | "
                        f"{PUBLIC_BUILDING_AUDIT_BASIS.ZJ_HOTEL_STANDARD_TITLE} "
                        "| 报告正文引用名 |"
                    ),
                    "",
                    (
                        "> 浙江旅游饭店正文首次引用必须写标准全名"
                        "《旅游饭店单位综合能耗限额及计算方法》；"
                        "不得单独用 DB33/T 760-2023 代替标准名称，"
                        "后文统一写“该标准”。"
                    ),
                ]
        if is_shandong_pb and pb_subtype == "agency_office":
            lines += [
                "| standard_status | 废止 | DB37/T 5077-2016 |",
                "| legacy_override | true | 批准规则 |",
                "",
                (
                    "> DB37/T 5077-2016标准已于2024-10-09废止；"
                    "本项目因暂无现行替代标准，按批准规则作过渡兼容沿用。"
                ),
            ]
    lines += [
        "",
        "## 二、关键数字（正文引用必须与此一致）",
        "",
    ]

    if ind:
        if is_shandong_pb:
            labels = SHANDONG_PUBLIC_BUILDING_LABELS.get(
                pb_subtype, SHANDONG_PUBLIC_BUILDING_LABELS["business_office"]
            )
            quota_keys = ("约束值", "先进值")
        elif is_pb:
            labels = (PUBLIC_BUILDING_HOTEL_LABELS if pb_subtype == "hotel"
                      else PUBLIC_BUILDING_OFFICE_LABELS)
            quota_keys = ("约束值", "基准值", "引导值", "通用值", "先进值",
                          "3级（限额值）", "2级（约束值）", "1级（先进值）")
        elif is_zhejiang_pi:
            labels = ZHEJIANG_PUBLIC_INSTITUTION_LABELS
            quota_keys = (
                "约束值", "基准值", "引导值", "通用值", "先进值"
            )
        else:
            labels = INDICATOR_LABELS
            quota_keys = ("约束值", "基准值", "引导值")
        lines += [
            f"> 指标计算年度：{ind.get('year')}　计算时间：{ind.get('calculated_at')}",
            "",
            "| 指标 | 值 | 定额 | 标准与来源 | 评价结果 |",
            "|---|---|---|---|---|",
        ]
        for key, label, unit in labels:
            node = ind.get(key)
            if not isinstance(node, dict):
                continue
            value, _vkey = pick_value(node)
            bench = node.get("benchmark") or {}
            quota = " / ".join(
                str(bench.get(k)) for k in quota_keys if bench.get(k) is not None
            ) or "—"
            std = bench.get("标准") or "—"
            if is_pb and key == "water_indicator":
                industry_code = bench.get("行业代码") or ""
                category_name = bench.get("类别名称") or ""
                subitem = bench.get("分项名称") or ""
                if industry_code and category_name and subitem:
                    std = (
                        f"{std}（{industry_code} {category_name}—{subitem}）"
                    )
            if is_pb or is_zhejiang_pi:
                anchor = bench.get("来源") or "—"
                _anchored = bool(bench.get("来源"))
            else:
                anchor, _anchored = resolve_anchor(key, bench, anchors)
            grade_text = bench.get("评价结果") or "—"
            if is_pb and pb_subtype == "hotel" and key == "unit_comparable_energy":
                grade_text = {
                    "低于1级（先进值）": "低于引导值",
                    "低于2级（约束值）": "低于基准值",
                    "低于3级（限额值）": "低于约束值",
                    "高于3级（限额值）": "高于约束值",
                }.get(str(grade_text), grade_text)
            lines.append(
                f"| {label} | {value if value is not None else '【待补充数据】'} {unit} | {quota} "
                f"| {std}（来源 {bench.get('来源') or '—'}；锚点 {anchor}） | {grade_text} |"
            )
        baseline = ind.get("baseline") or {}
        usage = (baseline.get("usage") or {}) if isinstance(baseline, dict) else {}
        if usage:
            lines += ["", "### 能耗基准（第5.4 与第8章末段引用）", "", "| 品种 | 基准值 | 单位 | 取法 |", "|---|---|---|---|"]
            for name, item in usage.items():
                if isinstance(item, dict):
                    lines.append(
                        f"| {name} | {item.get('基准值')} | {item.get('单位') or ''} | {item.get('方法') or ''} |"
                    )
    else:
        lines.append("> ⚠️ 未找到 `indicators.json`：请先跑 `caliber_agent.py` 再写章（第5章与指标以它为唯一来源）。")

    if is_zhejiang_pb:
        lines += public_building_ch1_context_lines(base, data)
    if is_pb:
        lines += public_building_table_context_lines(data.get("buildings") or [])

    # 供暖与热价（2026-09-21 新增）：供暖热价只有一个来源 —— data.json → metering.*
    # （采集自 `ts_institution_scene.heat_price` / `heat_pay_type`）；
    # 禁止凭蓝本记忆或前序章节文本填数（此前 2.2 表2.1 的"热价89.61元/GJ"就属于无源写法）。
    metering = data.get("metering") or {}
    bld0 = (data.get("buildings") or [{}])[0] or {}
    heat_rows = []

    def _has(v) -> bool:
        return v is not None and str(v).strip() not in ("", "None", "0.0", "0")

    for label, val, src in (
        ("供暖缴费方式", metering.get("heat_pay_type"), "data.json → metering.heat_pay_type"),
        ("热价（元/GJ）", metering.get("heat_price"), "data.json → metering.heat_price"),
        ("计量热价（元/GJ）", metering.get("heat_measurement_price"),
         "data.json → metering.heat_measurement_price"),
        ("供热面积（m²）", metering.get("heat_area"), "data.json → metering.heat_area"),
        ("供热天数（天）", metering.get("heat_day"), "data.json → metering.heat_day"),
        ("供暖热源", bld0.get("heating_source"), "data.json → buildings[0].heating_source"),
        ("采暖期", bld0.get("heat_time"), "data.json → buildings[0].heat_time"),
    ):
        if _has(val):
            heat_rows.append((label, val, src))
    if heat_rows:
        lines += [
            "",
            "### 供暖与热价（第2.2 表2.1 / 第5.2.3 / 第6.1.1 引用）",
            "",
            "> 热价**只取自 data.json**（采集自 `ts_institution_scene`）；蓝本里的热价是别的项目的历史值，不得沿用。",
            "",
            "| 项 | 值 | 来源 |",
            "|---|---|---|",
        ]
        for label, val, src in heat_rows:
            lines.append(f"| {label} | {val} | {src} |")

    heat_pay_type = str(metering.get("heat_pay_type") or "").strip()
    if "按面积" in heat_pay_type:
        lines += [
            "",
            "> ⛔ 本项目按建筑面积计缴热费。按面积计费不要求热量表，"
            "不得写“未安装热量表”“供热量无法单独计量”“热力实物量数据缺失”，"
            "也不得列为问题、待核实项或整改建议；第6章 6.3 只写供暖面积、单价和费用。",
        ]

    # 空调与供暖控制方式（2026-09-29 接入）：第7章 7.1「C 类机会问题」第 1 个方向的**唯一**
    # 依据是 data.json → metering.cold_control_type（采集自 ts_institution_scene）。
    # 此前它只写在契约的"C 类只开放…"那句里、不显示值，写 7.1 时看不见 → C 类整类漏写。
    # 这里把它连同取值一并摆到台面上；缺键直接显示【待补充数据】，避免"库里填了、快照没接、
    # 报告里整类不写"这种静默漏写（2026-09-29 烟台法院实测缺键即源于快照早于接线）。
    _cc = metering.get("cold_control_type")
    _cc_show = _cc if _has(_cc) else "【待补充数据】"
    lines += [
        "",
        "### 空调与供暖控制方式（第7.1 C 类依据）",
        "",
        "> **唯一**取自 `data.json → metering.cold_control_type`（现场情况表登记值）。"
        "登记为非自动/无集中控制（如「人工控制」「半自动控制」）时，7.1 **应**写出该条 C 类"
        "机会问题；为空或「自动控制」时**不得写**该条。",
        "",
        "| 项 | 值 | 来源 |",
        "|---|---|---|",
        f"| 空调与供暖控制方式 | {_cc_show} | data.json → metering.cold_control_type |",
    ]

    # 第7.1.1 计量写作证据（2026-10-21）：此前契约只把“现场未获取到/待核实”
    # 当作缺省写法，作者看不到 0/1/空三态，遂把空字段误写成“未单独计量”。
    def _tri_text(value) -> str:
        if value is None or str(value).strip() in ("", "None"):
            return "空（正文省略该项，不得推断）"
        text = str(value).strip()
        if text.lower() in ("0", "false", "否", "无"):
            return f"{text}（明确无/未单独计量）"
        if text.lower() in ("1", "true", "是", "有"):
            return f"{text}（明确有/已单独计量）"
        return f"{text}（按原值表述，不作二元推断）"

    def _gas_use_text(value) -> str:
        if value is None or str(value).strip() in ("", "None"):
            return "空（正文省略该项，不得推断）"
        text = str(value).strip()
        if text.lower() in ("0", "false", "否", "无"):
            return f"{text}（明确不使用燃气）"
        if text.lower() in ("1", "true", "是", "有"):
            return f"{text}（明确使用燃气）"
        return f"{text}（按原值表述，不作二元推断）"

    water_aux = data.get("water_aux") or {}
    water_aux_rows = []
    for item in water_aux.get("greening") or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("irrigation_type") or "绿化灌溉")
        source = str(item.get("irrigation_source") or "").strip()
        water_aux_rows.append(
            (f"{label}{f'（{source}）' if source else ''}",
             _tri_text(item.get("is_metering")))
        )
    for item in water_aux.get("other") or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("water_system") or "其他特殊用水")
        water_aux_rows.append((label, _tri_text(item.get("is_metering"))))

    gas_rows = []
    for eq in data.get("equipment") or []:
        if not isinstance(eq, dict):
            continue
        name = str(eq.get("name") or "").strip()
        category = str(eq.get("category") or "").strip()
        gas_related = (
            any(k in f"{name}{category}" for k in (
                "燃气", "锅炉", "溴化锂", "厨房", "食堂",
            ))
            or eq.get("has_gas_use") not in (None, "")
            or eq.get("gas_value") not in (None, "")
            or eq.get("fuel_value") not in (None, "")
        )
        if not gas_related:
            continue
        gas_rows.append((
            name or "—",
            category or "—",
            _gas_use_text(eq.get("has_gas_use")),
            _tri_text(eq.get("independent_metering")),
        ))

    lines += [
        "",
        "### 第7.1.1 计量写作证据（0/1/空三态，强制）",
        "",
        "> **0/否/无 = 明确未单独计量；1/是/有 = 明确已单独计量；空 = 本次无该项状态证据。**"
        "空值只能省略该用途的计量结论，禁止改写成“未单独计量”“现场未获取到……资料”"
        "或“待进一步核实【待核实】”。厨房用水、灌溉用水、空调供暖补水、厨房炊事用气和"
        "供冷供热用气必须逐项独立判断，禁止合并成一句统一断言。",
        "",
        "| 项 | data.json 值 | 来源 |",
        "|---|---|---|",
        f"| 水表数量 | {metering.get('water_meters') if metering.get('water_meters') is not None else '空'} | metering.water_meters |",
        f"| 用水计量深度 | {metering.get('water_measured_depth') or '空'} | metering.water_measured_depth |",
        f"| 厨房用水单独计量 | {_tri_text(metering.get('water_kitchen_metering'))} | metering.water_kitchen_metering |",
        f"| 燃气表数量 | {metering.get('gas_meters') if metering.get('gas_meters') is not None else '空'} | metering.gas_meters |",
        f"| 供暖缴费方式 | {metering.get('heat_pay_type') or '空'} | metering.heat_pay_type |",
    ]
    if water_aux_rows:
        lines += ["", "| 附属用水用途 | 单独计量状态 |", "|---|---|"]
        for label, status in water_aux_rows:
            lines.append(f"| {label} | {status} |")
    if gas_rows:
        lines += [
            "",
            "| 燃气相关设备 | 分类 | 是否使用燃气 | 独立计量状态 |",
            "|---|---|---|---|",
        ]
        for row in gas_rows:
            lines.append("| " + " | ".join(row) + " |")
    lines += [
        "",
        "> 若字段与台账互相矛盾（例如计量计数为 0、但台账明确列有水表），先核对数据源；"
        "只有矛盾确需单位确认时才写清“哪两个证据冲突”并标红【待核实】，不得用笼统的"
        "“情况待进一步核实”代替判断。",
    ]

    # 第6章设备配图硬清单：每张上传图保留其字段语义。单字段只用设备名，
    # 多字段必须写成“设备名+字段名”，防止设备图、铭牌图、泵体图串义。
    photo_rows = equipment_photo_contract(data)
    photo_placement_rule = (
        "公共建筑四类供暖空调来源照片放 6.1 空调与供暖系统"
        "（含燃气/燃油冷热源）；其他燃气设备照片放 6.4。"
        if str((data.get("base") or {}).get("unit_type") or "").strip()
        == "公共建筑"
        else "用水设施照片放 6.2，燃气设备照片放 6.4。"
    )
    lines += [
        "",
        "### 第6章设备配图硬清单（每个图片字段逐项必写图注）",
        "",
        "> 设备只有一个非空图片字段时写 `图6.N 设备名`；同一设备有多个"
        "非空图片字段时，逐张写 `图6.N 设备名+字段名称`（正文不出现“+”号）。"
        "按“目标小节”列落位：信息机房 >100 kW 才单列，医疗设备仅在二级、"
        f"三级医院单列；{photo_placement_rule}"
        "不能因为同一系统下已有另一张图就省略。",
        "",
    ]
    if photo_rows:
        lines += [
            "| 必写图注文字 | 设备名 | 分类 | 目标小节 | 图片字段 | img_ids | 本地文件 |",
            "|---|---|---|---|---|---|---|",
        ]
        for caption_label, name, cat, section, field, ids, files in photo_rows:
            lines.append(
                f"| {caption_label} | {name} | {cat or '—'} | "
                f"{section or '—'} | {field} | {ids} | {files} |"
            )
    else:
        lines.append("（无设备图片字段：第6章不强制设备照片。）")

    catalog_state, catalog_rows, catalog_warning = photo_catalog_context(pdir)
    lines += [
        "",
        "### 照片事实目录（写具体图注前必读）",
        "",
        "> 具体品牌、型号、灯型、证书名称和图片内可见标题只能取自本表 "
        "`核验状态=pass` 的可见事实，或直接取自数据库绑定。"
        "核验状态为 `review` / `unverified` 时，只能使用中性、由数据库绑定支撑的图注，"
        "不得根据文件名或上下文猜测图片内容。",
        "",
    ]
    if catalog_state == "present":
        if catalog_rows:
            lines += [
                "| candidate_id | 可用章节 | 数据绑定 | 图片可见事实 | 建议图注 | 核验状态 |",
                "|---|---|---|---|---|---|",
            ]
            for row in catalog_rows:
                lines.append("| " + " | ".join(row) + " |")
        else:
            lines.append("（照片目录存在，但没有候选照片。）")
        if catalog_warning:
            lines += ["", f"> {catalog_warning}"]
    elif catalog_state == "invalid":
        lines.append("> ⚠️ `photo_catalog.json` 无法解析；写具体图注前必须重新生成。")
    else:
        lines += [
            "> ⚠️ 尚未生成 `photo_catalog.json`。写章前请运行：",
            "",
            "```text",
            "python ea-authoring/scripts/prepare_report_photos.py <项目> --catalog-only --vision",
            "```",
            "",
            "> 未生成目录时，作者只能使用数据库绑定或中性图注。",
        ]

    lines += ["", "## 三、已落盘章节（其余为待写；**禁止重复生成已存在的章**）", ""]
    order = [f"ch{i}.md" for i in range(1, 9)] + ["appendix.md"]
    found = []
    for name in order:
        path = os.path.join(md_dir, name)
        if os.path.isfile(path):
            found.append((name, first_heading(path), os.path.getsize(path)))
    if found:
        lines += ["| 文件 | 首标题 | 大小 |", "|---|---|---|"]
        for name, head, size in found:
            lines.append(f"| {name} | {head or '—'} | {size} B |")
    else:
        lines.append("（尚无落盘章节：本批为批1）")
    lines += [
        "",
        "## 四、术语与写法统一（跨批必须一致）",
        "",
        "- 称谓：首次出现用**单位全称**，其后可在括号内给简称；正文禁止「贵单位／本单位」。",
        "- 时间口径：`审计期`（被审计年度）、`基准期` 三个字不要混用；格式 `YYYY年M月—YYYY年M月`（全角 —）。",
        "- 指标名称：与第二节表格中的名称逐字一致（不同机构类型取水指标名称不同）。",
        "- 占位语义：`【待补充数据】`= 数据缺失待人工补录；`【待核验】`= 标准/定额未取得权威原文；`【待核实】`= 数据存疑已提请单位确认。",
        "- 措辞与禁词：见 `energy-audit-style/references/rules.md`（评价短语、禁词表、句法骨架）。",
        # ★2026-09-28 归因下沉（淄博一四八医院样板对照的产物）：此前"归因下沉三律"只写在
        #   rules.md 里，而本契约对 rules.md 只有一行路径引用——模型不读就绕过。此处改为
        #   把**最常踩的两条**写进契约正文（与蓝本小节同样的"正文注入"待遇）。
        "- **5.2 归因下沉（硬规则）**：各品种的总量图（图5.N）之后那一段**只写增量、"
        "增减率和波动区间**，出现「由于／因为／受…影响／与…有关／原因／导致」即判不合格；"
        "解释一律放到逐月段（图5.N+1）之后，且**只能挂设备与系统形式**（冷源/热源/末端/"
        "循环泵，须能在 data.json 的 buildings 或 equipment 里指认）**或现场事件**"
        "（新楼投用/区域停用/改造工程，须有字段或书面确认）；挂不上就写「成因待核实」，"
        "禁止写「与业务量／管理水平／节能意识有关」。",
        "- **7.1 三类问题**：A 数据异常类（证据=逐月实算数值）、B 实锤类（证据=字段为真）、"
        "C 机会类（证据=设备台账或现场事实）；三类都要写，但**禁止无证据条目**。"
        "C 类**当前只开放**：空调与供暖控制方式（`metering.cold_control_type`）、"
        "设备更新情况（`energy_saving.ac_replacement`／`lighting_replacement` 为 0 即未更新）、"
        "节水器具（`water_saving_fixture_replacement`）、充电桩（`charging_pile`）、"
        "第三方托管（`third_party_outsource`）；**光伏／储能／峰谷电价／电梯动能回收／"
        "水泵变频尚无采集字段，禁止写**。",
        # ★2026-09-29 依据锚点（决策 3-A）：7.1 的 B/C 类"能引则引"一处外部依据。
        #   锚点表已按"运行管理／既有改造设计／新建设计参照"三组整理，写作侧**查表**即可，不用翻标准库。
        "- **7.1 依据锚点（2026-09-29 用户定）**：B/C 类问题**能引则引**一处依据——标准条文／定量数据／"
        "设备原理三选一；**确实找不到就不写**（不加占位符、不硬凑、不判不合格）。引用纪律："
        "①融入句内，**禁括注**（（出自…）／（详见…））与只报号（依据 GB…）；②每条最多引 1 部规范"
        "（定额标准不计）；③**标题零条文**——7.1 标题句与 `7.2.N` 小标题只写现象/措施名；"
        "④引前先验适用条件：GB 55015-2021 第 3 章是**新建建筑设计**章，对既有建筑只能作参照/达标整改方向，"
        "**不得写成“违反”**（运行期义务看第 7 章，改造要求看第 4 章）。"
        "**锚点表**：`ea-authoring/references/chapter7-anchor-table.md`（含“常见问题→推荐锚点速配表”），写 7.1 前查表。",
        "- 数值引用：只从 `data.json` / `indicators.json` / `chapter5.md` 读取；**禁止引用前序章节文本里的数字**。",
        # ★2026-09-28 5.4 基准期可比性（用户定）：5.4 原为"直接套三条规则选基准年"，
        #   与规范样板"先论证三年为何不可比、再定基准期"的做法有落差。此规则写进契约正文，
        #   避免只在 chapter5-spec 里（写第5章时不一定翻到）。
        "- **5.4 先判可比性（硬规则）**：建筑能耗基准**不得一上来就套三条规则**——先按六要素"
        "论证各年是否可比：报告期内新增建筑/区域投用、区域停用、围护结构或系统改造、"
        "主要用能设备更换、用能人数或业务量重大变化、计量统计口径变化（每条须能指到**数据来源**，"
        "审核可追溯即可——**正文只写中文事实，不得出现英文字段名或反引号**）。"
        "**可比**→按三条规则取基准年；**可比但须说明**（仅命中节水器具更换等"
        "影响有限项）→ 仍按三条规则取值，正文写明事实与影响范围；**不可比**（命中新增建筑、区域停用、"
        "系统改造、主要设备更换等结构性项）→不得把机械取值当结论，"
        "表内基准值加「（仅供参考，基准期待重定）」，正文写不可比事实＋证据＋建议基准期"
        "（改造前最后一个完整年度或单位确认的连续 12 个月）＋「待单位确认后重算【待核实】」；"
        "不可比且无从选择时直接写【待核实】。**禁止**套用《公共机构能源费用托管实施规程》的"
        "托管基准口径（本包 5.4 是节能量核定口径）。",
        "",
    ]
    if is_shandong_pb:
        lines += [
            "### 山东公共建筑族专属规则（本批强制）",
            "",
            "- 第2章章名：**建筑概况**；不得出现“公共机构概况”。",
            "- 第6章：按公共建筑章节骨架组织，不套山东公共机构 6.1.1~6.1.6。",
            "- 标准归属：商务办公用 DB37/T 5078-2024；机关办公用 "
            "DB37/T 5077-2016（废止过渡）；三星/四星/五星酒店分别用 "
            "DB37/T 5076-2024 表7.0.2-1～3；医院用 DB37/T 5079-2024，"
            "并按三级综合/三级专科/二级及以下综合/二级及以下专科分表。",
            "- 指标只允许 `eA` 单位建筑面积供暖能耗、`eB` 单位建筑面积非供暖电耗；"
            "医院另用 `eC` 单位床位非供暖电耗。",
            "- 评价只有 **约束值、先进值** 两档；禁止出现“基准值/引导值”。",
            "- 折标系数从山东公共建筑包读取；不得出现 DB33、736、760 或浙江蓝本。",
            "- DB37/T 5077-2016 已于 2024-10-09 废止，仅限山东公共建筑 "
            "`B=机关办公` 作过渡兼容，并必须写明废止及沿用原因；不得用于其他地区、"
            "其他子类或替代成 5076/5078/5079。酒店缺星级、医院缺等级或综合/专科"
            "属性时停止计算并补采。",
            "- 写作指南：`ea-authoring/references/families/public-building/chapter-guides-1-4.md` / `chapter-guides-5-8.md`。",
            "",
        ]
    elif is_zhejiang_pb:
        lines += [
            "### 公共建筑族专属规则（本批强制）",
            "",
            "- 第2章章名：**建筑概况**；不得出现“公共机构概况”。",
            "- 第6章：**6.1 用电 / 6.2 用水 / 6.3 其他**；不套公共机构 R7 的 6.1.1~6.1.6。",
            "- 折标：电力 **0.1229**；饭店新水 **0.2571**。",
            "- 736 按省级/市级/县级（场馆按科技馆/文化馆/博物馆）；"
            "760 按星级取原表值，报告三档统一映射为约束值/基准值/引导值，"
            "评价采用公共机构四档短语。",
            "- 可分项计量的特殊/食堂/浴室/健身按标准剔除；2005 年前无中央空调办公建筑 ×1.2。",
            "- 写作指南：`ea-authoring/references/families/public-building/chapter-guides-1-4.md` / `chapter-guides-5-8.md`。",
            "- **上文公共机构的 5.4 托管基准、7.1 C 类八方向、公共机构 8 章口径不适用于本族**；以本族指南为准。",
            "",
        ]
    elif is_zhejiang_pi:
        lines += [
            "### 浙江公共机构族专属规则（本批强制）",
            "",
            "- 行政机关、科技馆/文化馆/博物馆使用 DB33/T 736-2021；"
            "普通高等院校使用 DB33/T 737-2021；二级及以上医疗机构使用 DB33/T 738-2021。",
            "- 评价统一为约束值、基准值、引导值三档；不得输出山东公共建筑的"
            "“约束值/先进值”二档作为本族主结论。",
            "- 电力折标为 0.1229 kgce/kWh；报告中不得出现山东公共机构 0.31 等价值口径。",
            "- 一级医院、成人高校、自考高校、普通中小学不得套用本包标准。",
            "- 738 的可比单位面积能耗须披露门急诊人次和开放床位修正；"
            "736 的 2005 年前无中央空调修正须披露适用条件。",
            "- 公共机构的 5.4 托管基准、7.1 C 类八方向继续适用；"
            "但定额数值、表号和评价档位必须服从浙江公共机构包。",
            "",
        ]
    lines += [
        "## 五、本批蓝本（形态参照，**只学形态**）",
        "",
        "| 项 | 值 |",
        "|---|---|",
        ("| 蓝本文件 | `energy-audit-report/references/families/public-building/blueprint.md` |"
         if is_zhejiang_pb else
         "| 蓝本文件 | 无山东公共建筑专属蓝本；按公共建筑章节指南形态写作，"
         "不得借用浙江蓝本 |"
         if is_shandong_pb else
         "| 蓝本文件 | 无浙江公共机构专属蓝本；按公共机构章节指南和浙江标准包写作，"
         "不得混入山东定额值 |"
         if is_zhejiang_pi else
         "| 蓝本文件 | `energy-audit-report/references/audit-examples.md` |"),
        ("| 本机构类型小节 | 整篇（去事实化浙江公共建筑蓝本） |"
         if is_zhejiang_pb else
         "| 本机构类型小节 | 公共建筑章节骨架（只学形态） |"
         if is_shandong_pb else
         "| 本机构类型小节 | 公共机构章节骨架（只学形态） |"
         if is_zhejiang_pi else
         f"| 本机构类型小节 | {blueprint_section(ind.get('institution_type'), base.get('institution_category'))} |"),
        "| 可复用（形态 + 固定表述） | 章节骨架 / 表格习惯 / 措辞粒度；1.1 定义段、1.3 三段式、1.5 审计过程、1.6 依据清单、4.1 计量六条等固定表述（5.3 指标定义/公式符号/变量说明/结论句由脚本模板确定性生成并锁定，不属 author 可复用/可改写表述） |",
        "| **必须替换为本项目数据** | 单位名 / 地址 / 人数 / 面积 / 能耗 / 费用 / 设备 / 定额取值 / 问题与建议 |",
        "| 交付前自检 | `python <skills>/ea-validation/scripts/verify_variables_provenance.py <项目名> [--blueprint <本类成稿.md>]` |",
        "",
        "> 用法：批1（封面+第1~4章）参照下文的「报告结构 / 报告编写要点 / 表格骨架」；"
        "批2/批3（第5~8章）参照「指标口径 / 节能潜力·问题清单」。",
        "> **下文是另一个项目的成稿摘录**：学它的骨架、表格习惯、措辞粒度与固定表述；"
        "里面的单位名/地址/人数/面积/能耗/费用/设备/定额取值**一律不得沿用**"
        "（交付前由 `verify_variables_provenance.py` 抓变量泄漏）。",
        "",
    ]

    # 5.1 蓝本正文注入（2026-09-20「钩子 1」）：不再只给路径，直接把本类小节切进来——
    #     契约里只写"去读某文件"，模型不读就绕过去了；正文进契约后，读不读不再是选择。
    if not args.no_blueprint_body:
        if is_zhejiang_pb:
            _head, _body, _trunc, _warn = public_building_blueprint_body(
                args.blueprint_limit, "浙江"
            )
        elif is_shandong_pb:
            _head, _body, _trunc, _warn = public_building_blueprint_body(
                args.blueprint_limit, "山东"
            )
        elif is_zhejiang_pi:
            _head, _body, _trunc, _warn = (
                "",
                "",
                False,
                "⚠️ 浙江公共机构暂无专属蓝本；本次只按章节指南和项目数据写作，"
                "禁止借用山东公共机构蓝本中的定额和评价口径。",
            )
        else:
            _head, _body, _trunc, _warn = blueprint_body(
                ind.get("institution_type"), base.get("institution_category"),
                args.blueprint_limit)
        lines += ["### 5.1 蓝本正文（本批形态参照）", ""]
        if _warn:
            lines += [f"> {_warn}", ""]
        else:
            lines += [f"来源小节：`{_head.lstrip('# ').strip()}`", "",
                      "```markdown", _body, "```", ""]
            if _trunc:
                lines += [f"> ⚠️ 小节超长（>{args.blueprint_limit} 字符）已截断——"
                          "需要后半段请直接打开蓝本文件；截断不影响形态参照。", ""]

    lines += [
        "## 六、本批可用素材（写作输入；先用现成的，不要临场编）",
        "",
    ]
    lines += management_context_lines(data)

    # 6.1 第7章诊断素材（S3 产出）
    diag = diagnosis_digest(pdir)
    diag_path = os.path.join(pdir, DIAGNOSIS_FILE)
    if diag:
        lines += [
            f"**第7章诊断素材**：`<项目>/{DIAGNOSIS_FILE}`（S3 产出，共 {len(diag)} 条，按严重度排序）",
            "",
            "| # | 诊断出的问题 | 严重程度 |",
            "|---|---|---|",
        ]
        for i, (title, sev) in enumerate(diag, 1):
            lines.append(f"| {i} | {title} | {sev} |")
        lines += [
            "",
            "> **使用规则（写 7.1 前必读原文）**：",
            "> 1. 素材里的「推断原因」是**候选**（带置信度）——必须用本项目台账/逐月数据验证后再写，**不得直接当结论**；验证不了就写「疑似」并注明待核实。",
            "> 2. 素材里的「建议措施」及节能率/投资级别/回收期是**通用区间**，写进 7.2 前须与本项目实际（设备型号/投资额/运行工况）对齐，或明确标注为参考区间。",
            "> 3. `critical` / `warning` 的条目**必须**进 7.1；再按 `chapter-guides-6-8.md` 第7章的「实锤类」规则补足；问题条数 = 数据异常类（素材） + 实锤类，与 7.2 建议一一对应。",
            "> 4. 素材只覆盖「数据异常类」，**不能替代**实锤类问题（计量/设备/围护结构）。",
            "",
        ]
    elif os.path.isfile(diag_path):
        lines += [f"- 第7章诊断素材存在但未解析出条目：`{diag_path}`（请人工查看）", ""]
    else:
        lines += [
            f"- ⚠️ **无第7章诊断素材**（`{DIAGNOSIS_FILE}` 不存在）：请确认 S3（datava `--mode DATA_CHECK`）已跑；",
            "  7.1 只能按 `chapter-guides-6-8.md` 第7章的规则从本项目数据自行归纳，**不得编造异常**。",
            "",
        ]

    # 6.2 同类成稿参考（按章取全文）
    inst_cat = base.get("institution_category") or ""
    lines += [
        "**同类成稿参考（按章取全文）**：`reference_library.search_local_references(chapter, tags)`"
        "（本地打分、离线可用；无同类型时返回空并给出 note，**不要用不相关报告充当参考**）",
        "",
        (f"- tags 至少含 `institution_category={inst_cat or '【待补充数据】'}`、"
         f"`building_subtype={pb_subtype}`；`chapter` 取本章名（如 `第7章`）。"
         if is_pb else
         f"- tags 至少含 `institution_category={inst_cat or '【待补充数据】'}`；`chapter` 取本章名（如 `第7章`）。"),
        "- 想跨库扩大召回：`energy_audit_rag_search`（多路召回 + 重排，返回带 route/rerank 可解释）。",
        "- **查依据/条文原文**（定额出自哪一条、规范怎么要求、办法怎么规定）："
        "`energy_audit_rag_search(query, kbs=\"standards\")` —— 命中定额标准库 + 技术规范库的"
        "**条文**（`kind=standard_clause`）。它**不是**同类成稿：可作依据引用，"
        "**不得**照它的写法仿报告段落。",
        "- 「参考什么」的完整决策表见 `energy-audit-core/references/WORKFLOW.md` 第六节。",
        "",
    ]

    # 七、参考证据登记（钩子 2）：先把模板备好，再把当前登记状态照出来
    ensure_evidence_log(md_dir)
    _ev_path, ev_counts, _ev_exists = evidence_log_state(pdir)
    ev_rows = "；".join(
        f"{c} {'✓ ' + str(ev_counts[c]) + ' 行' if ev_counts[c] else '— 0 行'}"
        for c in REQUIRED_EVIDENCE_CHAPTERS)
    lines += [
        "## 七、参考证据登记（**S14 闸门会查**）",
        "",
        f"- 台账文件：`chapter_md/{EVIDENCE_LOG_NAME}`（本次已确保存在；有内容不会被覆盖）",
        f"- 必需登记章节：{'、'.join(REQUIRED_EVIDENCE_CHAPTERS)}",
        f"- 当前登记状态：{ev_rows}",
        "",
        "> 每查一次同类成稿/标准条文，就往台账加一行："
        "`| 章 | 检索入口 | 命中来源（文件/库） | 采用了什么 | 落到哪节 |`。",
        "> **查不到也要写**「未命中：<原因>」——空白区分不出「没查」和「忘了填」，空白记 P0。",
        "> 交付前跑："
        "`python <skills>/ea-validation/scripts/verify_retrieval_evidence.py <项目名>`。",
        "",
        "## 八、本批开工/收工检查",
        "",
        "- [ ] 开工：已读本文件；数值口径与第一节一致",
        "- [ ] 开工：写第 6/7 章前已读第六节列出的素材（尤其第7章诊断素材原文）",
        "- [ ] 写章：每次参考都登记到第七节的台账（含「未命中」的情形）",
        "- [ ] 写章：只写 `chapter_md/` 中尚不存在的章（见第三节）",
        "- [ ] 收工：本章已落盘 `chapter_md/chN.md`，并**重跑本脚本**刷新第三节",
        "",
    ]

    out = os.path.join(md_dir, "_context.md")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    if not args.quiet:
        print(f"[契约] 已生成/刷新：{out}")
        print(f"       已落盘章节 {len(found)} 个：" + ("、".join(n for n, _, _ in found) if found else "（无，批1）"))
        if ind and not is_pb and not is_zhejiang_pi:
            missing = [
                label for key, label, _ in INDICATOR_LABELS
                if isinstance(ind.get(key), dict)
                and not resolve_anchor(key, ind[key].get("benchmark") or {}, anchors)[1]
            ]
            if missing:
                print(f"       ⚠️ 以下指标的定额值缺「原文锚点」（建议跑 verify_benchmark_sources.py 并补锚点）：{'、'.join(missing)}")
            else:
                print("       ✅ 指标定额锚点齐全（缺失时按 (标准号, 表号) 在 standards-values.md 定位）")
        elif ind and (is_pb or is_zhejiang_pi):
            if is_shandong_pb:
                labels = SHANDONG_PUBLIC_BUILDING_LABELS.get(
                    pb_subtype,
                    SHANDONG_PUBLIC_BUILDING_LABELS["business_office"],
                )
            elif is_zhejiang_pb:
                labels = (
                    PUBLIC_BUILDING_HOTEL_LABELS
                    if pb_subtype == "hotel"
                    else PUBLIC_BUILDING_OFFICE_LABELS
                )
            else:
                labels = ZHEJIANG_PUBLIC_INSTITUTION_LABELS
            missing = [
                label for key, label, _ in labels
                if isinstance(ind.get(key), dict)
                and ind[key].get("benchmark") is not None
                and not (ind[key].get("benchmark") or {}).get("来源")
            ]
            if missing:
                print(f"       ⚠️ 以下地区标准指标缺「来源/表号」：{'、'.join(missing)}")
            else:
                print("       ✅ 地区标准指标来源/表号齐全")
    return 0


if __name__ == "__main__":
    sys.exit(main())
