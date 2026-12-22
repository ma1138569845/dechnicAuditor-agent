"""V3 REPORT_REVIEW — 报告生成后审查。

三条主线：
    跨章数据一致性  第2章面积 vs 第5章面积、第4章能耗 vs 第5章能耗、与 data.json 对齐
    章节完整性      1~8章齐备、1.6省级规章≥3条、第6章动态H3、第8章平铺结论
    格式规范        字体/字号/行距/缩进/对齐/表格行高（对齐 tools/energy_audit/format_spec.py 的 FormatSpec）

产出：report_review.json + report_review.txt
存在 P0 时进程以退出码 2 结束，上游据此 kanban_block。
"""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from lxml import etree

from .common import (
    SEV_P0,
    SEV_P1,
    SEV_P2,
    Finding,
    ReviewResult,
    build_result,
    fmt_num,
    project_data_path,
    project_dir,
    read_json,
    safe_float,
    with_artifacts,
    write_json,
    write_text,
)

MODE = "REPORT_REVIEW"

EXPECTED_CHAPTERS: tuple[int, ...] = tuple(range(1, 9))
MIN_PROVINCE_RULES = 3
MIN_CHAPTER6_H3 = 3
MIN_TABLES = 5
AREA_TOLERANCE_PCT = 1.0
ENERGY_TOLERANCE_PCT = 1.0
FORMAT_SAMPLE_LIMIT = 3
BODY_MIN_CHARS = 24  # 短于此长度的段落视为表题/图注，不参与正文格式判定
PLATFORM_LANGUAGE_BAD = (
    "平台未登记", "待平台补录", "平台登记", "未登记", "系统数据",
)
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# 合规占位登记表（可选）：<项目>/missing_items.json
# 结构：{"items":[{"field":"beds_count","label":"床位数","location":"5.3.4","reason":"…"}]}
# 命中登记的占位按 P1 记录（如实呈现数据缺失），未登记的仍按 P0 阻塞。
MISSING_REGISTRY_FILE = "missing_items.json"

# 图注/表题（居中），不参与正文对齐/行距/缩进判定；字号与加粗不判
# （format-spec 与装配脚本对图注字号表述不一致，避免制造新的矛盾）
RE_BODY_TABLE_CAPTION = re.compile(r"^表\s*\d+\.\s*\d+\s+\S")
RE_APPENDIX_TABLE_CAPTION = re.compile(r"^表\s*(\d+)\s+\S")
RE_APPENDIX_HEADING = re.compile(r"^附录\s*(\d+)\s*[：:]")
RE_CAPTION = re.compile(r"^(?:图\s*\d+\.\d+|表\s*\d+\.\d+|表\s*\d+)\s+\S")
RE_TABLE_CAPTION = RE_BODY_TABLE_CAPTION
# 合法无表号的表（来源：封面三张信息表由装配脚本直写）
CAPTIONLESS_ALLOWED = {
    "能源审计机构信息表", "能源审计组人员名单", "能源审计配合人员名单",
}

# 第5章「写作参考」类数据表（2026-09-20 新增专项检查）：规范 5.1 无表，
# 参考数据只以文字行保留；若被渲染进正文 → P1（此前以「无表题豁免」身份长期漏检）
CH5_REF_TABLES = {
    "能源消费结构", "能源消费结构表", "逐年能耗对比", "逐年能源消费对比",
}
FMT_CAPTION = {"align": 1}
KIND_LABELS = {
    "h1": "一级标题",
    "h2": "二级标题",
    "h3": "三级标题",
    "body": "正文",
    "caption": "图注/表题",
}


def is_appendix2_table(blocks: Sequence[Block], index: int) -> bool:
    """判断表格是否位于附录2；该附录的宽表按装配规则使用 0.8cm 行高。"""
    appendix_number = 0
    for block in blocks[:index]:
        if block.kind != "p":
            continue
        match = RE_APPENDIX_HEADING.match(block.text.strip())
        if match:
            appendix_number = int(match.group(1))
    return appendix_number == 2

REQUIRED_TABLES: tuple[str, ...] = (
    "能源审计机构信息表",
    "能源审计组人员名单",
    "能源审计配合人员名单",
)

PLACEHOLDERS: tuple[tuple[str, str], ...] = (
    ("【待补充数据】", "待补充数据占位符"),
    ("【待补充】", "待补充占位符"),
    ("【XX", "XX 占位符"),
    ("YYYY年M月", "日期占位符"),
    ("待LLM生成", "LLM 占位符"),
    ("TODO", "TODO 标记"),
)

# 对齐 tools/energy_audit/format_spec.py 的 FormatSpec
FMT_BODY = {"font": "宋体", "size": 12.0, "line_spacing": 1.5, "indent_pt": 24.0, "align": 3}
FMT_H1 = {"font": "宋体", "size": 15.0, "bold": True, "align": 1}
FMT_H2 = {"font": "宋体", "size": 14.0, "bold": True, "align": 0}
FMT_H3 = {"font": "宋体", "size": 12.0, "bold": True, "align": 0}
TABLE_ROW_HEIGHT_EMU = 363600  # Cm(1.01)
TABLE_ROW_HEIGHT_TOL = 12000


def _load_chapter6_router():
    """加载仓库内唯一路由与附件槽位契约；缺失时由快照字段兜底。"""
    here = Path(__file__).resolve()
    candidates = [
        parent / "tools" / "energy_audit" / "project_data.py"
        for parent in here.parents
    ]
    candidates.append(
        Path.cwd() / "tools" / "energy_audit" / "project_data.py"
    )
    seen = set()
    for candidate in candidates:
        if candidate in seen or not candidate.is_file():
            continue
        seen.add(candidate)
        spec = importlib.util.spec_from_file_location(
            "report_review_chapter6_project_data",
            candidate,
        )
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        router = getattr(module, "chapter6_route_for_equipment", None)
        photo_slots = getattr(module, "equipment_photo_slots", None)
        public_building_hvac = getattr(
            module,
            "equipment_requires_public_building_hvac_photo",
            None,
        )
        if callable(router):
            return (
                router,
                photo_slots if callable(photo_slots) else None,
                public_building_hvac if callable(public_building_hvac) else None,
            )
    return None, None, None


(
    _CHAPTER6_ROUTER,
    _EQUIPMENT_PHOTO_SLOTS,
    _EQUIPMENT_REQUIRES_PUBLIC_BUILDING_HVAC_PHOTO,
) = _load_chapter6_router()


def _load_public_building_table_contracts():
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "tools" / "energy_audit" / "public_building_table.py"
        if not candidate.is_file():
            continue
        spec = importlib.util.spec_from_file_location(
            "report_review_public_building_table",
            candidate,
        )
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    raise ImportError("无法加载公共建筑建筑信息统计表字段目录")


_PUBLIC_BUILDING_TABLE = _load_public_building_table_contracts()

_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

RE_CHAPTER = re.compile(r"^第\s*([0-9]+|[一二三四五六七八九])\s*章")
RE_H2 = re.compile(r"^(\d+)\.(\d+)(?![.\d])")
RE_H3 = re.compile(r"^(\d+)\.(\d+)\.(\d+)")
# 2026-09-29：增加"建筑面积与数字之间的连接词"捕获组（第 1 组），用于排除**标准条文阈值**。
_RE_AREA = (
    r"(?:总?建筑面积|建筑总面积)([^0-9]{0,16})([0-9][0-9,]*(?:\.[0-9]+)?)\s*(万)?\s*"
    r"(?:m2|m²|平方米|㎡)"
)
RE_AREA = re.compile(_RE_AREA)

# 面积阈值语：引标准条文时常见「建筑面积不低于 20000m² 且采用集中空调的公共建筑，应设置…」，
# 其中数字是**标准阈值**、不是本项目面积陈述。实测（2026-09-29）：7.1 引 GB 55015-2021 第 3.3.6 条
# 后，山东（20,549.74 vs 条文 20,000）被判极差 2.75% P0、烟台（24,300 vs 20,000）被判 21.5% P0——
# 两条都是误报。凡"建筑面积 + 阈值语 + 数字"一律不计入本项目面积陈述。
_AREA_THRESHOLD_WORDS = ("不低于", "不少于", "不超过", "不高于", "不超出",
                         "大于", "小于", "≥", "≤")
RE_TCE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(?:tce|吨标(?:准)?煤)")
RE_LIST_ITEM = re.compile(r"^(?:[（(]?\d+[)）\.、]|[·•\-—])")


# ================================================================
#  docx 结构解析
# ================================================================

@dataclass(frozen=True)
class Block:
    kind: str  # 'p' | 'tbl'
    index: int  # 文档内块序号
    text: str = ""
    obj: Any = None
    chapter: int = 0


def _chapter_number(text: str) -> int:
    match = RE_CHAPTER.match(text)
    if not match:
        return 0
    token = match.group(1)
    return int(token) if token.isdigit() else _CN_DIGITS.get(token, 0)


def parse_blocks(document: Any) -> list[Block]:
    """按文档顺序遍历段落与表格，并标注所属章节。"""
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = document.element.body
    paragraph_map = {p._element: p for p in document.paragraphs}
    table_map = {t._element: t for t in document.tables}

    blocks: list[Block] = []
    chapter = 0
    for index, child in enumerate(body.iterchildren()):
        if child.tag == qn("w:p"):
            paragraph = paragraph_map.get(child) or Paragraph(child, document)
            text = paragraph.text.strip()
            found = _chapter_number(text)
            if found:
                chapter = found
            blocks.append(Block("p", index, text, paragraph, chapter))
        elif child.tag == qn("w:tbl"):
            table = table_map.get(child) or Table(child, document)
            blocks.append(Block("tbl", index, "", table, chapter))
    return blocks


def chapter_text(blocks: Sequence[Block], chapter: int) -> str:
    return "\n".join(b.text for b in blocks if b.kind == "p" and b.chapter == chapter and b.text)


def chapter_tables(blocks: Sequence[Block], chapter: int) -> int:
    return sum(1 for b in blocks if b.kind == "tbl" and b.chapter == chapter)


def _xml_root(document_xml: str):
    payload = re.sub(r"^\s*<\?xml.*?\?>", "", document_xml, count=1, flags=re.DOTALL)
    try:
        return etree.fromstring(payload.encode("utf-8"))
    except etree.XMLSyntaxError:
        wrapper = (
            '<root xmlns:w="http://schemas.openxmlformats.org/'
            'wordprocessingml/2006/main">'
            f"{payload}</root>"
        )
        return etree.fromstring(wrapper.encode("utf-8"))


def _paragraph_direct_text(paragraph) -> str:
    """返回段落自身文字；嵌套文本框的子段落单独处理。"""
    p_tag = W_NS + "p"
    t_tag = W_NS + "t"
    separators = {W_NS + "tab", W_NS + "br", W_NS + "cr"}
    parts: list[str] = []
    for node in paragraph.iter():
        if node is paragraph:
            continue
        ancestor = node.getparent()
        while ancestor is not None and ancestor.tag != p_tag:
            ancestor = ancestor.getparent()
        if ancestor is not paragraph:
            continue
        if node.tag == t_tag:
            parts.append(node.text or "")
        elif node.tag in separators:
            parts.append(" ")
    return "".join(parts)


def _paragraph_style_id(paragraph) -> str:
    style = paragraph.find(f"./{W_NS}pPr/{W_NS}pStyle")
    if style is None:
        return ""
    return str(style.get(W_NS + "val") or "").lower()


def _inside_table_or_textbox(paragraph) -> bool:
    containers = {W_NS + "tbl", W_NS + "txbxContent"}
    ancestor = paragraph.getparent()
    while ancestor is not None:
        if ancestor.tag in containers:
            return True
        ancestor = ancestor.getparent()
    return False


def _chapter_xml_paragraph_texts(document_xml: str) -> dict[int, list[str]]:
    """按正文章界提取第1—8章全部段落；段内拼接，段间保持分离。"""
    if not document_xml:
        return {}
    root = _xml_root(document_xml)
    p_tag = W_NS + "p"
    heading_map = {}
    for paragraph in root.iter(p_tag):
        if _inside_table_or_textbox(paragraph):
            continue
        if _paragraph_style_id(paragraph).startswith("toc"):
            continue
        match = RE_CHAPTER.match(_paragraph_direct_text(paragraph).strip())
        if not match:
            continue
        token = match.group(1)
        chapter = int(token) if token.isdigit() else _CN_DIGITS.get(token, 0)
        if 1 <= chapter <= 8:
            # 目录与正文可能重复；最后一个匹配项是正文标题。
            heading_map[paragraph] = chapter

    texts_by_chapter: dict[int, list[str]] = {}
    chapter = 0
    for paragraph in root.iter(p_tag):
        if paragraph in heading_map:
            chapter = heading_map[paragraph]
            continue
        text = _paragraph_direct_text(paragraph)
        compact = re.sub(r"\s+", "", text)
        if (
            not _inside_table_or_textbox(paragraph)
            and (compact.startswith("附录") or RE_CHAPTER.match(text.strip()))
        ):
            chapter = 0
        if 1 <= chapter <= 8 and text:
            texts_by_chapter.setdefault(chapter, []).append(text)
    return texts_by_chapter


def check_global_platform_language(
    blocks: Sequence[Block],
    *,
    document_xml: str = "",
) -> list[Finding]:
    """第1—8章全报告禁用平台管理语言（段落、表格、文本框均扫描）。

    “平台”本身及“信息化平台、智能控制平台、创新平台”等正常业务表述
    不在禁用词表中。精确禁用词命中时一律 P0，不允许白名单覆盖。
    """
    texts_by_chapter: dict[int, list[str]] = {}
    for block in blocks:
        if not 1 <= block.chapter <= 8:
            continue
        texts = texts_by_chapter.setdefault(block.chapter, [])
        if block.kind == "p" and block.text:
            texts.append(block.text)
        elif block.kind == "tbl" and block.obj is not None:
            try:
                for row in block.obj.rows:
                    texts.extend(
                        str(getattr(cell, "text", "") or "")
                        for cell in row.cells
                    )
            except Exception:
                continue

    for chapter, texts in _chapter_xml_paragraph_texts(document_xml).items():
        texts_by_chapter.setdefault(chapter, []).extend(texts)

    hit_chapters: list[int] = []
    hits: list[str] = []
    for chapter, texts in sorted(texts_by_chapter.items()):
        compact_texts = [re.sub(r"\s+", "", text) for text in texts]
        chapter_hits = [
            term
            for term in PLATFORM_LANGUAGE_BAD
            if any(term in text for text in compact_texts)
        ]
        if chapter_hits:
            hit_chapters.append(chapter)
            hits.extend(term for term in chapter_hits if term not in hits)

    if not hits:
        return []
    locations = "、".join(f"第{chapter}章" for chapter in hit_chapters)
    location = f"全文（{locations}）" if locations else "全文"
    return [Finding(
        code="V3.STRUCT.PLATFORM_LANGUAGE",
        category="写作规范",
        severity=SEV_P0,
        title="第1—8章出现平台管理语言",
        detail=(
            f"命中：{'、'.join(hits)}；"
            f"位置：{locations or '全文'}"
        ),
        location=location,
        expected=(
            "使用资料、现场核查、统计台账或账单凭证口径；"
            "允许信息化平台、智能控制平台、创新平台等正常表述"
        ),
        actual="、".join(hits),
        suggestion=(
            "删除平台状态语言，按证据来源改写；无证据项登记到 "
            "missing_items.json 并使用【待补充数据】"
        ),
    )]


def check_management_document_consistency(
    blocks: Sequence[Block],
    raw: dict[str, Any],
) -> list[Finding]:
    """检查第3章是否把“附件解析失败”误写成“管理制度不存在”。

    - 只要制度字段为 1 且 management_files 有值，制度文件存在即已确认；
      报告不得写“未见制度/未建立制度/未制定管理制度”。
    - 附件尚未完成文字提取时，报告也不得据此推断机构、岗位、目标或考核
      机制不存在；这类否定事实没有可核对的文本依据。
    """
    energy_saving = [
        row for row in (raw.get("energy_saving") or [])
        if isinstance(row, dict)
    ]
    energy_saving.sort(
        key=lambda row: int(safe_float(row.get("statistical_year"))),
        reverse=True,
    )
    target = next(
        (
            row for row in energy_saving
            if str(row.get("energy_management")).strip() in {"1", "True", "true"}
            and str(row.get("management_files") or "").strip()
        ),
        None,
    )
    management = raw.get("management") or {}
    source_files = str(management.get("source_management_files") or "").strip()
    if target is None and source_files:
        target = {
            "energy_management": management.get("source_management_flag"),
            "management_files": source_files,
        }
    if target is None:
        return []

    ch3 = chapter_text(blocks, 3)
    if not ch3:
        return []

    names = [
        str(name).strip()
        for name in (management.get("source_attachment_names") or [])
        if str(name).strip()
    ]
    if not names:
        names = [
            str(row.get("name") or "").strip()
            for row in (management.get("attachment_diagnostics") or [])
            if isinstance(row, dict) and str(row.get("name") or "").strip()
        ]
    file_label = "、".join(names) or source_files or str(
        target.get("management_files") or ""
    )

    org = str(management.get("management_org") or "").strip()
    policy = str(management.get("management_policy") or "").strip()
    excerpt = str(management.get("management_document_excerpt") or "").strip()
    status = str(management.get("attachment_processing_status") or "").strip()
    diagnostics_failed = any(
        row.get("download_status") not in {"downloaded", "cached"}
        or row.get("extraction_status") not in {"text_layer", "ocr"}
        for row in (management.get("attachment_diagnostics") or [])
        if isinstance(row, dict)
    )
    extraction_usable = (
        not diagnostics_failed
        and (bool(org or policy or excerpt) or status in {"processed", "text_extracted"})
    )

    system_denial = re.compile(
        r"(?:(?:未见|未发现|不存在|缺少)[^。；\n]{0,20}"
        r"(?:能源管理制度|节能管理制度|管理制度文件|管理办法)"
        r"|(?:未建立|未制定)"
        r"(?:能源管理制度|节能管理制度|管理制度文件|管理办法))"
    )
    absent_management_fact = re.compile(
        r"(?:未见|未发现|未建立|未制定|未下达|未设立|未单独设立|"
        r"尚未建立|不存在|缺少|未形成)"
        r"[^。；\n]{0,36}(?:能源管理机构|能源管理岗位|岗位职责|"
        r"节能目标|能源管理方针|管理方针|能耗定额|能耗下降指标|"
        r"能耗指标|能耗统计台账|统计台账|考核机制|管理闭环)"
    )
    org_denial = re.compile(
        r"(?:未设立|未建立|未单独设立|不存在)[^。；\n]{0,30}能源管理机构"
    )
    policy_denial = re.compile(
        r"(?:未建立|未制定|尚未建立|不存在)[^。；\n]{0,30}"
        r"(?:能源管理制度|能源管理方针|管理方针|节能目标)"
    )

    findings: list[Finding] = []
    seen = set()
    for block in blocks:
        if block.kind != "p" or block.chapter != 3 or not block.text:
            continue
        for sentence in re.split(r"(?<=[。；！？，,\n])", block.text):
            sentence = sentence.strip()
            if not sentence or sentence in seen:
                continue
            probe = re.sub(r"\s+", "", sentence)
            reason = ""
            if system_denial.search(probe):
                reason = "已填写有制度且存在制度文件，正文却否认制度存在"
            elif not extraction_usable and absent_management_fact.search(probe):
                reason = (
                    "管理制度附件尚未完成文字提取，正文却推断管理要素不存在"
                )
            elif org and org_denial.search(probe):
                reason = "已提炼出机构职责，正文却写成未设立能源管理机构"
            elif policy and policy_denial.search(probe):
                reason = "已提炼出目标方针，正文却写成未建立相关制度或目标"
            if not reason:
                continue
            seen.add(sentence)
            status_label = status or "未处理"
            findings.append(Finding(
                code="V3.CH3.MGMT_DOC_CONTRADICTION",
                category="管理资料一致性",
                severity=SEV_P0,
                title="第3章把附件处理状态误写为管理事实",
                detail=(
                    f"{reason}；制度文件：{file_label}；"
                    f"附件处理状态：{status_label}；原文：{sentence[:160]}"
                ),
                location="第3章",
                expected=(
                    "先陈述已收到制度文件；可核对的内容据原文写，"
                    "无法核对的内容写【待核实】或【待补充数据】"
                ),
                actual=sentence[:160],
                suggestion=(
                    "按 _context.md 的“第3章管理事实”重写；附件解析失败只能"
                    "说明内容待核实，不得反推管理制度或管理机制不存在"
                ),
            ))
    return findings


# ================================================================
#  跨章数据一致性
# ================================================================

def _normalize_area(value: str, wan: Optional[str]) -> float:
    number = safe_float(value.replace(",", ""))
    return number * 10000.0 if wan else number


def extract_areas(blocks: Sequence[Block]) -> dict[int, list[float]]:
    """按章节提取建筑面积陈述值（万 m² 已换算为 m²）。

    排除"建筑面积 + 阈值语（不低于/不超过/大于/小于/≥/≤）+ 数字"的**标准条文阈值**
    （见 `_AREA_THRESHOLD_WORDS`），否则引用条文会污染跨章面积一致性判定。
    """
    found: dict[int, list[float]] = {}
    for block in blocks:
        if block.kind != "p" or not block.text:
            continue
        for m in RE_AREA.finditer(block.text):
            connector, value, wan = m.group(1) or "", m.group(2), m.group(3)
            if any(w in connector for w in _AREA_THRESHOLD_WORDS):
                continue        # 条文阈值，不是本项目面积
            if "面积" in connector:
                # 「供暖按建筑面积计缴热费，供暖面积X m²」中的数值属于后一个
                # 专业面积口径，不是总建筑面积；不能拿它做跨章建筑面积校验。
                continue
            found.setdefault(block.chapter, []).append(_normalize_area(value, wan))
    return found


def check_area_consistency(
    areas: dict[int, list[float]],
    truth_area: float,
    garage_area: float = 0.0,
    unit_areas: Optional[Sequence[float]] = None,
) -> list[Finding]:
    """D8 口径（2026-09-20）：全文允许两种面积口径——非指标章 = base.building_area；
    第5章指标分母 = 建筑面积扣除地下车库。两者之差视为合法，其余按容差判。

    逐栋白名单（2026-10-13）：2.2 三段式收口后，逐栋段照参考版写「{楼名}总建筑
    面积{area}m²」，与 `_RE_AREA` 同形。近似任一逐栋面积（`buildings[].area`，
    经 `unit_areas` 传入）的陈述视为**合法分栋陈述**，不参与章级口径判定；
    既不近似章级口径、也不近似任何逐栋面积的陈述仍按 P0 报。"""
    findings: list[Finding] = []
    flat = [(ch, v) for ch, values in areas.items() for v in values if v > 0]
    if not flat:
        return [
            Finding(
                code="V3.CROSS.AREA_MISSING",
                category="跨章一致性",
                severity=SEV_P1,
                title="全文未检出建筑面积陈述",
                location="第2章 / 第5章",
                suggestion="确认第2章建筑概况与第5章指标计算说明中写明总建筑面积",
            )
        ]

    effective_area = (
        truth_area - garage_area if garage_area > 0 and truth_area > garage_area else truth_area
    )
    units = [u for u in (unit_areas or []) if u and u > 0]

    def _close(value: float, target: float) -> bool:
        return target > 0 and abs(value - target) / target * 100.0 <= AREA_TOLERANCE_PCT

    values = [v for _, v in flat]
    low, high = min(values), max(values)

    if truth_area > 0:
        chapter_level = [
            (ch, v) for ch, v in flat if _close(v, truth_area) or _close(v, effective_area)
        ]
        illegal = [
            (ch, v)
            for ch, v in flat
            if not _close(v, truth_area)
            and not _close(v, effective_area)
            and not any(_close(v, u) for u in units)
        ]
        if illegal:
            chapter, value = min(illegal)  # 同一偏差不重复报，定位一处即可
            expected_desc = (
                f"{fmt_num(truth_area)} m²（或扣除地下车库后 {fmt_num(effective_area)} m²，D8）"
                if effective_area < truth_area else f"{fmt_num(truth_area)} m²（data.json）"
            )
            findings.append(
                Finding(
                    code="V3.CROSS.AREA_VS_SOURCE",
                    category="跨章一致性",
                    severity=SEV_P0,
                    title=f"第{chapter}章建筑面积与项目数据不符",
                    location=f"第{chapter}章",
                    expected=expected_desc,
                    actual=f"{fmt_num(value)} m²",
                    suggestion="修正报告数据源绑定，勿在文本中硬写面积",
                )
            )
        elif not chapter_level:
            # 全部陈述都近似逐栋面积、无任何总面积口径 → 视同"未检出总面积陈述"
            findings.append(
                Finding(
                    code="V3.CROSS.AREA_MISSING",
                    category="跨章一致性",
                    severity=SEV_P1,
                    title="全文未检出总面积陈述（仅逐栋面积）",
                    location="第2章 / 第5章",
                    suggestion="在第2章建筑概况与第5章指标计算说明中写明总建筑面积",
                )
            )
    else:
        # 无 data.json 参照值（truth_area=0）时退化：仍按原极差法判定
        allowed_gap = low * AREA_TOLERANCE_PCT / 100.0
        if low > 0 and (high - low) > allowed_gap:
            detail = "; ".join(f"第{ch}章 {fmt_num(v)} m²" for ch, v in sorted(flat))
            findings.append(
                Finding(
                    code="V3.CROSS.AREA_MISMATCH",
                    category="跨章一致性",
                    severity=SEV_P0,
                    title=f"各章建筑面积不一致（极差 {(high - low) / low * 100.0:.2f}%，超出允许 {allowed_gap:.0f} m²）",
                    detail=detail,
                    location="跨章",
                    expected="非指标章 = base.building_area；第5章指标分母 = 建筑面积扣除地下车库（D8）",
                    actual=f"{fmt_num(low)} ~ {fmt_num(high)} m²",
                    suggestion="统一口径重新生成受影响章节（车库扣除仅适用于第5章 5.3.1/5.3.2 指标分母说明）",
                )
            )
    return findings


def check_ch5_narrative(blocks: Sequence[Block]) -> list[Finding]:
    """第5章各小节分析叙述检查（2026-09-20 新增）。

    - 小节范围：5.2.x / 5.3.x / 5.4.x
    - 0 字叙述 → P0（整节只有图表/公式，历史事故形态）
    - 叙述 < 80 字 → P1（偏薄）
    - 5.3.x 缺脚本确定性生成的定义段 / 结论句 → P0（模板合同阻断级；author 不得改写）
    - 5.4.x 缺基准规则/推导文字（未见 最近一年/三年平均/平均值）→ P1
    """
    findings: list[Finding] = []
    sec_head = re.compile(r"^(5\.[234]\.\d+)(?=\s|　|$)")
    other_head = re.compile(r"^5(?:\.\d+){0,2}(?=\s|　|$)")
    caption = re.compile(r"^[图表]\s*\d")
    cur = None
    stats: dict[str, list[int]] = {}
    texts: dict[str, list[str]] = {}

    for b in blocks:
        if b.kind != "p" or not b.text or b.chapter != 5:
            continue
        text = b.text.strip()
        m = sec_head.match(text)
        if m:
            cur = m.group(1)
            stats.setdefault(cur, [0, 0])
            texts.setdefault(cur, [])
            continue
        if other_head.match(text):
            cur = None
            continue
        if cur is None or caption.match(text) or len(text) < 12:
            continue
        if re.fullmatch(r"[0-9A-Za-z.,%×÷=+\-—–/\s（）()]+", text):
            continue
        stats[cur][0] += 1
        stats[cur][1] += len(text)
        texts[cur].append(text)

    if not stats:
        return findings

    empty = sorted(s for s, (n, _c) in stats.items() if n == 0)
    thin = sorted(f"{s}（{c} 字）" for s, (n, c) in stats.items() if n > 0 and c < 80)
    if empty:
        findings.append(
            Finding(
                code="V3.STRUCT.CH5_NARRATIVE_MISSING",
                category="章节完整性",
                severity=SEV_P0,
                title=f"第5章 {len(empty)} 个小节无分析叙述（只有图表/公式）",
                detail="；".join(empty),
                expected="5.2 四段式 / 5.4 规则段+逐品种推导（author 补写）；5.3 定义/公式/变量/结论由 caliber/chapter5_agent 脚本确定性生成并逐字锁定",
                actual=f"{len(empty)} 个小节 0 字叙述",
                suggestion="在装配稿 ch5_import.md 上按 chapter5-templates 补写叙述段，重装后复验",
            )
        )
    if thin:
        findings.append(
            Finding(
                code="V3.STRUCT.CH5_NARRATIVE_THIN",
                category="章节完整性",
                severity=SEV_P1,
                title=f"第5章 {len(thin)} 个小节叙述偏薄（<80 字）",
                detail="；".join(thin[:10]),
                suggestion="按 chapter5-templates 的段落结构补足（同比/归因/结论评价）",
            )
        )
    sec53 = sorted(s for s in stats if s.startswith("5.3."))
    lack_def = [s for s in sec53 if not any("统计报告期内" in t for t in texts.get(s, []))]
    lack_concl = [s for s in sec53 if not any(
        ("分别为" in t or "暂无定额标准可对标" in t or re.search(r"为\s*[−-]?\d", t))
        for t in texts.get(s, [])
    )]
    if lack_def or lack_concl:
        bits = []
        if lack_def:
            bits.append("缺定义段（未见「统计报告期内」）：" + "、".join(lack_def))
        if lack_concl:
            bits.append("缺结论评价段（未见「分别为」）：" + "、".join(lack_concl))
        findings.append(
            Finding(
                code="V3.STRUCT.CH5_SECTION_TEXT",
                category="章节完整性",
                severity=SEV_P0,
                title="第5章 5.3.x 模板段落不完整（定义段/结论句缺失或偏离脚本模板）",
                detail="；".join(bits),
                expected="脚本确定性生成的 5.3 定义段＋表后纯事实结论句（与 chapter5_53_templates.py 逐字一致）",
                suggestion="禁止 author 手写覆盖；回查 caliber/chapter5_agent 生成链并重跑报告，ea_docx_asserts.py::ch5_53_template 必须通过",
            )
        )
    sec54 = sorted(s for s in stats if s.startswith("5.4."))
    lack_rule = [s for s in sec54
                 if not any(("最近一年" in t or "三年平均" in t or "平均值" in t)
                            for t in texts.get(s, []))]
    if lack_rule:
        findings.append(
            Finding(
                code="V3.STRUCT.CH5_BASELINE_TEXT",
                category="章节完整性",
                severity=SEV_P1,
                title="第5章 5.4.x 缺基准规则/推导文字",
                detail="；".join("缺推导：" + s for s in lack_rule),
                expected="规则段（三条规则）＋逐品种推导（各年数值→判定→基准值）",
                suggestion="按 chapter5-templates 5.4 模板补写；数值不重算",
            )
        )
    return findings


def check_building_tables(
    blocks: Sequence[Block],
    *,
    public_building: bool = False,
    building_names: Sequence[str] = (),
) -> list[Finding]:
    """建筑基本信息表结构（2026-09-20 新增，对齐公司正式报告口径）。

    识别：首格含「建筑名称/建筑物名称」（或「项目」表头且前 3 行出现建筑名称）。
    公共机构：4 列键值对、无表头行、全表不加粗。
    公共建筑：仅第2章固定 16 字段、4 列、8 行，并校验表题、顺序和模板占位符。
    """
    if public_building:
        return _check_public_building_tables(blocks, building_names)

    findings: list[Finding] = []
    issues: list[str] = []
    ch8_idx = None
    for _i, _b in enumerate(blocks):
        if _b.kind == "p" and (_b.text or "").strip().startswith("第8章"):
            ch8_idx = _i
    apx_idx = None
    if ch8_idx is not None:
        for _i in range(ch8_idx, len(blocks)):
            _b = blocks[_i]
            if _b.kind == "p" and (_b.text or "").strip().startswith("附录"):
                apx_idx = _i
                break
    for _bi, b in enumerate(blocks):
        if b.kind != "tbl" or getattr(b, "obj", None) is None:
            continue
        try:
            rows = b.obj.rows
            if not rows:
                continue
            first_cell = rows[0].cells[0].text.strip()
        except Exception:
            continue
        is_bldg = ("建筑名称" in first_cell) or ("建筑物名称" in first_cell)
        if not is_bldg and first_cell == "项目":
            for r in rows[:3]:
                if any(("建筑名称" in c.text or "建筑物名称" in c.text) for c in r.cells):
                    is_bldg = True
                    break
        if not is_bldg:
            continue
        loc = "附录" if (apx_idx is not None and _bi > apx_idx) else (
            (f"第{b.chapter}章") if getattr(b, "chapter", None) else "附录"
        )
        n_cols = len(rows[0].cells)
        if n_cols != 4:
            issues.append(f"{loc} 建筑表为 {len(rows)}行×{n_cols}列（应为 4 列键值对）")
        if first_cell in ("项目", "序号") or (
            n_cols >= 2 and rows[0].cells[1].text.strip() == "内容"
        ):
            issues.append(f"{loc} 建筑表出现表头行（应为无表头行）")
        bold = False
        for c in rows[0].cells:
            for p in getattr(c, "paragraphs", ()):
                for r in p.runs:
                    if r.bold:
                        bold = True
        if bold:
            issues.append(f"{loc} 建筑表首行存在加粗（应为全表不加粗）")
    if issues:
        findings.append(
            Finding(
                code="V3.STRUCT.BLDG_TABLE",
                category="章节完整性",
                severity=SEV_P1,
                title=f"建筑基本信息表结构不符（{len(issues)} 处）",
                detail="；".join(issues[:8]),
                expected="4 列键值对、无表头行、全表不加粗（公司正式报告口径，见 chapter-guides-1-4.md §7 v4.0）",
                suggestion="按 §7 v4.0 重写 ch2/appendix 中该表（4 列、无表头行；装配链按首格「建筑物名称」自动不加粗/等宽）",
            )
        )
    return findings


def _check_public_building_tables(
    blocks: Sequence[Block],
    building_names: Sequence[str],
) -> list[Finding]:
    candidates = []
    for block_index, block in enumerate(blocks):
        if (
            block.kind != "tbl"
            or getattr(block, "obj", None) is None
            or block.chapter != 2
        ):
            continue
        try:
            rows = block.obj.rows
            if not rows:
                continue
            first_cell = rows[0].cells[0].text.strip()
        except Exception:
            continue
        previous = None
        for position in range(block_index - 1, -1, -1):
            if (
                blocks[position].kind == "p"
                and blocks[position].text.strip()
            ):
                previous = blocks[position].text.strip()
                break
        normalized_previous = re.sub(r"\s+", "", previous or "")
        caption_names_table = bool(
            re.fullmatch(r"表2\.\d+.+?建筑信息统计", normalized_previous)
        )
        if (
            first_cell not in {"建筑名称", "建筑物名称"}
            and not caption_names_table
        ):
            continue
        candidates.append((block_index, block, rows, previous))

    issues: list[str] = []
    if not candidates:
        issues.append("第2章未识别到建筑信息统计表")
    expected_count = len([name for name in building_names if str(name).strip()])
    if expected_count and len(candidates) != expected_count:
        issues.append(
            f"建筑信息统计表 {len(candidates)} 张，应为 {expected_count} 张"
        )

    table_numbers: list[int] = []
    caption_names: list[str] = []
    for table_index, (_block_index, _block, rows, previous) in enumerate(
        candidates, 1
    ):
        if len(rows) != 8:
            issues.append(f"第{table_index}表 {len(rows)} 行（应为8行）")
        if any(len(row.cells) != 4 for row in rows):
            issues.append(f"第{table_index}表不是4列")

        cells = [cell.text.strip() for row in rows for cell in row.cells]
        if any(not cell for cell in cells):
            issues.append(f"第{table_index}表存在空白单元格（缺值应写“—”）")

        labels: list[str] = []
        for row in rows:
            if len(row.cells) > 0:
                labels.append(re.sub(r"\s+", "", row.cells[0].text))
            if len(row.cells) > 2:
                labels.append(re.sub(r"\s+", "", row.cells[2].text))
        issues.extend(
            f"第{table_index}表{issue}"
            for issue in _PUBLIC_BUILDING_TABLE.missing_or_misordered_fields(
                labels
            )
        )
        if len(labels) != 16:
            issues.append(f"第{table_index}表 {len(labels)} 个字段（应为16个）")
        if any(
            run.bold
            for row in rows
            for cell in row.cells
            for paragraph in getattr(cell, "paragraphs", ())
            for run in paragraph.runs
        ):
            issues.append(f"第{table_index}表存在加粗文本")
        if any("{{" in cell and "}}" in cell for cell in cells):
            issues.append(f"第{table_index}表含未解析占位符")

        caption = re.sub(r"\s+", "", previous or "")
        match = re.fullmatch(r"表2\.(\d+)(.+?)建筑信息统计", caption)
        if not match:
            issues.append(f"第{table_index}表题缺失、与表格不相邻或命名不符")
        else:
            table_numbers.append(int(match.group(1)))
            caption_names.append(match.group(2))

    if candidates and len(table_numbers) == len(candidates):
        if table_numbers != list(range(1, len(candidates) + 1)):
            issues.append("表号应自表2.1起连续编号")
        expected_names = [str(name).strip() for name in building_names if str(name).strip()]
        normalized_expected_names = [
            re.sub(r"\s+", "", name) for name in expected_names
        ]
        if expected_names and caption_names != normalized_expected_names:
            issues.append(
                "表题建筑名应按 data.json 顺序为："
                + "、".join(expected_names)
            )

    if not issues:
        return []
    return [
        Finding(
            code="V3.STRUCT.PB_BLDG_TABLE",
            category="章节完整性",
            severity=SEV_P1,
            title=f"公共建筑建筑信息统计表结构不符（{len(issues)} 处）",
            detail="；".join(issues[:10]),
            location="第2章 2.2",
            expected=(
                "逐栋一张固定16字段、4列、8行、无表头、全表不加粗的表；"
                "表题按表2.N连续编号；表内不得有未解析占位符"
            ),
            actual=f"{len(candidates)} 张候选表，{len(issues)} 处问题",
            suggestion="由写章上下文注入的固定表直接落稿，删除旧10字段或公共机构18字段表后重新生成",
        )
    ]


def check_energy_consistency(blocks: Sequence[Block]) -> list[Finding]:
    """第4章综合能耗与第5章综合能耗的最大陈述值比对。"""
    def max_tce(chapter: int) -> Optional[float]:
        values = [
            safe_float(v.replace(",", ""))
            for v in RE_TCE.findall(chapter_text(blocks, chapter))
        ]
        positives = [v for v in values if v > 0]
        return max(positives) if positives else None

    ch4, ch5 = max_tce(4), max_tce(5)
    if ch4 is None or ch5 is None:
        return []
    deviation = abs(ch4 - ch5) / max(ch4, ch5) * 100.0
    if deviation <= ENERGY_TOLERANCE_PCT:
        return []
    return [
        Finding(
            code="V3.CROSS.ENERGY_MISMATCH",
            category="跨章一致性",
            severity=SEV_P1,
            title=f"第4章与第5章综合能耗最大值偏差 {deviation:.2f}%",
            detail=f"第4章 {fmt_num(ch4)} tce，第5章 {fmt_num(ch5)} tce",
            location="第4章 vs 第5章",
            expected=f"偏差 ≤ {ENERGY_TOLERANCE_PCT:.0f}%",
            actual=f"{deviation:.2f}%",
            suggestion="核对两章是否同口径（是否含交通能耗/供暖能耗），统一后重新生成",
        )
    ]


def check_year_coverage(blocks: Sequence[Block], years: Sequence[int]) -> list[Finding]:
    text = chapter_text(blocks, 5) + "\n" + chapter_text(blocks, 4)
    missing = [year for year in years if str(year) not in text]
    if not missing:
        return []
    return [
        Finding(
            code="V3.CROSS.YEAR_MISSING",
            category="跨章一致性",
            severity=SEV_P1,
            title=f"审计年份未在第4/5章出现：{missing}",
            location="第4章 / 第5章",
            expected=f"覆盖 {list(years)}",
            actual="缺 " + ", ".join(str(y) for y in missing),
            suggestion="核对能耗表与图表是否遗漏该年数据",
        )
    ]


# ================================================================
#  章节完整性
# ================================================================

def check_cover_consistency(
    blocks: Sequence[Block], base: Optional[dict[str, Any]]
) -> list[Finding]:
    """封面必备要素必须存在，并与 data.json 的项目身份一致。"""
    base = base or {}
    cover_lines = [
        b.text.strip()
        for b in blocks
        if b.kind == "p" and b.chapter == 0 and b.text.strip()
    ]
    cover_compact = re.sub(r"\s+", "", "\n".join(cover_lines))
    unit_name = str(base.get("unit_name") or "").strip()
    org_name = str(
        base.get("audit_org_name") or base.get("auditor") or ""
    ).strip()
    expected_date = str(
        base.get("report_date") or base.get("audit_end") or ""
    ).strip()

    findings: list[Finding] = []
    missing = []
    if "能源审计报告" not in cover_compact:
        missing.append("报告名称")
    if unit_name and re.sub(r"\s+", "", unit_name) not in cover_compact:
        missing.append(f"单位名称「{unit_name}」")
    if org_name and re.sub(r"\s+", "", org_name) not in cover_compact:
        missing.append(f"审计机构「{org_name}」")
    if missing:
        findings.append(
            Finding(
                code="V3.COVER.REQUIRED_MISSING",
                category="封面完整性",
                severity=SEV_P0,
                title="封面必备要素缺失或与项目数据不一致",
                detail="；".join(missing),
                expected="封面包含单位名称、能源审计报告、审计机构和报告日期",
                actual="缺失或未匹配：" + "、".join(missing),
                suggestion="检查报告日期、单位和机构数据后重新装配封面",
            )
        )

    found_date = re.search(r"20\d{2}年\d{1,2}月", cover_compact)
    if not found_date:
        findings.append(
            Finding(
                code="V3.COVER.DATE_MISSING",
                category="封面完整性",
                severity=SEV_P0,
                title="封面落款缺报告日期",
                expected=expected_date or "应有 YYYY年M月 报告日期",
                actual="封面未见报告日期",
                suggestion="补写 base.report_date；为空时由装配器回落到审计结束月或当前年月",
            )
        )
    elif expected_date:
        expected_compact = re.sub(r"\s+", "", expected_date)
        if expected_compact not in cover_compact:
            findings.append(
                Finding(
                    code="V3.COVER.DATE_MISMATCH",
                    category="封面完整性",
                    severity=SEV_P0,
                    title="封面报告日期与项目数据不一致",
                    expected=expected_date,
                    actual=found_date.group(0),
                    suggestion="统一 base.report_date 与封面装配结果后重新生成",
                )
            )
    return findings


def check_chapters(blocks: Sequence[Block]) -> list[Finding]:
    found: list[int] = []
    for block in blocks:
        if block.kind != "p":
            continue
        number = _chapter_number(block.text)
        if number and number not in found:
            found.append(number)

    findings: list[Finding] = []
    missing = [c for c in EXPECTED_CHAPTERS if c not in found]
    if missing:
        findings.append(
            Finding(
                code="V3.STRUCT.CHAPTER_MISSING",
                category="章节完整性",
                severity=SEV_P0,
                title=f"缺少章节：第{'、'.join(str(c) for c in missing)}章",
                expected="第1~8章齐备",
                actual=f"实检出 {found}",
                suggestion="补齐缺失章节后重新生成报告",
            )
        )
    elif found != sorted(found):
        findings.append(
            Finding(
                code="V3.STRUCT.CHAPTER_ORDER",
                category="章节完整性",
                severity=SEV_P0,
                title="章节顺序异常",
                expected="1→8 递增",
                actual=str(found),
                suggestion="检查生成器章节装配顺序",
            )
        )

    empty = [
        c for c in EXPECTED_CHAPTERS
        if c in found and len(chapter_text(blocks, c)) < 80 and chapter_tables(blocks, c) == 0
    ]
    if empty:
        findings.append(
            Finding(
                code="V3.STRUCT.CHAPTER_EMPTY",
                category="章节完整性",
                severity=SEV_P0,
                title=f"章节内容近乎为空：第{'、'.join(str(c) for c in empty)}章",
                expected="正文 ≥ 80 字或含表格",
                actual="仅有标题",
                suggestion="补齐章节正文",
            )
        )
    return findings


def check_province_rules(blocks: Sequence[Block]) -> list[Finding]:
    """1.6 省级规章条目数（≥3 条）。"""
    section: list[str] = []
    collecting = False
    for block in blocks:
        if block.kind != "p" or not block.text:
            continue
        if RE_H2.match(block.text):
            head = RE_H2.match(block.text)
            collecting = head.group(1) == "1" and head.group(2) == "6"
            continue
        if block.chapter >= 2:
            collecting = False
        if collecting:
            section.append(block.text)

    count = sum(1 for line in section if "《" in line or RE_LIST_ITEM.match(line))
    if count >= MIN_PROVINCE_RULES:
        return []
    return [
        Finding(
            code="V3.STRUCT.PROVINCE_RULES",
            category="章节完整性",
            severity=SEV_P1,
            title=f"1.6 省级规章条目不足（{count} 条）",
            location="第1章 1.6",
            expected=f"≥ {MIN_PROVINCE_RULES} 条",
            actual=f"{count} 条",
            suggestion="用 web_search 核实省级节能规章后补录，禁止字符串替换套用他省规章",
        )
    ]


CH6_TITLE = "第6章 主要能源资源利用系统分析"
CH6_SECTION_KEYS = (
    "用电系统运行分析", "用水系统运行分析", "用热系统运行分析",
    "用燃气系统运行分析", "其他用能系统运行分析", "室内环境检测",
)
CH6_BANNED_WORDS = (
    "建议", "优化空间", "浪费风险",
    "未登记", "待平台补录", "平台登记", "系统数据",
)
RE_CH6_SECTION = re.compile(r"^6\.(\d+)\s*")
RE_CH6_SUBSECTION = re.compile(r"^[（(]\s*(\d+)\s*[）)]")
RE_CH6_FIGURE = re.compile(r"^图6\.(\d+)")
RE_CH6_QTY_RATING = re.compile(
    r"\d+(?:\.\d+)?\s*(?:台|套|个)[^。；\n]{0,24}?"
    r"\d+(?:\.\d+)?\s*(?:kW|W)(?:/(?:台|套))?"
)
RE_CH6_MODEL_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?=[A-Z0-9/-]{5,})(?=[A-Z0-9/-]*\d)"
    r"[A-Z][A-Z0-9/-]*[A-Z0-9](?![A-Za-z0-9])"
)
CH6_PUBLIC_INSTITUTION_SYSTEM_ORDER = (
    ("空调与供暖", ("空调与供暖", "空调及供暖", "供暖空调")),
    ("照明", ("照明",)),
    ("办公设备", ("办公设备", "办公")),
    ("信息机房", ("信息机房", "数据中心")),
    ("医疗设备", ("医疗设备",)),
    ("变配电", ("变配电",)),
    ("其他用电设备", ("其他用电设备",)),
)

CH6_PHOTO_SECTION_MATCHERS = (
    ("water_system", ("用水系统", "用水")),
    ("gas_system", ("用燃气系统", "燃气系统")),
    ("information_room", ("信息机房", "数据中心")),
    ("medical_equipment", ("医疗设备",)),
    ("air_heating", ("空调与供暖", "空调及供暖", "供暖空调", "空调系统")),
    ("lighting", ("照明系统", "照明")),
    ("office", ("办公设备",)),
    ("substation", ("变配电",)),
    ("other_energy", ("其他用电设备", "其他用能系统")),
)
STRICT_REVERSE_PHOTO_CATEGORIES = {"动力", "特殊设备"}


def _chapter6_photo_name_key(text: Any) -> str:
    return re.sub(
        r"[\s/／\\、，,。.；;：:（）()\-—_]+",
        "",
        str(text or ""),
    ).lower()


def _ea_caption_key(text: Any) -> str:
    return re.sub(
        r"[\s/／\\、，,。.；;：:（）()\-—_]+",
        "",
        str(text or ""),
    ).lower()


def _chapter6_photo_contracts(
    equipment: Optional[Sequence[dict[str, Any]]],
    *,
    include_unbound: bool = False,
) -> list[dict[str, Any]]:
    """把一个设备展开为逐附件 ID 的图注契约。

    新数据使用 ``img_fields``：单字段图注为该设备名，多字段图注为
    “设备名 + 字段名”。同一字段的多个附件逐张生成独立契约。
    """
    contracts: list[dict[str, Any]] = []
    for item in equipment or []:
        slots: list[dict[str, Any]]
        if callable(_EQUIPMENT_PHOTO_SLOTS):
            slots = _EQUIPMENT_PHOTO_SLOTS(item)
        else:
            slots = []
            raw_ids = item.get("img_ids") or []
            if isinstance(raw_ids, str):
                raw_ids = re.findall(r"\d+", raw_ids)
            for index, file_id in enumerate(raw_ids):
                slots.append({
                    "equipment": item,
                    "name": str(item.get("name") or "").strip(),
                    "category": str(item.get("category") or "").strip(),
                    "field": "img_ids",
                    "field_label": "",
                    "caption_label": str(item.get("name") or "").strip(),
                    "file_id": str(file_id),
                    "attachment_index": index,
                    "image_source_ref": "equipment[]",
                })
        slots = [slot for slot in slots if slot.get("name")]
        if include_unbound and not slots and item.get("name"):
            slots = [{
                "equipment": item,
                "name": str(item.get("name") or "").strip(),
                "category": str(item.get("category") or "").strip(),
                "field": "img_ids",
                "field_label": "",
                "caption_label": str(item.get("name") or "").strip(),
                "file_id": "",
                "attachment_index": 0,
                "image_source_ref": "equipment[]",
            }]
        contracts.extend(slots)
    return contracts


def _chapter6_table_device_names(blocks: Sequence[Block]) -> list[str]:
    names = []
    for block in blocks:
        if block.kind != "tbl" or block.obj is None:
            continue
        try:
            rows = list(block.obj.rows)
            header = [cell.text.strip() for cell in rows[0].cells]
        except (AttributeError, IndexError):
            continue
        if "设备名称" not in header:
            continue
        col = header.index("设备名称")
        for row in rows[1:]:
            try:
                name = row.cells[col].text.strip()
            except (AttributeError, IndexError):
                continue
            if name and name not in ("—", "-"):
                names.append(name)
    return names


def _missing_chapter6_photo_captions(
    captions: Sequence[Block],
    equipment: Optional[Sequence[dict[str, Any]]],
    images: Optional[Sequence[dict[str, Any]]] = None,
    table_device_names: Optional[Sequence[str]] = None,
    unit_type: str = "",
) -> list[str]:
    """返回已登记附件但缺少对应独立图注的项。

    附件 ID 是图注槽位存在的依据；本地文件是否存在不改变该检查。
    """
    remaining_caption_keys = []
    for block in captions:
        match = RE_CH6_FIGURE.match(block.text)
        if match:
            remaining_caption_keys.append(_ea_caption_key(
                re.sub(r"^图6\.\d+\s*", "", block.text)
            ))
    table_keys = [
        _ea_caption_key(name) for name in (table_device_names or [])
    ]
    missing = []
    for contract in _chapter6_photo_contracts(equipment):
        name_key = _ea_caption_key(contract["name"])
        file_id = str(contract.get("file_id") or "").strip()
        if not name_key or not file_id:
            continue

        strict_reverse = (
            contract["category"] in STRICT_REVERSE_PHOTO_CATEGORIES
            or contract["image_source_ref"].startswith("water_aux.")
            or (
                unit_type == "公共建筑"
                and callable(_EQUIPMENT_REQUIRES_PUBLIC_BUILDING_HVAC_PHOTO)
                and _EQUIPMENT_REQUIRES_PUBLIC_BUILDING_HVAC_PHOTO(
                    contract.get("equipment") or {}
                )
            )
        )
        if (
            not strict_reverse
            and table_keys
            and not any(
                name_key == table_key
                or name_key in table_key
                or table_key in name_key
                for table_key in table_keys
            )
        ):
            continue

        caption_label = contract["caption_label"]
        caption_key = _ea_caption_key(caption_label)
        legacy_caption = contract["field"] == "img_ids"
        caption_index = next((
            index
            for index, current_key in enumerate(remaining_caption_keys)
            if caption_key == current_key
            or (
                legacy_caption
                and caption_key
                and current_key
                and (
                    caption_key in current_key
                    or current_key in caption_key
                )
            )
        ), None)
        if caption_index is None:
            missing.append(caption_label)
        else:
            remaining_caption_keys.pop(caption_index)
    return missing


def _chapter6_photo_section_mismatches(
    blocks: Sequence[Block],
    equipment: Optional[Sequence[dict[str, Any]]],
    *,
    base: Optional[dict[str, Any]] = None,
) -> list[tuple[str, str, str]]:
    """按项目基础信息重算当前路由，返回图注放错的小节。"""
    if not callable(_CHAPTER6_ROUTER):
        # 快照里的 photo_section_key 是缓存结果；没有当前路由时
        # 无法证明它仍是有效口径，不能继续据此判错或判对。
        return []
    project_base = base or {}
    route_equipment = []
    for item in equipment or []:
        record = dict(item)
        canonical = _CHAPTER6_ROUTER(
            record,
            unit_func=str(project_base.get("unit_func") or ""),
            children_func=str(project_base.get("children_func") or ""),
            institution_category=str(
                project_base.get("institution_category") or ""
            ),
            unit_name=str(project_base.get("unit_name") or ""),
            unit_type=str(project_base.get("unit_type") or ""),
        )
        record.update(canonical)
        stored_key = str(
            record.get("photo_section_key") or ""
        ).strip()
        if stored_key:
            route_equipment.append(record)
    if not route_equipment:
        return []

    def actual_section(caption_index: int) -> tuple[str, str]:
        for block in reversed(blocks[:caption_index]):
            if block.kind != "p":
                continue
            text = block.text.strip()
            if not (
                RE_CH6_SECTION.match(text)
                or RE_CH6_SUBSECTION.match(text)
            ):
                continue
            for key, labels in CH6_PHOTO_SECTION_MATCHERS:
                if any(label in text for label in labels):
                    return key, text
        return "", ""

    mismatches = []
    caption_indexes = [
        index for index, block in enumerate(blocks)
        if block.kind == "p" and RE_CH6_FIGURE.match(block.text)
    ]
    consumed_caption_indexes = set()
    for contract in _chapter6_photo_contracts(
        route_equipment,
        include_unbound=True,
    ):
        expected_key = str(
            contract.get("equipment", {}).get("photo_section_key") or ""
        ).strip()
        target_key = _ea_caption_key(contract["caption_label"])
        name_key = _ea_caption_key(contract["name"])
        caption_index = next((
            index for index in caption_indexes
            if index not in consumed_caption_indexes
            if (
                target_key in _ea_caption_key(blocks[index].text)
                or name_key in _ea_caption_key(blocks[index].text)
            )
        ), None)
        if caption_index is None or not expected_key:
            continue
        consumed_caption_indexes.add(caption_index)
        actual_key, actual_text = actual_section(caption_index)
        if not actual_key or actual_key == expected_key:
            continue
        expected_title = str(
            contract.get("equipment", {}).get("photo_section_title") or expected_key
        ).strip()
        mismatches.append((
            blocks[caption_index].text.strip(),
            actual_text,
            expected_title,
        ))
    return mismatches


def _expand_table_photo_captions(blocks: Sequence[Block]) -> list[Block]:
    """把双列图片表单元格里的图注展开成块，紧跟其所属表格之后。

    装配器的第6章设备照片、第5章图表均以表格排布（图注在单元格内），
    V3 的图注/图片一致性检查只扫段落时会全判缺失。
    """
    out: list[Block] = []
    for block in blocks:
        out.append(block)
        if block.kind != "tbl" or getattr(block, "obj", None) is None:
            continue
        try:
            cells = [c for row in block.obj.rows for c in row.cells]
        except Exception:
            continue
        for cell in cells:
            try:
                paras = list(cell.paragraphs)
            except Exception:
                continue
            for para in paras:
                text = (para.text or "").strip()
                if text and (RE_CH6_FIGURE.match(text) or re.match(r"^图5\.\d+", text)):
                    shim = Block(
                        kind="p",
                        index=getattr(block, "index", 0),
                        text=text,
                        chapter=getattr(block, "chapter", None),
                        obj=para,
                    )
                    out.append(shim)
    return out


def check_chapter6_structure(
    blocks: Sequence[Block],
    *,
    public_institution: bool = False,
    equipment: Optional[Sequence[dict[str, Any]]] = None,
    images: Optional[Sequence[dict[str, Any]]] = None,
    base: Optional[dict[str, Any]] = None,
) -> list[Finding]:
    """第6章结构/内容/措辞检查（2026-10-21 重构，P1 只告警）。

    结构权威：`ea-authoring/references/chapter-guides-6-8.md`《第6章》。
    检查：章标题、主干齐全与编号连续、6.1 动态小节与总述、每节三段、
    公共机构分系统顺序与变配电专表、设备表列头、禁词与平台语言、
    第5章图表引用、图注与图片数量。项目 ``base`` 用于按当前规则
    重算旧快照路由；公共建筑继续使用通用设备表规则。
    """
    # 目录条目会继承"第6章"的 chapter 标记（形如「6.1 …\t41」），必须先剔除
    ch6 = [b for b in blocks
           if b.chapter == 6 and not (b.kind == "p" and re.search(r"\t\d+$", b.text))]
    # 装配器把设备照片按双列图片表排布，图注落在**表格单元格**里；
    # 只扫段落会把这些图注全部判成"缺失"，故展开为块序列（同一形态见第5章图）。
    ch6 = _expand_table_photo_captions(ch6)
    if not ch6:
        return [Finding(
            code="V3.STRUCT.CHAPTER6_MISSING", category="章节完整性",
            severity=SEV_P1, title="第6章缺失", location="第6章",
            expected=CH6_TITLE, actual="未找到第6章")]

    findings: list[Finding] = []

    def add(code: str, title: str, detail: str = "", expected: str = "", actual: str = "") -> None:
        findings.append(Finding(
            code=code, category="章节完整性", severity=SEV_P1,
            title=title, detail=detail, location="第6章",
            expected=expected, actual=actual))

    # 1. 章标题
    title = next((b.text for b in ch6 if b.kind == "p" and b.text.startswith("第6章")), "")
    if CH6_TITLE.replace(" ", "") not in title.replace(" ", ""):
        add("V3.STRUCT.CHAPTER6_TITLE", "第6章标题不符",
            f"实测：{title or '（空）'}", CH6_TITLE, title)

    # 2. 主干（按名称匹配，允许编号随条件节顺延）
    sections: list[tuple[int, int, str]] = []
    for i, b in enumerate(ch6):
        if b.kind != "p":
            continue
        m = RE_CH6_SECTION.match(b.text)
        if m and any(k in b.text for k in CH6_SECTION_KEYS):
            sections.append((i, int(m.group(1)), b.text))

    names = [t for _, _, t in sections]
    if not any("用电系统运行分析" in t for t in names):
        add("V3.STRUCT.CHAPTER6_TRUNK", "第6章缺 6.1 用电系统运行分析")
    if not any("用水系统运行分析" in t for t in names):
        add("V3.STRUCT.CHAPTER6_TRUNK", "第6章缺 6.2 用水系统运行分析")

    nums = [n for _, n, _ in sections]
    if nums != list(range(1, len(nums) + 1)):
        add("V3.STRUCT.CHAPTER6_NUMBERING", "第6章主干编号不连续",
            f"实测：{nums}", "1..N 连续", str(nums))

    actual_order = [
        next(j for j, k in enumerate(CH6_SECTION_KEYS) if k in t)
        for _, _, t in sections
    ]
    if actual_order != sorted(actual_order):
        add("V3.STRUCT.CHAPTER6_ORDER", "第6章主干顺序错误",
            "顺序应为：" + " → ".join(CH6_SECTION_KEYS), str(CH6_SECTION_KEYS),
            str(names))

    # 3. 6.1 动态小节 + 总述 + 三段式
    idx61 = next((i for i, _, t in sections if "用电系统运行分析" in t), None)
    if idx61 is not None:
        end = next((i for i, _, _ in sections if i > idx61), len(ch6))
        body = ch6[idx61 + 1:end]
        subs = [(j, b) for j, b in enumerate(body)
                if b.kind == "p" and RE_CH6_SUBSECTION.match(b.text)]
        if len(subs) < MIN_CHAPTER6_H3:
            add("V3.STRUCT.CHAPTER6_SUBSECTIONS", f"6.1 动态小节不足（{len(subs)} 个）",
                "6.1 下应按实际系统用（1）（2）…展开", f"≥ {MIN_CHAPTER6_H3} 个",
                f"{len(subs)} 个")

        if public_institution and subs:
            positions: list[tuple[str, int]] = []
            for sub_index, (_, sub_block) in enumerate(subs):
                for order_index, (label, aliases) in enumerate(
                    CH6_PUBLIC_INSTITUTION_SYSTEM_ORDER
                ):
                    if any(alias in sub_block.text for alias in aliases):
                        positions.append((label, order_index))
                        break
            order_values = [position for _, position in positions]
            if order_values != sorted(order_values):
                add(
                    "V3.STRUCT.CHAPTER6_SYSTEM_ORDER",
                    "6.1 公共机构分系统顺序错误",
                    "实测：" + " → ".join(label for label, _ in positions),
                    " → ".join(
                        label
                        for label, _ in CH6_PUBLIC_INSTITUTION_SYSTEM_ORDER
                    ),
                    str([label for label, _ in positions]),
                )

        first_sub = subs[0][0] if subs else len(body)
        overview = "".join(b.text for b in body[:first_sub]
                           if b.kind == "p" and len(b.text.strip()) >= 8)
        if "包括" not in overview:
            add("V3.STRUCT.CHAPTER6_OVERVIEW", "6.1 缺系统总述句",
                "6.1 开头须用总述句点明本章展开的用电系统，并与后续小节一一对应")

        for k, (j, b) in enumerate(subs):
            stop = subs[k + 1][0] if k + 1 < len(subs) else len(body)
            paras = [x for x in body[j + 1:stop]
                     if x.kind == "p" and len(x.text.strip()) >= 5
                     and not RE_CAPTION.match(x.text)]
            if len(paras) < 3:
                add("V3.STRUCT.CHAPTER6_PARAS", f"{b.text} 正文段数不足",
                    f"实测 {len(paras)} 段（构成/运行方式/特点与评价格式）", "≥3 段",
                    f"{len(paras)} 段")
            for para in paras:
                ratings = RE_CH6_QTY_RATING.findall(para.text)
                models = RE_CH6_MODEL_TOKEN.findall(para.text)
                if len(ratings) >= 3 or len(models) >= 2:
                    add(
                        "V3.STRUCT.CHAPTER6_DEVICE_DETAIL",
                        f"{b.text} 正文重复展开设备明细",
                        f"同一段出现 {len(ratings)} 组「数量＋单台功率」、"
                        f"{len(models)} 个具体型号表述："
                        f"{para.text[:100]}",
                        "系统构成段只写设备类别、总数量、总装机容量和服务范围；"
                        "品牌、型号、数量及单台功率统一下沉设备清单表",
                        f"{len(ratings)} 组 / {len(models)} 个型号",
                    )

    # 4. 设备清单表 7 列 + 表题
    required_cols = ("序号", "设备名称", "品牌", "规格型号", "数量", "单台功率", "运行时间")
    substation_cols = (
        "序号", "设备名称", "规格型号", "形式", "数量",
        "单台容量", "安装时间",
    )
    for i, b in enumerate(ch6):
        if b.kind != "tbl":
            continue
        try:
            header = "".join(c.text.strip() for c in b.obj.rows[0].cells)
        except (AttributeError, IndexError):
            continue
        if "设备名称" not in header:
            continue
        caption = ch6[i - 1].text if i > 0 and ch6[i - 1].kind == "p" else ""
        is_substation_table = (
            public_institution
            and "变配电" in caption
            and all(c in header for c in substation_cols)
        )
        expected_cols = substation_cols if is_substation_table else required_cols
        missing = [c for c in expected_cols if c not in header]
        if missing:
            add("V3.STRUCT.CHAPTER6_TABLE", "第6章设备表列头不符",
                f"缺：{'、'.join(missing)}", " / ".join(expected_cols), header)
        if "设备清单" not in caption:
            add("V3.STRUCT.CHAPTER6_TABLE_CAPTION", "第6章设备表表题不符",
                f"实测表题：{caption or '（空）'}", "表6.X XX系统设备清单")

    # 5. 禁词 / 平台语言
    text = "\n".join(b.text for b in ch6 if b.kind == "p")
    hits = [w for w in CH6_BANNED_WORDS if w in text]
    if hits:
        add("V3.STRUCT.CHAPTER6_WORDING", "第6章出现禁用表述",
            "命中：" + "、".join(hits),
            "只写事实与可验证评价；禁建议类词与平台语言")
    if re.search(r"(?:^|[，。；：、\s])([应需])(?!用|求)", text):
        add("V3.STRUCT.CHAPTER6_WORDING", "第6章出现建议类措辞",
            "出现「应/需」句（建议、要求类表述归第7章）")
    if re.search(r"(?:建议|应|需|可)\s*改造", text):
        add("V3.STRUCT.CHAPTER6_WORDING", "第6章出现建议性改造措辞",
            "「建议改造/应改造/需改造」归第7章；已完成的节能改造可如实陈述")

    # 6. 不得引用第5章图表
    if re.search(r"(?:第5章\s*图|图5\.\d|详见第5章)", text):
        add("V3.STRUCT.CHAPTER6_CH5REF", "第6章引用了第5章图表",
            "第6章应直接写实算数值，不写「详见第5章图…」")

    # 7. 图注与图片数量
    captions = [b for b in ch6 if b.kind == "p" and RE_CH6_FIGURE.match(b.text)]
    if captions:
        fig_nums = [int(RE_CH6_FIGURE.match(b.text).group(1)) for b in captions]
        if fig_nums != list(range(1, len(fig_nums) + 1)):
            add("V3.STRUCT.CHAPTER6_FIG_NUMBER", "第6章图注编号不连续",
                f"实测：{fig_nums}", "1..N 连续", str(fig_nums))
    img_paras = [
        b for b in ch6
        if b.kind == "p" and getattr(b, "obj", None) is not None
        and "<w:drawing" in b.obj._p.xml
    ]
    # 双列图片表里的图片不算段落；按表格 XML 里的 drawing 数补上
    tbl_drawings = 0
    for b in ch6:
        if b.kind == "tbl" and getattr(b, "obj", None) is not None:
            try:
                tbl_drawings += b.obj._tbl.xml.count("<w:drawing")
            except Exception:
                pass
    img_total = len(img_paras) + tbl_drawings
    if img_total != len(captions):
        add("V3.STRUCT.CHAPTER6_FIG_COUNT", "第6章图片与图注数量不一致",
            f"图片 {img_total} 张 / 图注 {len(captions)} 条",
            "图注数=图片数", f"{img_total}/{len(captions)}")
    missing_photo_captions = _missing_chapter6_photo_captions(
        captions,
        equipment,
        images,
        _chapter6_table_device_names(ch6),
        str((base or {}).get("unit_type") or "").strip(),
    )
    if missing_photo_captions:
        add(
            "V3.STRUCT.CHAPTER6_PHOTO_COVERAGE",
            "第6章设备配图覆盖不足",
            "以下图片附件在报告中没有独立图注："
            + "、".join(missing_photo_captions),
            "每个附件各写一条；单字段写设备名，多字段逐张写“设备名+字段名”",
            f"缺 {len(missing_photo_captions)} 项",
        )

    section_mismatches = _chapter6_photo_section_mismatches(
        ch6,
        equipment,
        base=base,
    )
    if section_mismatches:
        add(
            "V3.STRUCT.CHAPTER6_PHOTO_SECTION",
            "第6章照片放错系统小节",
            "；".join(
                f"{caption} 当前在「{actual}」，应在「{expected}」"
                for caption, actual, expected in section_mismatches
            ),
            "照片图注应位于设备路由指定的 6.x 系统小节",
            f"错位 {len(section_mismatches)} 条",
        )

    return findings


def check_chapter5_figures(blocks: Sequence[Block]) -> list[Finding]:
    """第5章图表校验：缺图可用可见“暂缺”说明降级为 P1，不阻断交付。"""
    ch5 = [
        block for block in blocks
        if block.chapter == 5
        and not (block.kind == "p" and re.search(r"\t\d+$", block.text))
    ]
    captions = [
        block for block in ch5
        if block.kind == "p" and re.match(r"^图5\.\d+", block.text)
    ]
    image_blocks = [
        block for block in ch5
        if block.kind == "p" and block.obj is not None
        and "<w:drawing" in block.obj._p.xml
    ]
    findings: list[Finding] = []

    def add(code: str, title: str, detail: str,
            expected: str, actual: str,
            severity: str = SEV_P0) -> None:
        findings.append(Finding(
            code=code,
            category="章节完整性",
            severity=severity,
            title=title,
            detail=detail,
            location="第5章",
            expected=expected,
            actual=actual,
        ))

    if not captions:
        add(
            "V3.STRUCT.CHAPTER5_FIG_COUNT",
            "第5章缺少图表",
            "未找到任何 图5.x 图注",
            "第5章图注与图片一一对应",
            "0 条图注",
            SEV_P1,
        )
        return findings

    placeholder_captions = [
        caption for caption in captions
        if "（暂缺：" in caption.text or "（暂缺:" in caption.text
    ]
    if placeholder_captions:
        add(
            "V3.STRUCT.CHAPTER5_FIG_PLACEHOLDER",
            "第5章存在可见缺图占位",
            "以下图注已用“暂缺”明确披露："
            + "、".join(
                re.match(r"^图5\.\d+", caption.text).group(0)
                for caption in placeholder_captions
            ),
            "缺图须有可见占位，图片与图注一一对应",
            f"暂缺 {len(placeholder_captions)} 条",
            SEV_P1,
        )

    expected_image_count = len(captions) - len(placeholder_captions)
    overall_count_mismatch = len(image_blocks) != expected_image_count
    if overall_count_mismatch:
        add(
            "V3.STRUCT.CHAPTER5_FIG_COUNT",
            "第5章图片与图注数量不一致",
            f"图片 {len(image_blocks)} 张 / 待配图图注 {expected_image_count} 条"
            f" / 图注总数 {len(captions)} 条",
            "有图图注数=图片数；缺图图注须有暂缺说明",
            f"{len(image_blocks)}/{expected_image_count}",
            SEV_P1,
        )

    numbers = []
    missing, extra = [], []
    pending_images = 0
    for block in ch5:
        if block.kind != "p":
            continue
        has_image = block.obj is not None and "<w:drawing" in block.obj._p.xml
        match = re.match(r"^图5\.(\d+)", block.text)
        if match:
            number = int(match.group(1))
            numbers.append(number)
            is_placeholder = "（暂缺：" in block.text or "（暂缺:" in block.text
            if is_placeholder:
                pass
            elif pending_images == 0:
                missing.append(f"图5.{number}")
            elif pending_images > 1:
                extra.append(f"图5.{number} 前有 {pending_images} 张图片")
            pending_images = 0
        elif has_image:
            pending_images += 1

    if pending_images:
        extra.append(f"末条图注后有 {pending_images} 张未配对图片")
    if numbers != list(range(1, len(numbers) + 1)):
        add(
            "V3.STRUCT.CHAPTER5_FIG_NUMBER",
            "第5章图注编号不连续",
            f"实测：{numbers}",
            "1..N 连续",
            str(numbers),
        )
    if missing and not overall_count_mismatch:
        add(
            "V3.STRUCT.CHAPTER5_FIG_COUNT",
            "第5章存在无图图注",
            "以下图注前没有图片：" + "、".join(missing),
            "有图图注前恰有 1 张图片；缺图须写可见暂缺说明",
            f"缺图 {len(missing)} 条",
            SEV_P1,
        )
    if extra:
        add(
            "V3.STRUCT.CHAPTER5_FIG_COUNT",
            "第5章图片未与图注一一对应",
            "；".join(extra),
            "每一条图注前恰有 1 张图片",
            "图片数量不匹配",
        )
    return findings


CH7_CLASSIFICATION_BAD = ("数据异常", "指标超标", "用能系统及设备问题", "计量与统计问题")
CH7_PLATFORM_BAD = PLATFORM_LANGUAGE_BAD
DEFAULT_CH7_METERING_CLASSES = ("用电", "用水", "用燃气", "用热")

# 7.1.1 计量状态是 0/1/空三态：空值只能省略，不能改写成“未获取到资料”或“待核实”。
# 这里只拦固定的推断句式，不把“燃气蒸汽锅炉未单独计量”等有字段支撑的事实句误伤。
RE_CHAPTER7_711_SPECULATIVE_METERING = re.compile(
    r"现场未获取到[^。；，,]{0,60}(?:单独计量|分类计量)[^。；，,]{0,40}(?:资料|情况)"
    r"|(?:厨房用水|空调供暖补水|供暖空调用水|绿化灌溉用水)"
    r"[^。；，,]{0,35}(?:单独计量|分类计量)?(?:情况)?待(?:进一步)?核实"
    r"|(?:厨房炊事及供冷供热用气|厨房炊事用气|供冷供热用气|供冷供热与厨房炊事用气)"
    r"[^。；，,]{0,30}(?:情况)?待(?:进一步)?核实"
    r"|(?:单独计量|分类计量|分别独立计量)情况待(?:进一步)?核实"
)

# 按面积缴费时，热量表与供热量不属于必须取得的审计数据。出现下列表述说明
# 作者把正常计费方式误判成了计量缺陷，后文还可能据此生成问题卡和整改建议。
RE_HEATING_AREA_BILLING_DEFECT = re.compile(
    r"(?:未安装|未设置|缺少|没有).{0,6}(?:热量(?:计量)?表|热计量表)"
    r"|供热量(?:无法|未)(?:单独)?计量"
    r"|(?:热力实物量|热力|供热量)(?:数据)?(?:缺失|无法取得)"
)


def chapter7_metering_classes(raw: Optional[dict[str, Any]]) -> tuple[str, ...]:
    """按 data.json 判断 7.1.1 实际需要覆盖的计量类别。

    年度消费量、计量器具或已登记设备任一成立即认为该类别存在；原始数据缺失时
    退回四类默认口径，供无 data.json 的独立调用保持兼容。
    """
    data = raw or {}
    yearly = [row for row in (data.get("energy_yearly") or []) if isinstance(row, dict)]
    metering = data.get("metering") or {}
    equipment = [eq for eq in (data.get("equipment") or []) if isinstance(eq, dict)]
    buildings = [b for b in (data.get("buildings") or []) if isinstance(b, dict)]
    water_aux = data.get("water_aux") or {}

    def positive(key: str) -> bool:
        return any(safe_float(row.get(key)) > 0 for row in yearly)

    classes: list[str] = []
    if positive("electricity_kwh") or safe_float(metering.get("electric_meters")) > 0:
        classes.append("用电")
    if (
        positive("water_m3")
        or safe_float(metering.get("water_meters")) > 0
        or str(metering.get("water_measured_depth") or "").strip()
        or any(water_aux.get(key) for key in ("greening", "other", "road"))
    ):
        classes.append("用水")
    gas_equipment = any(
        any(k in f"{eq.get('name') or ''}{eq.get('category') or ''}"
            for k in ("燃气", "锅炉", "溴化锂", "厨房", "食堂"))
        or eq.get("has_gas_use") not in (None, "")
        or eq.get("gas_value") not in (None, "")
        or eq.get("fuel_value") not in (None, "")
        for eq in equipment
    )
    if positive("natural_gas_m3") or safe_float(metering.get("gas_meters")) > 0 or gas_equipment:
        classes.append("用燃气")
    if (
        positive("heating_energy_kwh")
        or positive("heating_energy_heat_gj")
        or positive("heating_cost_wan")
        or safe_float(metering.get("heat_meters")) > 0
        or str(metering.get("heat_pay_type") or "").strip()
        or any(str(b.get("heating_source") or "").strip() for b in buildings)
    ):
        classes.append("用热")
    return tuple(classes) or DEFAULT_CH7_METERING_CLASSES


def check_chapter7_structure(
    blocks: Sequence[Block],
    *,
    metering_classes: Optional[Sequence[str]] = None,
) -> list[Finding]:
    """第7章结构（2026-10-21 样板口径，P1 只告警）。

    结构：7.1 用能系统现状分析（7.1.1 能耗监测系统 + 7.1.2… 问题卡片）；
    7.2 节能潜力分析及建议（与 7.1 一一对应 + 管理与行为节能 + 节能率分析）。
    """
    ch7 = [b for b in blocks
           if b.chapter == 7 and not (b.kind == "p" and re.search(r"\t\d+$", b.text))]
    if not ch7:
        return [Finding(
            code="V3.STRUCT.CHAPTER7_MISSING", category="章节完整性",
            severity=SEV_P1, title="第7章缺失", location="第7章",
            expected="第7章 节能效果与节能潜力分析", actual="未找到第7章")]

    findings: list[Finding] = []

    def add(code: str, title: str, detail: str = "", expected: str = "", actual: str = "") -> None:
        findings.append(Finding(
            code=code, category="章节完整性", severity=SEV_P1,
            title=title, detail=detail, location="第7章",
            expected=expected, actual=actual))

    title = next((b.text for b in ch7 if b.kind == "p" and b.text.startswith("第7章")), "")
    if "节能效果与节能潜力分析" not in title.replace(" ", ""):
        add("V3.STRUCT.CHAPTER7_TITLE", "第7章标题不符",
            f"实测：{title or '（空）'}", "第7章 节能效果与节能潜力分析", title)

    h71 = next((i for i, b in enumerate(ch7)
                if b.kind == "p" and re.match(r"^7\.1\s", b.text)), None)
    if h71 is None or "用能系统现状分析" not in ch7[h71].text:
        add("V3.STRUCT.CHAPTER7_71", "7.1 标题不符",
            "应为「7.1 用能系统现状分析」")

    subs71 = [(i, b.text) for i, b in enumerate(ch7)
              if b.kind == "p" and re.match(r"^7\.1\.\d+\s", b.text)]
    if not subs71:
        add("V3.STRUCT.CHAPTER7_SUBS", "7.1 未按问题卡片分节",
            "应使用 7.1.1、7.1.2… 一题一节")
    else:
        if "能耗监测" not in subs71[0][1]:
            add("V3.STRUCT.CHAPTER7_711", "7.1.1 不是能耗监测系统",
                f"实测：{subs71[0][1]}", "7.1.1 能耗监测系统（固定第一节）")
        if not 3 <= len(subs71) <= 8:
            add("V3.STRUCT.CHAPTER7_SUBCOUNT", f"7.1 问题卡片数量异常（{len(subs71)} 节）",
                "典型 3～8 节，按实际问题取", "3～8 节", f"{len(subs71)} 节")
        for _, t in subs71:
            hit = [w for w in CH7_CLASSIFICATION_BAD if w in t]
            if hit:
                add("V3.STRUCT.CHAPTER7_CLASSNAME", "7.1.x 使用了分类名",
                    f"{t}（命中：{hit[0]}）", "标题写具体问题名")

        # 7.1.1 只覆盖本项目实际存在且有证据的计量类别
        start = subs71[0][0]
        end = subs71[1][0] if len(subs71) > 1 else len(ch7)
        body = "".join(b.text for b in ch7[start + 1:end] if b.kind == "p")
        cover_keys = {
            "用电": ("用电",),
            "用水": ("用水",),
            "用燃气": ("燃气",),
            "用热": ("用热", "供暖", "供热量", "热量计量"),
        }
        required_classes = tuple(
            metering_classes or DEFAULT_CH7_METERING_CLASSES
        )
        missing = [
            k for k in required_classes
            if not any(x in body for x in cover_keys.get(k, ()))
        ]
        if missing:
            add("V3.STRUCT.CHAPTER7_711_COVER", "7.1.1 未覆盖应有计量类别",
                "缺：" + "、".join(missing), "、".join(required_classes))

    h72 = next((i for i, b in enumerate(ch7)
                if b.kind == "p" and re.match(r"^7\.2\s", b.text)), None)
    if h72 is None or "节能潜力分析及建议" not in ch7[h72].text:
        add("V3.STRUCT.CHAPTER7_72", "7.2 标题不符",
            "应为「7.2 节能潜力分析及建议」")

    subs72 = [(i, b.text) for i, b in enumerate(ch7)
              if b.kind == "p" and re.match(r"^7\.2\.\d+\s", b.text)]
    if subs71 and len(subs72) != len(subs71) + 2:
        add("V3.STRUCT.CHAPTER7_MAP", "7.2 建议数量与 7.1 不对应",
            f"7.1.x {len(subs71)} 节 / 7.2.x {len(subs72)} 节",
            "7.2 = 7.1 + 管理与行为节能 + 节能率分析",
            f"{len(subs72)} 节")
    if subs72:
        tail = [t for _, t in subs72[-2:]]
        if "管理与行为节能" not in tail[0] or "节能率分析" not in tail[1]:
            add("V3.STRUCT.CHAPTER7_TAIL", "7.2 末尾两节不符",
                f"实测末两节：{tail}", "管理与行为节能 → 节能率分析")

    text = "\n".join(b.text for b in ch7 if b.kind == "p")
    hits = [w for w in CH7_PLATFORM_BAD if w in text]
    if hits:
        add("V3.STRUCT.CHAPTER7_PLATFORM", "第7章出现平台语言",
            "命中：" + "、".join(hits),
            "删除平台语言；字段为空时省略结论，不得替换为「现场未获取到」或「待核实」")

    return findings


def check_chapter7_711_metering_semantics(blocks: Sequence[Block]) -> list[Finding]:
    """7.1.1 空计量字段不得被改写成“未获取到/待核实”。

    只扫描 7.1.1 到下一个 7.1.x（或 7.2）之间的正文。明确登记为 0 的
    “未单独计量”是合法事实；“现场未获取到……计量资料”“……计量情况待进一步
    核实”才是把空值反向推断成结论，记 P1。
    """
    ch7 = [
        b for b in blocks
        if b.chapter == 7 and not (b.kind == "p" and re.search(r"\t\d+$", b.text))
    ]
    start = next(
        (
            i for i, b in enumerate(ch7)
            if b.kind == "p" and re.match(r"^7\.1\.1\s+能耗监测", b.text)
        ),
        None,
    )
    if start is None:
        return []
    end = next(
        (
            i for i in range(start + 1, len(ch7))
            if ch7[i].kind == "p"
            and (re.match(r"^7\.1\.\d+\s", ch7[i].text)
                 or re.match(r"^7\.2\s", ch7[i].text))
        ),
        len(ch7),
    )

    hits: list[str] = []
    for block in ch7[start + 1:end]:
        if block.kind != "p" or not block.text:
            continue
        match = RE_CHAPTER7_711_SPECULATIVE_METERING.search(block.text)
        if match:
            hits.append(f"命中「{match.group(0)}」；原文：{block.text.strip()[:140]}")

    if not hits:
        return []
    return [
        Finding(
            code="V3.STRUCT.CHAPTER7_711_METERING_SPECULATION",
            category="写作规范",
            severity=SEV_P1,
            title="7.1.1 将空计量字段误写为未获取或待核实",
            detail="；".join(hits[:6]),
            location="第7章 7.1.1",
            expected=(
                "计量状态按 0=明确无、1=明确有、空=省略处理；"
                "空值不得推断为未单独计量或待核实"
            ),
            actual=f"{len(hits)} 处推断性表述",
            suggestion=(
                "删除空字段对应的用途及计量结论；已确认的未计量事实保持黑字。"
                "只有两个证据确实冲突并已提请单位确认时，才写清冲突内容并标红【待核实】"
            ),
        )
    ]


def check_heating_billing_semantics(
    blocks: Sequence[Block], heat_pay_type: str
) -> list[Finding]:
    """按面积缴费不得被误写成热量计量缺陷。

    仅在 `data.json → metering.heat_pay_type` 明确为按面积缴费时触发。
    `heat_meters=0`、缴费方式缺失或按计量表缴费，都不能套用这条规则。
    """
    if "按面积" not in str(heat_pay_type or ""):
        return []

    hits: list[tuple[int, str, str]] = []
    for block in blocks:
        texts: list[str] = []
        if block.kind == "p" and block.text:
            texts.append(block.text)
        elif block.kind == "tbl":
            try:
                texts.extend(
                    cell.text
                    for row in block.obj.rows
                    for cell in row.cells
                    if cell.text
                )
            except (AttributeError, TypeError):
                pass
        for text in texts:
            match = RE_HEATING_AREA_BILLING_DEFECT.search(text)
            if match:
                hits.append((block.chapter, match.group(0), text.strip()[:120]))

    if not hits:
        return []

    chapters = sorted({chapter for chapter, _, _ in hits if chapter})
    location = (
        "、".join(f"第{chapter}章" for chapter in chapters)
        if chapters else "全文"
    )
    details = [
        f"{f'第{chapter}章：' if chapter else ''}命中「{phrase}」；原文：{text}"
        for chapter, phrase, text in hits[:6]
    ]
    return [
        Finding(
            code="V3.STRUCT.HEATING_AREA_BILLING",
            category="写作规范",
            severity=SEV_P1,
            title="按面积缴费被误写为热量计量缺陷",
            detail="；".join(details),
            location=location,
            expected=(
                "按面积缴费只客观写供暖面积、计费单价和费用；"
                "不得写未安装热量表、供热量无法计量或热力数据缺失"
            ),
            actual=f"{len(hits)} 处错误定性",
            suggestion=(
                "删除计量缺陷、待核实和整改表述；缴费方式为按面积时，"
                "热量表与供热量不是必须取得的审计数据"
            ),
        )
    ]


RE_APPENDIX_START = re.compile(r"^附录(?:\s*[:：]|[0-9一二三四五六七八九十]+[：:])")
RE_PAREN_ITEM = re.compile(r"^[（(]\d+[)）]\s*\S")


def check_chapter8_summary(blocks: Sequence[Block]) -> list[Finding]:
    """检查第8章是否为平铺结论，并与第5/7章条目数及名称联动。

    第8章按三份外部样板采用平铺结构：无 8.x 分节、无表格；建议清单每项
    独立成段。条数不能手写拍脑袋：指标数取第5章 5.3.x，问题数取第7章
    7.1.x，建议数取第7章 7.2.x 中除“节能率分析”以外的各节。
    """
    title_index = next(
        (
            i for i, b in enumerate(blocks)
            if b.kind == "p"
            and b.chapter == 8
            and b.text.startswith("第8章")
            and not re.search(r"\t\d+$", b.text)
        ),
        None,
    )
    if title_index is None:
        return [Finding(
            code="V3.STRUCT.CHAPTER8_TITLE",
            category="章节完整性",
            severity=SEV_P1,
            title="第8章缺失",
            location="第8章",
            expected="第8章 审计结论",
            actual="未找到第8章",
        )]

    end = len(blocks)
    for i in range(title_index + 1, len(blocks)):
        block = blocks[i]
        if block.kind == "p" and RE_APPENDIX_START.match(block.text):
            end = i
            break
    ch8 = blocks[title_index:end]
    findings: list[Finding] = []

    def add(code: str, title: str, detail: str = "",
            expected: str = "", actual: str = "") -> None:
        findings.append(Finding(
            code=code,
            category="章节完整性",
            severity=SEV_P1,
            title=title,
            detail=detail,
            location="第8章",
            expected=expected,
            actual=actual,
        ))

    chapter_title = ch8[0].text.strip()
    if chapter_title != "第8章 审计结论":
        add(
            "V3.STRUCT.CHAPTER8_TITLE",
            "第8章标题不符",
            f"实测：{chapter_title}",
            "第8章 审计结论（不带“与建议”）",
            chapter_title,
        )

    section_headings = [
        b.text for b in ch8
        if b.kind == "p" and re.match(r"^8\.\d+(?:\.\d+)?\s", b.text)
    ]
    if section_headings:
        add(
            "V3.STRUCT.CHAPTER8_SECTION",
            "第8章出现 8.x 分节",
            "；".join(section_headings[:5]),
            "平铺式，无 8.x 分节",
            f"{len(section_headings)} 个分节标题",
        )

    table_count = sum(1 for b in ch8 if b.kind == "tbl")
    if table_count:
        add(
            "V3.STRUCT.CHAPTER8_TABLE",
            "第8章出现正文表格",
            expected="无表格（附录表格不计入第8章）",
            actual=f"{table_count} 张",
        )

    expected_indicators = sum(
        1 for b in blocks
        if b.kind == "p"
        and b.chapter == 5
        and re.match(r"^5\.3\.\d+\s", b.text)
        and not re.search(r"\t\d+$", b.text)
    )
    indicator_items = [
        b.text for b in ch8[1:]
        if b.kind == "p"
        and re.match(r"^\d+[.．、]\s*\S", b.text)
        and "分别为" in b.text
    ]
    if expected_indicators and len(indicator_items) != expected_indicators:
        add(
            "V3.STRUCT.CHAPTER8_INDICATORS",
            "第8章指标条数与第5章不一致",
            f"第5章 5.3.x {expected_indicators} 项 / 第8章逐条 {len(indicator_items)} 项",
            "逐项写全，每项独立成段",
            f"{len(indicator_items)} 项",
        )

    ch7 = [
        b for b in blocks
        if b.kind == "p"
        and b.chapter == 7
        and not re.search(r"\t\d+$", b.text)
    ]
    problem_titles = [
        b.text for b in ch7 if re.match(r"^7\.1\.\d+\s", b.text)
    ]
    recommendation_titles = [
        b.text for b in ch7 if re.match(r"^7\.2\.\d+\s", b.text)
    ]
    recommendation_titles = [
        t for t in recommendation_titles if "节能率分析" not in t
    ]

    chapter8_text = "\n".join(b.text for b in ch8 if b.kind == "p")
    problem_match = re.search(r"发现用能管理问题\s*(\d+)\s*项", chapter8_text)
    suggestion_match = re.search(
        r"提出[^。；\n]{0,20}建议(?:共计)?\s*(\d+)\s*条",
        chapter8_text,
    )
    count_errors: list[str] = []
    if problem_titles:
        if not problem_match:
            count_errors.append(f"未写问题数量（应为{len(problem_titles)}项）")
        elif int(problem_match.group(1)) != len(problem_titles):
            count_errors.append(
                f"问题数写{problem_match.group(1)}项（应为{len(problem_titles)}项）"
            )
    if recommendation_titles:
        if not suggestion_match:
            count_errors.append(f"未写建议数量（应为{len(recommendation_titles)}条）")
        elif int(suggestion_match.group(1)) != len(recommendation_titles):
            count_errors.append(
                f"建议数写{suggestion_match.group(1)}条（应为{len(recommendation_titles)}条）"
            )
    if count_errors:
        add(
            "V3.STRUCT.CHAPTER8_COUNTS",
            "第8章问题/建议计数与第7章不一致",
            "；".join(count_errors),
            "问题数=7.1.x；建议数=7.2.x 除“节能率分析”外各节",
        )

    suggestion_items = [
        b.text.strip() for b in ch8[1:]
        if b.kind == "p" and RE_PAREN_ITEM.match(b.text.strip())
    ]
    if recommendation_titles:
        if len(suggestion_items) != len(recommendation_titles):
            add(
                "V3.STRUCT.CHAPTER8_LIST_FORMAT",
                "第8章建议清单未逐项分行",
                f"建议项段落 {len(suggestion_items)} 个 / 应分开 {len(recommendation_titles)} 项",
                "每条建议各占一个独立段落，不把多条用分号挤在同一段",
                f"{len(suggestion_items)} 段",
            )
        elif any(
            len(re.findall(r"[（(]\d+[)）]", item)) > 1
            for item in suggestion_items
        ):
            add(
                "V3.STRUCT.CHAPTER8_LIST_FORMAT",
                "第8章建议清单存在合并段落",
                "同一段中出现多个建议编号",
                "每条建议各占一个独立段落",
            )

        expected_names = [
            re.sub(r"^7\.2\.\d+\s*", "", t).strip()
            for t in recommendation_titles
        ]
        if len(suggestion_items) == len(expected_names):
            for item, expected_name in zip(suggestion_items, expected_names):
                if expected_name not in item:
                    add(
                        "V3.STRUCT.CHAPTER8_ITEM_TITLE",
                        "第8章建议名称与第7章不一致",
                        f"实测：{item[:60]}",
                        expected_name,
                    )

    return findings


def check_tables_and_placeholders(
    blocks: Sequence[Block], registry: Sequence[dict[str, str]] = ()
) -> list[Finding]:
    findings: list[Finding] = []
    total_tables = sum(1 for b in blocks if b.kind == "tbl")
    if total_tables < MIN_TABLES:
        findings.append(
            Finding(
                code="V3.STRUCT.TABLE_COUNT",
                category="章节完整性",
                severity=SEV_P1,
                title=f"表格数量偏少（{total_tables} 张）",
                expected=f"≥ {MIN_TABLES} 张",
                actual=f"{total_tables} 张",
                suggestion="核对表1~表3、第2章建筑表、第5章指标表是否齐备",
            )
        )

    # 表题检查：正文为「表X.Y 标题」；附录为「表N 标题」，每个附录独立从1编号。
    # 封面/信息表区域（第1章之前）不计；封面三表在 CAPTIONLESS_ALLOWED 内豁免；5.1 参考表走 CH5_REF_TABLES 专项检查。
    captionless: list[str] = []
    ch5_ref: list[str] = []
    appendix_numbering: list[str] = []
    last_appendix_table: dict[int, int] = {}
    prev_text, prev_chapter = "", None
    current_appendix, prev_appendix = 0, 0
    for b in blocks:
        text = (b.text or "").strip()
        if b.kind == "p":
            if text:
                # 目录缓存条目（Word 更新目录后以「\t页码」结尾）：不参与表题/附录章节判定，
                # 否则目录里的「附录1：…」会把后续正文表格全部当成附录表。
                if re.search(r"\t\d+$", text):
                    continue
                appendix_heading = RE_APPENDIX_HEADING.match(text)
                if appendix_heading:
                    current_appendix = int(appendix_heading.group(1))
                prev_text, prev_chapter = text, getattr(b, "chapter", None)
                prev_appendix = current_appendix
            continue
        if b.kind != "tbl":
            continue
        if not prev_chapter:                      # 封面/信息表区域：不属于正文表格
            continue
        if prev_text in CH5_REF_TABLES:
            ch5_ref.append(prev_text[:30] or "（表格上方无段落）")
            continue
        appendix_caption = (
            RE_APPENDIX_TABLE_CAPTION.match(prev_text)
            if prev_appendix
            else None
        )
        valid_caption = (
            bool(appendix_caption)
            if prev_appendix
            else bool(RE_BODY_TABLE_CAPTION.match(prev_text))
        )
        if valid_caption or prev_text in CAPTIONLESS_ALLOWED:
            if appendix_caption:
                number = int(appendix_caption.group(1))
                expected = last_appendix_table.get(prev_appendix, 0) + 1
                if number != expected:
                    appendix_numbering.append(
                        f"附录{prev_appendix}：表{number}，应为表{expected}"
                    )
                last_appendix_table[prev_appendix] = number
            continue
        captionless.append(prev_text[:30] or "（表格上方无段落）")
    if captionless:
        findings.append(
            Finding(
                code="V3.STRUCT.TABLE_CAPTION",
                category="章节完整性",
                severity=SEV_P2,
                title=f"有 {len(captionless)} 张正文表缺表题（表X.Y）",
                detail="；".join(f"第{i+1}处「{t}」" for i, t in enumerate(captionless[:5])),
                expected="正文表用 `表X.Y 标题`；附录表用 `表N 标题`",
                actual=f"{len(captionless)} 张表上方不是表题行",
                suggestion="正文按章内连续编号；附录从表1起独立连续编号，表题独占一行并紧邻表格上方",
            )
        )

    if appendix_numbering:
        findings.append(
            Finding(
                code="V3.STRUCT.APPENDIX_TABLE_NUMBER",
                category="章节完整性",
                severity=SEV_P2,
                title=f"有 {len(appendix_numbering)} 处附录表号不连续",
                detail="；".join(appendix_numbering[:5]),
                expected="每个附录均从 `表1` 开始连续编号",
                actual="附录内表号未按1、2、3…连续排列",
                suggestion="按附录分别重排表号，不使用表1-1、表1.1或跨附录连续编号",
            )
        )

    if ch5_ref:
        findings.append(
            Finding(
                code="V3.STRUCT.CH5_REF_TABLE",
                category="章节完整性",
                severity=SEV_P1,
                title=f"第5章出现「写作参考」类数据表 {len(ch5_ref)} 张（禁止进正文）",
                detail="；".join(f"第{i+1}处「{t}」" for i, t in enumerate(ch5_ref[:5])),
                expected="5.1 无表（规范口径）；参考数据仅以文字行保留",
                actual=f"{len(ch5_ref)} 张参考表被渲染为正文表格",
                suggestion="从装配稿删除该表；参考数据改用文字行（保留「写作参考」字样供断言器拦截）",
            )
        )

    full_text = "\n".join(b.text for b in blocks if b.kind == "p")
    # 表格单元格文本并入占位符扫描（表内【待补充】也必须 P0 阻塞；
    # 原实现只扫段落，审计基本信息表/设备表内的占位符必然漏检）
    _cell_texts: list[str] = []
    for b in blocks:
        if b.kind != "tbl":
            continue
        try:
            for row in b.obj.rows:
                for cell in row.cells:
                    _cell_texts.append(cell.text)
        except Exception:
            continue
    if _cell_texts:
        full_text = full_text + "\n" + "\n".join(_cell_texts)

    # 占位符按"每段/每单元格"逐个归属，区分"已登记的数据缺失"与"真漏填"
    scan_texts: list[str] = [b.text for b in blocks if b.kind == "p" and b.text] + _cell_texts
    registered_keywords: list[str] = []
    for item in registry:
        for key in ("field", "label", "location"):
            value = str(item.get(key) or "").strip()
            if value:
                registered_keywords.append(value)

    for token, label in PLACEHOLDERS:
        hits = [text for text in scan_texts if token in text]
        if not hits:
            continue
        registered = [
            text for text in hits
            if any(keyword in text for keyword in registered_keywords)
        ]
        unregistered = [text for text in hits if text not in registered]
        if unregistered:
            findings.append(
                Finding(
                    code="V3.STRUCT.PLACEHOLDER",
                    category="章节完整性",
                    severity=SEV_P0,
                    title=f"残留{label} {len(unregistered)} 处",
                    detail=f"标记='{token}'",
                    expected="0 处",
                    actual=f"{len(unregistered)} 处",
                    suggestion="补齐对应数据或删除占位段落后重新生成",
                )
            )
        if registered:
            findings.append(
                Finding(
                    code="V3.STRUCT.PLACEHOLDER_REGISTERED",
                    category="章节完整性",
                    severity=SEV_P1,
                    title=f"已登记的数据缺失占位 {len(registered)} 处（不阻塞交付）",
                    detail=(
                        f"标记='{token}'；已在 {MISSING_REGISTRY_FILE} 登记："
                        + "、".join(
                            str(item.get("label") or item.get("field") or "?")
                            for item in registry
                        )
                    ),
                    expected="报告中如实说明数据缺失，并告知用户补录",
                    actual=f"{len(registered)} 处占位（已登记）",
                    suggestion="按已登记缺失项处理：保留占位、交付时说明；补录数据后重算重出",
                )
            )

    missing_tables = [name for name in REQUIRED_TABLES if name not in full_text]
    if missing_tables:
        findings.append(
            Finding(
                code="V3.STRUCT.REQUIRED_TABLE",
                category="章节完整性",
                severity=SEV_P1,
                title=f"缺必备表：{'、'.join(missing_tables)}",
                location="审计基本信息",
                suggestion="补齐审计机构信息表/审计组人员名单/配合人员名单",
            )
        )
    return findings


# ================================================================
#  格式规范
# ================================================================

@dataclass
class Violation:
    """格式违规累加器（内部可变，仅用于统计，不对外暴露）。"""

    label: str
    expected: str
    samples: list[str] = field(default_factory=list)
    count: int = 0

    def add(self, sample: str) -> None:
        self.count += 1
        if len(self.samples) < FORMAT_SAMPLE_LIMIT:
            self.samples.append(sample)


def _east_asia_font(run: Any) -> Optional[str]:
    from docx.oxml.ns import qn

    properties = run._element.rPr
    if properties is None or properties.rFonts is None:
        return None
    return properties.rFonts.get(qn("w:eastAsia"))


def _paragraph_font(paragraph: Any) -> tuple[Optional[str], Optional[float], Optional[bool]]:
    """取首个非空 run 的显式字体设置。None 表示继承样式，不判违规。"""
    for run in paragraph.runs:
        if not run.text.strip():
            continue
        name = _east_asia_font(run) or run.font.name
        size = run.font.size.pt if run.font.size is not None else None
        return name, size, run.font.bold
    return None, None, None


def _classify(text: str) -> str:
    if _chapter_number(text):
        return "h1"
    if RE_H3.match(text):
        return "h3"
    if RE_H2.match(text):
        return "h2"
    if RE_CAPTION.match(text.strip()):
        return "caption"
    return "body" if len(text) >= BODY_MIN_CHARS else "skip"


def check_format(blocks: Sequence[Block]) -> list[Finding]:
    specs = {
        "h1": FMT_H1,
        "h2": FMT_H2,
        "h3": FMT_H3,
        "body": FMT_BODY,
        "caption": FMT_CAPTION,
    }
    violations: dict[str, Violation] = {}

    def record(key: str, label: str, expected: str, sample: str) -> None:
        violations.setdefault(key, Violation(label, expected)).add(sample)

    for block in blocks:
        if block.kind != "p" or not block.text:
            continue
        kind = _classify(block.text)
        if kind == "skip":
            continue
        spec = specs[kind]
        kind_label = KIND_LABELS.get(kind, kind)
        excerpt = block.text[:24]
        name, size, bold = _paragraph_font(block.obj)

        if spec.get("font") and name is not None and name != spec["font"]:
            record(f"{kind}.font", f"{kind_label} 中文字体", str(spec["font"]), f"{excerpt} → {name}")
        if spec.get("size") and size is not None and abs(size - float(spec["size"])) > 0.51:
            record(f"{kind}.size", f"{kind_label} 字号", f"{spec['size']}pt", f"{excerpt} → {size}pt")
        if spec.get("bold") and bold is False:
            record(f"{kind}.bold", f"{kind_label} 加粗", "加粗", excerpt)

        paragraph_format = block.obj.paragraph_format
        alignment = paragraph_format.alignment
        if alignment is not None and int(alignment) != int(spec["align"]):
            record(
                f"{kind}.align",
                f"{kind_label} 对齐",
                str(spec["align"]),
                f"{excerpt} → {int(alignment)}",
            )

        if kind == "body":
            spacing = paragraph_format.line_spacing
            if spacing is not None and abs(float(spacing) - FMT_BODY["line_spacing"]) > 0.05:
                record("body.spacing", "正文行距", "1.5 倍", f"{excerpt} → {spacing}")
            indent = paragraph_format.first_line_indent
            if indent is not None and abs(indent.pt - FMT_BODY["indent_pt"]) > 2.0:
                record(
                    "body.indent",
                    "正文首行缩进",
                    "2 字符（24pt）",
                    f"{excerpt} → {indent.pt:.1f}pt",
                )

    bad_rows = 0
    total_rows = 0
    for block_index, block in enumerate(blocks):
        if block.kind != "tbl":
            continue
        if is_appendix2_table(blocks, block_index):
            continue
        for row in block.obj.rows:
            total_rows += 1
            height = row.height
            if height is None or abs(int(height) - TABLE_ROW_HEIGHT_EMU) > TABLE_ROW_HEIGHT_TOL:
                bad_rows += 1
    if total_rows and bad_rows:
        record(
            "table.row_height",
            "表格行高",
            "1.01cm 固定行高",
            f"{bad_rows}/{total_rows} 行未设定或不符",
        )

    return [
        Finding(
            code=f"V3.FORMAT.{key.upper().replace('.', '_')}",
            category="格式规范",
            severity=SEV_P2,
            title=f"{violation.label}不符规范（{violation.count} 处）",
            detail="; ".join(violation.samples),
            expected=violation.expected,
            actual=f"{violation.count} 处偏离",
            suggestion="对齐 format_spec.FormatSpec 重新生成，勿手工改样式",
        )
        for key, violation in sorted(violations.items())
    ]


# ================================================================
#  报告定位
# ================================================================

def locate_report(
    project: str, report: Optional[str] = None, output_dir: Optional[str] = None
) -> tuple[Optional[Path], str]:
    if report:
        path = Path(report).expanduser()
        return (path, "") if path.is_file() else (None, f"报告文件不存在: {path}")

    search_dirs = [project_dir(project, output_dir), Path.cwd()]
    candidates: list[Path] = []
    for directory in search_dirs:
        if directory.is_dir():
            candidates += [
                p for p in directory.glob("*.docx") if not p.name.startswith("~$")
            ]
    if not candidates:
        return None, (
            "未找到 .docx 报告。用 --report <路径> 显式指定，"
            f"或把报告放到 {search_dirs[0]}"
        )
    preferred = [p for p in candidates if "能源审计报告" in p.name] or candidates
    return max(preferred, key=lambda p: p.stat().st_mtime), ""


# ================================================================
#  主流程
# ================================================================

def load_missing_registry(
    project: str, output_dir: Optional[str] = None
) -> list[dict[str, str]]:
    """读 <项目>/missing_items.json（可选）。缺失返回空列表 → 占位符一律按 P0 处理。"""
    path = project_dir(project, output_dir) / MISSING_REGISTRY_FILE
    data = read_json(path)
    items = data.get("items") if isinstance(data, dict) else None
    out: list[dict[str, str]] = []
    for item in items or []:
        if isinstance(item, dict):
            out.append({str(k): str(v) for k, v in item.items() if v is not None})
    return out

def check_attribution_layering(project: str) -> list[Finding]:
    """5.2「归因下沉」律 1 —— 总量图注后第一段不得含归因词（2026-09-29 接入自动闸门）。

    此前该检查只能手动跑：`ea-validation/scripts/check_attribution_layering.py` 的 docstring 自述
    "建议性检查，尚未接入 datava REPORT_REVIEW 的 P0/P1 闸门"。实测漏检事故：烟台法院报告的
    5.2.1「…可能得益于节能改造…」与 5.2.2「…与节水管理措施…有关」两处越级归因，直到交付前人工核对才发现。

    判据与定位**完全复用**该脚本（结构定位：总量图注 → 紧随其后的第一段；费用节跳过；
    "提请核实"语境豁免）。严重级别 **P1（待修，不阻塞交付）**：它是明确的规则违反（rules.md 律 1），
    但不改变数据结论，故不设 P0。
    """
    try:
        _scripts_dir = str(Path(__file__).resolve().parents[1])   # …/ea-validation/scripts
        if _scripts_dir not in sys.path:
            sys.path.insert(0, _scripts_dir)
        from check_attribution_layering import resolve_source, scan  # type: ignore
    except Exception as exc:
        return [Finding(
            code="V3.CH5.ATTRIB_CHECKER_UNAVAILABLE",
            category="写作规范",
            severity=SEV_P2,
            title="5.2 归因下沉检查未能执行",
            detail=f"无法加载 check_attribution_layering：{exc}",
            suggestion="确认 ea-validation/scripts/check_attribution_layering.py 存在且可导入",
        )]

    src = Path(resolve_source(project or "", ""))
    if not src.is_file():
        return []
    try:
        hits, _checked = scan(src.read_text(encoding="utf-8", errors="replace").splitlines())
    except Exception as exc:
        return [Finding(
            code="V3.CH5.ATTRIB_CHECKER_UNAVAILABLE",
            category="写作规范",
            severity=SEV_P2,
            title="5.2 归因下沉检查未能执行",
            detail=f"扫描 {src.name} 失败：{exc}",
            suggestion="确认第5章装配稿编码正常（UTF-8）",
        )]

    out: list[Finding] = []
    for h in hits:
        words = "、".join(h.get("words") or [])
        out.append(Finding(
            code="V3.CH5.ATTRIB_LAYERING",
            category="写作规范",
            severity=SEV_P1,
            title=f"5.2 越级归因（归因下沉律 1）：{h.get('section', '')}",
            detail=f"{src.name} 第 {h.get('line')} 行命中归因词「{words}」；原文："
                   f"{str(h.get('text') or '')[:120]}",
            location=f"第5章 {h.get('section', '')}",
            expected="总量图注之后那一段只写增量 / 增减率 / 波动区间 / 极值",
            actual=f"出现归因词「{words}」",
            suggestion="把归因移到该品种的逐月段（图5.N+1 之后），只挂设备形式或现场事件；"
                       "挂不上改写「成因待核实」（rules.md《归因下沉三律》律 1）",
        ))
    return out


def run(
    project: str,
    *,
    report: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> ReviewResult:
    try:
        from docx import Document
    except ImportError as exc:
        return build_result(MODE, project, [], error=f"python-docx 不可用: {exc}")

    path, error = locate_report(project, report, output_dir)
    if error or path is None:
        return build_result(MODE, project, [], error=error or "报告定位失败")

    try:
        document = Document(str(path))
        blocks = parse_blocks(document)
    except Exception as exc:
        return build_result(MODE, project, [], error=f"报告解析失败 ({path.name}): {exc}")

    raw = read_json(project_data_path(project))
    base = (raw or {}).get("base") or {}
    truth_area = safe_float(base.get("building_area"))
    buildings = [b for b in ((raw or {}).get("buildings") or []) if isinstance(b, dict)]
    garage_area = sum(safe_float(b.get("garage_area")) for b in buildings)
    unit_areas = [safe_float(b.get("area")) for b in buildings]
    years = sorted(
        int(safe_float(row.get("year")))
        for row in ((raw or {}).get("energy_yearly") or [])
        if safe_float(row.get("year")) > 0
    )
    heat_pay_type = str(
        ((raw or {}).get("metering") or {}).get("heat_pay_type") or ""
    ).strip()

    findings: list[Finding] = []
    registry = load_missing_registry(project, output_dir)
    findings += check_global_platform_language(
        blocks,
        document_xml=document.element.xml,
    )
    findings += check_cover_consistency(blocks, base)
    findings += check_chapters(blocks)
    findings += check_management_document_consistency(blocks, raw or {})
    findings += check_heating_billing_semantics(blocks, heat_pay_type)
    findings += check_tables_and_placeholders(blocks, registry)
    findings += check_province_rules(blocks)
    findings += check_chapter6_structure(
        blocks,
        public_institution=str(base.get("unit_type", "")).strip() == "公共机构",
        equipment=((raw or {}).get("equipment") or []),
        images=((raw or {}).get("images") or []),
        base=base,
    )
    findings += check_chapter5_figures(blocks)
    findings += check_chapter7_structure(
        blocks,
        metering_classes=chapter7_metering_classes(raw),
    )
    findings += check_chapter7_711_metering_semantics(blocks)
    findings += check_chapter8_summary(blocks)
    findings += check_ch5_narrative(blocks)
    # 5.2 归因下沉（律 1）——2026-09-29 由"手动建议性检查"升级为 V3 自动闸门项（P1，不阻塞）
    findings += check_attribution_layering(project)
    unit_type = str(base.get("unit_type") or "").strip()
    findings += check_building_tables(
        blocks,
        public_building=unit_type == "公共建筑",
        building_names=[
            str(building.get("name") or "")
            for building in buildings
            if str(building.get("name") or "").strip()
        ],
    )
    findings += check_area_consistency(extract_areas(blocks), truth_area, garage_area, unit_areas)
    findings += check_energy_consistency(blocks)
    if years:
        findings += check_year_coverage(blocks, years)
    findings += check_format(blocks)

    result = build_result(
        MODE,
        project,
        findings,
        inputs={
            "报告": str(path),
            "data.json": "已读取" if raw else "缺失（跳过与数据源比对）",
            "missing_items.json": (
                f"已登记 {len(registry)} 项缺失（占位按 P1 放行）" if registry
                else "未提供（占位一律按 P0 阻塞）"
            ),
        },
        extra={
            "paragraphs": sum(1 for b in blocks if b.kind == "p"),
            "tables": sum(1 for b in blocks if b.kind == "tbl"),
            "chapters": sorted({b.chapter for b in blocks if b.chapter}),
            "audit_years": years,
            "missing_registry": len(registry),
        },
    )

    save_dir = project_dir(project, output_dir)
    review_path = Path(write_json(save_dir / "report_review.json", result.to_dict()))
    result = with_artifacts(result, {"report_review.json": str(review_path)})
    result = with_artifacts(
        result,
        {
            "report_review.txt": write_text(
                save_dir / "report_review.txt", result.render_text()
            )
        },
    )
    write_json(review_path, result.to_dict())
    return result
