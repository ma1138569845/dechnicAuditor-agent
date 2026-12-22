"""能源审计报告装配器（脚本化装配 B1）—— T1 骨架 + T2 章节 + T3 附录 + T4 页眉水印页脚

一次构建报告 docx 的固定版式 + 章节正文 + 附录 + 页眉/水印/页脚：
  封面（3空 + 单位22pt + 报告名26pt + 8空 + 机构/日期 + 分页）
  三张信息表（能源审计机构 / 审计组 / 配合人员，数据源 data.json）
  目录页（'目  录' 标题无标题样式防自收录 + TOC 域 \\o "1-2"（只收章/节两级，2026-10-10 定），其后插「下一页」分节符（前置节｜正文节分界）
  第 1~8 章渲染（chapter_md/chN.md → Heading 样式 + 正文 + 表格 + 图 + OMML 公式）
  附录渲染（chapter_md/appendix.md → '附录：'总页 + 附录内表格 + 附录说明文字）

T2 章节渲染（md 元素映射，对齐 45 页终稿）：
  - H1 宋体15pt居中 / H2 宋体14pt / H3 宋体12pt（Heading 样式 + 直接格式）
  - 正文：1.5 倍行距、两端对齐、首行缩进 2 字符（firstLineChars=200）
  - 表格：Table Grid、12pt 居中、垂直居中、行高 1.01cm、首行加粗
  - 表题/子标题（**…**）：居中 12pt 加粗；图注：居中 12pt 不加粗
  - 项目符号：Wingdings U+F06C 实心圆点（numId=1 的 abstractNum lvl0 重定义）
  - 公式：md 占位 [FORMULAn] → assets/omml_formulas.json 注入 OMML（居中段）
  - 图片：report_images.json 清单（图注精确匹配）；第6章设备照片 6.8cm、
    每行两张、末张居中，其他章节图片维持 12cm 独立居中段 + 图注段

T3 附录渲染特例：
  - '# 附录：'：H1 样式但 12pt 不加粗左对齐
  - '附录N：…' 清单行：1.5 行距、无缩进、无对齐覆盖
  - '表N …' 行：附录内表题，居中 12pt 加粗；每个附录独立从表1计数

T4 页眉/水印/页脚（构建内直写；2026-09-22 起分两节，页眉页脚按节装配）：
  - 分节：目录后插「下一页」分节符——前置节（封面/信息表/目录）｜正文节（第1~8章+附录）
  - 前置节页眉：仅 EAWatermark 水印（无文字、无边框）——assets/header_template_prebody.xml
  - 正文节页眉：单位全称 + 两空格 + "能源审计报告"，右对齐宋体 10.5pt + 底边线 + 水印——assets/header_template.xml
  - 正文节页脚：居中 PAGE 纯数字（从 1 重起，w:pgNumType start=1）——assets/footer_template.xml
  - 前置节无页脚引用（封面/信息表/目录不显示页眉文字与页脚）；水印按规范覆盖全部页面
  - settings.xml 写 updateFields（打开提示更新域）；模板单位名以 {{UNIT}} 占位注入。
  模板来源：烟台法院 45 页终稿（2026-09 验收版；前置页排除为 2026-09-22 新口径，有意偏离终稿）。

后续阶段（T5 收尾 PDF）在此骨架上叠加。

用法:
  python build_energy_audit_docx.py --project-dir <项目目录> [--out <docx路径>]
         [--figure-policy placeholder|strict]
  数据源: <项目目录>/data.json + chapter_md/ + report_images.json
  默认输出: <项目目录>/output/_script_build/<单位全称>能源审计报告.docx

格式基准: ea-authoring/references/docx-techniques.md（现行；旧 docx-ooxml-techniques.md 已归档）
交付基准: 烟台经开区法院 45 页终稿（2026-09）
"""
import argparse
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import zipfile
from datetime import datetime

from docx import Document
from docx.enum.section import WD_SECTION, WD_ORIENT
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

SONG = "宋体"
TNR = "Times New Roman"
HEAD_COLOR = RGBColor(0x1A, 0x1A, 0x1A)  # 与终稿标题色一致
RED_NOTE_COLOR = RGBColor(0xC0, 0x00, 0x00)  # 5.2 逐月段“异常原因请核实”红字注（2026-10-14）
# 红字注识别：以“注：”开头且含“异常原因请核实”（其他“注：”保持黑色）
RED_NOTE_RE = re.compile(r"^注：.*异常原因请核实")
APPENDIX_TABLE_CAPTION_RE = re.compile(r"^表\s*(\d+)\s+(.+)$")
LEGACY_APPENDIX_TABLE_CAPTION_RE = re.compile(
    r"^附表\s*\d+\s*[.\-–—]\s*\d+\s+(.+)$"
)


def _appendix_caption_title(line):
    """返回附录表题名；兼容旧“附表X-Y”输入，输出统一由调用方重编号。"""
    match = APPENDIX_TABLE_CAPTION_RE.match(line)
    if match:
        return match.group(2).strip()
    match = LEGACY_APPENDIX_TABLE_CAPTION_RE.match(line)
    return match.group(1).strip() if match else None


# 正文占位标记（2026-10-16 用户定）：含【待核实】/【待补充数据】/【待核验】/【待确认】的**句子**
# 一律渲染成红字（与 5.2.1 的"注：…异常原因请核实"红注同一色 C00000，但作用于句子级）。
# 背景：实测岚山"热力数据待补录核实【待核实】"这类话混在长段落里，黑字不易被审核人抓到。
# 触发词两种写法都认：带括号的占位标记，以及不带括号的裸写法。
# 2026-11-10 起以【待补充数据】为准，旧【待补充】继续兼容识别。
# "待核实"（实测 5.2.4、5.4.2、第6章 都有裸写法；只盯括号形式会漏一半）。
VERIFY_MARK_RE = re.compile(r"【待(?:核实|补充数据|补充|核验|确认)】|待核实")
W_NS_DECL = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
BULLET_CHAR = "\uf06c"  # Wingdings 实心圆点（对齐 45 页终稿）

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_ASSETS_DIR = os.path.normpath(os.path.join(_SCRIPT_DIR, "..", "assets"))

CHAPTERS = tuple(f"ch{n}" for n in range(1, 9))
CHAPTER5_MANIFEST = "chapter5_figures.json"
CHAPTER5_FIGURE_ISSUES = "chapter5_figure_issues.json"
CHAPTER5_CAPTION_RE = re.compile(r"^图5\.(\d+)\s+\S.+$")
CHAPTER5_PLACEHOLDER_RE = re.compile(r"（暂缺[：:].*）$")
CHAPTER6_PHOTO_CAPTION_RE = re.compile(r"^图6\.\d+\s+\S.+$")
CHAPTER6_PHOTO_WIDTH_CM = 6.8
CHAPTER6_PHOTO_COLUMN_WIDTH_CM = 7.3

_THEME_ATTRS = ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme")


class FigureBindingError(ValueError):
    """第5章图注、生成清单、图片文件和清单条目不一致。"""


class ReportFamilyContractError(ValueError):
    """项目报告族不受支持，或该族的章节/附录输入不完整。"""


def _load_report_family_contracts():
    path = os.path.abspath(__file__)
    while True:
        target = os.path.join(
            path, "tools", "energy_audit", "report_family.py"
        )
        if os.path.isfile(target):
            spec = importlib.util.spec_from_file_location(
                "docx_builder_report_family", target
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


def _load_public_building_table_contracts():
    path = os.path.abspath(__file__)
    while True:
        target = os.path.join(
            path, "tools", "energy_audit", "public_building_table.py"
        )
        if os.path.isfile(target):
            spec = importlib.util.spec_from_file_location(
                "docx_builder_public_building_table", target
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


def _load_reporting_period_contracts():
    path = os.path.abspath(__file__)
    while True:
        target = os.path.join(
            path, "tools", "energy_audit", "reporting_periods.py"
        )
        if os.path.isfile(target):
            spec = importlib.util.spec_from_file_location(
                "docx_builder_reporting_periods", target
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
        from tools.energy_audit import reporting_periods  # type: ignore
        return reporting_periods
    except ImportError as exc:
        raise ImportError("无法加载报告年度完整性规则") from exc


resolve_report_family, ReportFamilyUnsupported = _load_report_family_contracts()
PUBLIC_BUILDING_TABLE = _load_public_building_table_contracts()
REPORTING_PERIODS = _load_reporting_period_contracts()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path: str, payload: dict):
    """原子写入机器可读的图表问题清单。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".",
        suffix=".tmp",
        dir=os.path.dirname(os.path.abspath(path)),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _strip_chapter5_placeholder(text: str) -> str:
    """可见缺图后缀只属于装配稿，不参与清单绑定。"""
    return CHAPTER5_PLACEHOLDER_RE.sub("", text.strip()).strip()


def _chapter5_visible_reason(issue: dict) -> str:
    """把技术问题翻成报告正文可读的缺图说明，避免泄漏文件名/字段名。"""
    code = str((issue or {}).get("code") or "")
    reason = str((issue or {}).get("reason") or "").strip()
    if code == "manifest_missing_status" and reason:
        return reason
    return {
        "chart_file_missing": "未取得本次可用的图表文件",
        "chart_hash_mismatch": "本次图表文件校验异常",
        "chart_hash_invalid": "本次图表文件缺少有效校验信息",
        "report_images_mismatch": "图表清单与本次生成记录不一致",
        "caption_mismatch": "图注与本次生成清单不一致",
        "manifest_missing": "缺少本次第5章图表生成清单",
        "manifest_invalid": "第5章图表生成清单无法读取",
        "markdown_missing": "缺少第5章装配稿",
        "markdown_invalid": "第5章装配稿图注格式异常",
        "report_images_missing": "缺少第5章图表清单",
        "report_images_invalid": "第5章图表清单无法读取",
    }.get(code, reason or "未取得可用的本次图表")


def _chapter5_captions(md_path: str) -> list:
    captions, markdown_images = [], []
    with open(md_path, encoding="utf-8") as f:
        for line_no, raw in enumerate(f, 1):
            text = raw.strip()
            if text.startswith("![图5."):
                markdown_images.append(f"第{line_no}行")
            elif CHAPTER5_CAPTION_RE.match(text):
                captions.append(text)
    if markdown_images:
        raise FigureBindingError(
            "第5章装配稿含 Markdown 图片语法（"
            + "、".join(markdown_images[:3])
            + "），装配器不会按图片渲染；请改为裸图注行"
        )
    return captions


def _validate_chapter5_figures(project_dir: str, strict: bool = False) -> dict:
    """校验第5章图表三方绑定。

    默认返回可信图片与问题清单，让缺图以可见“暂缺”占位进入 Word；
    strict=True 时任一问题仍抛 FigureBindingError，供最终严格审核使用。
    """
    manifest_path = os.path.join(project_dir, CHAPTER5_MANIFEST)
    md_path = os.path.join(project_dir, "chapter_md", "ch5_import.md")
    images_path = os.path.join(project_dir, "report_images.json")
    result = {
        "manifest": {},
        "issues": [],
        "safe_images": {},
    }

    def add_issue(code: str, reason: str, figure_no: str = "",
                  caption: str = ""):
        result["issues"].append({
            "figure_no": figure_no,
            "caption": caption,
            "code": code,
            "reason": reason,
        })

    def finish():
        if strict and result["issues"]:
            detail = "；".join(
                issue["reason"] for issue in result["issues"][:5]
            )
            raise FigureBindingError(detail)
        return result

    if not os.path.isfile(manifest_path):
        add_issue(
            "manifest_missing",
            f"缺第5章图表生成清单: {manifest_path}",
        )
        return finish()
    if not os.path.isfile(md_path):
        add_issue("markdown_missing", f"缺第5章装配稿: {md_path}")
        return finish()
    if not os.path.isfile(images_path):
        add_issue("report_images_missing", f"缺图清单: {images_path}")
        return finish()

    try:
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        add_issue("manifest_invalid", f"{CHAPTER5_MANIFEST} 无法读取: {exc}")
        return finish()
    if not isinstance(manifest, dict):
        add_issue("manifest_invalid", f"{CHAPTER5_MANIFEST} 顶层必须是对象")
        return finish()
    result["manifest"] = manifest
    figures = manifest.get("figures")
    if not isinstance(figures, list):
        add_issue("manifest_invalid", f"{CHAPTER5_MANIFEST} 缺 figures 数组")
        return finish()

    try:
        with open(images_path, encoding="utf-8") as f:
            image_doc = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        add_issue("report_images_invalid", f"{images_path} 无法读取: {exc}")
        return finish()
    images = (image_doc.get("images") or []) if isinstance(image_doc, dict) else []
    if not isinstance(images, list):
        add_issue("report_images_invalid", f"{images_path} 的 images 必须是数组")
        return finish()

    by_caption = {}
    for entry in images:
        if not isinstance(entry, dict):
            continue
        caption = str(entry.get("caption") or "").strip()
        if caption.startswith("图5."):
            by_caption.setdefault(caption, []).append(entry)

    captions, seen = [], set()
    clear_all_images = False
    for index, figure in enumerate(figures, 1):
        if not isinstance(figure, dict):
            add_issue(
                "manifest_figure_invalid",
                f"{CHAPTER5_MANIFEST} figures[{index - 1}] 不是对象",
            )
            clear_all_images = True
            continue
        figure_no = str(figure.get("figure_no") or "")
        caption = str(figure.get("caption") or "").strip()
        if figure_no != f"5.{index}":
            add_issue(
                "figure_number_mismatch",
                f"第5章图号不连续：第 {index} 条应为 5.{index}，实际 {figure_no!r}",
                figure_no,
                caption,
            )
            clear_all_images = True
        if not CHAPTER5_CAPTION_RE.match(caption) or not caption.startswith(
                f"图5.{index} "):
            add_issue(
                "caption_invalid",
                f"第5章图号与图注不一致：figure_no=5.{index}，caption={caption!r}",
                figure_no,
                caption,
            )
            clear_all_images = True
        if caption in seen:
            add_issue(
                "caption_duplicate",
                f"第5章生成清单存在重复图注: {caption}",
                figure_no,
                caption,
            )
            clear_all_images = True
        seen.add(caption)
        captions.append(caption)

        if str(figure.get("status") or "").strip().lower() == "missing":
            add_issue(
                "manifest_missing_status",
                str(figure.get("reason") or "本次未生成该图"),
                figure_no,
                caption,
            )
            continue

        figure_ok = True
        src = str(figure.get("src") or "").replace("/", os.sep)
        if not src or os.path.isabs(src):
            add_issue(
                "chart_path_invalid",
                f"{caption} 的 src 必须是项目内相对路径",
                figure_no,
                caption,
            )
            figure_ok = False
        chart_path = os.path.abspath(os.path.join(project_dir, src))
        try:
            if os.path.commonpath([os.path.abspath(project_dir), chart_path]) != \
                    os.path.abspath(project_dir):
                raise ValueError
        except ValueError:
            add_issue(
                "chart_path_invalid",
                f"{caption} 的 src 越出项目目录: {src}",
                figure_no,
                caption,
            )
            figure_ok = False
        if figure_ok and not os.path.isfile(chart_path):
            add_issue(
                "chart_file_missing",
                f"{caption} 的图文件不存在: {src}",
                figure_no,
                caption,
            )
            figure_ok = False
        expected_hash = str(figure.get("sha256") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
            add_issue(
                "chart_hash_invalid",
                f"{caption} 缺有效 sha256",
                figure_no,
                caption,
            )
            figure_ok = False
        if figure_ok and _sha256_file(chart_path) != expected_hash:
            add_issue(
                "chart_hash_mismatch",
                f"{caption} 的图文件哈希与生成清单不一致",
                figure_no,
                caption,
            )
            figure_ok = False

        if figure_ok:
            matches = by_caption.get(caption) or []
            if len(matches) != 1:
                add_issue(
                    "report_images_mismatch",
                    f"{caption} 在 report_images.json 中应恰好 1 条，实际 {len(matches)} 条",
                    figure_no,
                    caption,
                )
                figure_ok = False
            else:
                entry = matches[0]
                if str(entry.get("src") or "").replace("\\", "/") != \
                        str(figure.get("src") or "").replace("\\", "/"):
                    add_issue(
                        "report_images_mismatch",
                        f"{caption} 的 report_images src 与 manifest 不一致",
                        figure_no,
                        caption,
                    )
                    figure_ok = False
                if str(entry.get("sha256") or "").strip().lower() != expected_hash:
                    add_issue(
                        "report_images_mismatch",
                        f"{caption} 的 report_images sha256 与 manifest 不一致",
                        figure_no,
                        caption,
                    )
                    figure_ok = False
        if figure_ok and not clear_all_images:
            result["safe_images"][caption] = [
                str(figure.get("src") or "").replace("\\", "/")
            ]

    try:
        md_captions = [
            _strip_chapter5_placeholder(c)
            for c in _chapter5_captions(md_path)
        ]
    except FigureBindingError as exc:
        add_issue("markdown_invalid", str(exc))
        clear_all_images = True
        md_captions = []
    if md_captions != captions:
        add_issue(
            "caption_mismatch",
            "第5章装配稿图注与生成清单不一致："
            f"md={md_captions}；manifest={captions}",
        )
        clear_all_images = True
    if clear_all_images:
        result["safe_images"] = {}
    return finish()


def _ensure_rfonts(rpr):
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.append(rf)
    for k in _THEME_ATTRS:  # 主题字体属性优先级高于显式值，必须清除
        rf.attrib.pop(qn(k), None)
    rf.set(qn("w:ascii"), TNR)
    rf.set(qn("w:hAnsi"), TNR)
    rf.set(qn("w:eastAsia"), SONG)
    rf.set(qn("w:cs"), TNR)
    return rf


def set_font(run, size=12, bold=False, color=None):
    """统一设置 run 字体：西文 TNR + 中文宋体。"""
    run.font.name = TNR
    run.font.size = Pt(size)
    run.font.bold = bold
    _ensure_rfonts(run._element.get_or_add_rPr())
    if color is not None:
        run.font.color.rgb = color


def _para(doc, text="", *, size=12, bold=False, color=None, align=None,
          line=None, space_before=None, space_after=None):
    p = doc.add_paragraph()
    if align is not None:
        p.alignment = align
    pf = p.paragraph_format
    if line is not None:
        pf.line_spacing = line
    if space_before is not None:
        pf.space_before = Pt(space_before)
    if space_after is not None:
        pf.space_after = Pt(space_after)
    if text:
        set_font(p.add_run(text), size, bold, color)
    return p


def _spacers(doc, n):
    for _ in range(n):
        _para(doc, "", line=1.5, space_before=0, space_after=0)


def _page_break(doc):
    p = doc.add_paragraph()
    br = OxmlElement("w:br")
    br.set(qn("w:type"), "page")
    p.add_run()._r.append(br)
    return p


def _add_toc_field(paragraph):
    """插入 TOC 域（\\o "1-2"：只收章/节两级），占位文本待 Word 打开/收尾脚本更新。

    2026-10-10 由 1-3 改 1-2（用户定）：正文仍保留 5.3.1/7.1.1 这类三级标题，
    但目录只列到二级——与 report-format-spec.md「TOC \\o "1-2"」及淄博一四八、
    莘县行政审批等 10 份样板一致（原 1-3 会让目录多出 26 条三级细目、涨到 1.5 页）。
    """
    run = paragraph.add_run()
    f1 = OxmlElement("w:fldChar"); f1.set(qn("w:fldCharType"), "begin"); run._r.append(f1)
    instr = OxmlElement("w:instrText"); instr.set(qn("xml:space"), "preserve")
    instr.text = ' TOC \\o "1-2" '
    run._r.append(instr)
    f2 = OxmlElement("w:fldChar"); f2.set(qn("w:fldCharType"), "separate"); run._r.append(f2)
    t = OxmlElement("w:t"); t.text = "（打开文档后目录将自动更新）"; run._r.append(t)
    f3 = OxmlElement("w:fldChar"); f3.set(qn("w:fldCharType"), "end"); run._r.append(f3)
    set_font(run, 12)


DIAG_CELL_RE = re.compile(r"^(?P<row>[^\\|]{1,6})\\(?P<col>[^\\|]{1,6})$")


def _diag_header_cell(cell, top_text: str, bottom_text: str):
    """把表头首格渲染成斜线表头（对齐莘县样板 表5.1 的「类型\\时间」）。

    样板实测（word/document.xml）：单元格 `tcBorders` 内含
    `<w:tl2br w:val="single" w:sz="8"/>`（左上→右下对角线），格内**两段文本**：
    第 1 段「类型」居中加粗，第 2 段「时间」默认对齐加粗，均宋体 12pt。
    """
    # 第 1 段：复用 python-docx 建表时生成的空段
    p1 = cell.paragraphs[0]
    p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pf1 = p1.paragraph_format
    pf1.space_before = Pt(0)
    pf1.space_after = Pt(0)
    pf1.line_spacing = 1.0
    set_font(p1.add_run(top_text), 12, True)

    # 第 2 段（默认左对齐，与样板一致）
    p2 = cell.add_paragraph()
    pf2 = p2.paragraph_format
    pf2.space_before = Pt(0)
    pf2.space_after = Pt(0)
    pf2.line_spacing = 1.0
    set_font(p2.add_run(bottom_text), 12, True)

    # 对角线（tcBorders 在 CT_TcPr 里的位置须在 w:vAlign 之前，故 addprevious）
    tcPr = cell._tc.get_or_add_tcPr()
    borders = parse_xml(
        '<w:tcBorders xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:tl2br w:val="single" w:sz="8" w:space="0" w:color="auto"/></w:tcBorders>')
    valign = tcPr.find(qn("w:vAlign"))
    if valign is not None:
        valign.addprevious(borders)
    else:
        tcPr.append(borders)


def _add_table(
    doc,
    rows,
    bold_first_row=True,
    equal_width_cm=None,
    row_height_cm=1.01,
    keep_together=None,
    repeat_header=True,
):
    """通用表格：12pt 居中、垂直居中、行高 1.01cm，首行加粗（对齐 45 页终稿）。

    bold_first_row=False：无表头行的表（建筑基本信息表：全表不加粗，2026-09-20）；
    equal_width_cm：等宽列宽（建筑表 ≈3.66cm/列）。
    """
    n_cols = max(len(r) for r in rows)
    t = doc.add_table(rows=len(rows), cols=n_cols)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    if equal_width_cm:
        # 防溢出（2026-10-29）：等宽列宽 × 列数不得超过纵向正文可用宽
        # （21.0 - 3.17×2 = 14.66cm）；浙江公共建筑族建筑表 10 列时原 3.66cm/列会撑到 36.6cm。
        equal_width_cm = min(equal_width_cm, 14.66 / n_cols)
        t.autofit = False
        for ci in range(n_cols):
            t.columns[ci].width = Cm(equal_width_cm)
    elif n_cols >= 2:
        # 按内容长度加权分配列宽（2026-10-29）：避免「主要技术参数」这类长文本列
        # 被 Word 自动布局压成竖排单字、行高被撑爆（浙江公共建筑族表6.1 实测）。
        lens = []
        for ci in range(n_cols):
            longest = max((len(str(r[ci])) if ci < len(r) else 0) for r in rows)
            lens.append(min(max(longest, 3), 20))
        total = float(sum(lens)) or 1.0
        widths = [14.66 * L / total for L in lens]
        MINW = 1.6
        shortfall = sum(MINW - w for w in widths if w < MINW)
        spare = sum(w - MINW for w in widths if w > MINW)
        if shortfall > 0 and spare > 0:
            k = max(0.0, (spare - shortfall) / spare)
            widths = [w if w < MINW else MINW + (w - MINW) * k for w in widths]
        t.autofit = False
        for ci in range(n_cols):
            t.columns[ci].width = Cm(widths[ci])
    for ri, data in enumerate(rows):
        row = t.rows[ri]
        row.height = Cm(row_height_cm)
        # 2026-10-21：表头跨页重复 + 单行不跨页；小表（≤8 行）整表保持在同一页
        trPr = row._tr.get_or_add_trPr()
        if ri == 0 and repeat_header:
            trPr.append(OxmlElement("w:tblHeader"))
        trPr.append(OxmlElement("w:cantSplit"))
        keep_table_together = (
            len(rows) <= 8 if keep_together is None else bool(keep_together)
        )
        for ci in range(n_cols):
            cell = row.cells[ci]
            if equal_width_cm:
                cell.width = Cm(equal_width_cm)
            elif n_cols >= 2:
                cell.width = Cm(widths[ci])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            txt = data[ci] if ci < len(data) else ""
            if bold_first_row and ri == 0 and ci == 0:
                m_diag = DIAG_CELL_RE.match(txt.strip())
                if m_diag:                      # 「类型\时间」→ 斜线表头（2026-10-16）
                    _diag_header_cell(cell, m_diag.group("row"), m_diag.group("col"))
                    continue
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            pf = p.paragraph_format
            pf.space_before = Pt(0)
            pf.space_after = Pt(0)
            pf.line_spacing = 1.0
            if keep_table_together and ri < len(rows) - 1:
                pf.keep_with_next = True
            set_font(p.add_run(txt), 12, bool(bold_first_row and ri == 0))
    return t


def _info_title(doc, text):
    return _para(doc, text, size=12, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, line=1.0)


def _build_cover(doc, unit, org, date_text):
    """封面版式对齐规范报告（淄博一四八样板，2026-09-28 用户要求）。

    样板实测坐标（PDF 量取，自页面顶端）：单位名 y=4.76cm、报告名 y=6.53cm、
    机构名 y=24.43cm、日期 y=25.53cm；字号 30/30/16/16pt，前两行行距固定 50pt。
    本实现：首行留白 46pt（≈1.62cm）→ 两行 30pt 标题（行距 50pt）→ 23 个空行 → 16pt 落款，
    实测落款位置与样板相差 <0.3cm。
    改动前：单位名 22pt／报告名 26pt（行距 1.5）、落款 14pt 不加粗、间隔 8 空行。
    """
    # 长单位名按语义断行，避免 Word 在行末留下单字孤行；每多一行减少 3 个空行，
    # 使机构名和日期仍落在封面同一页。
    unit_lines = [unit]
    if len(unit) > 12 and "专家公寓" in unit and not unit.startswith("专家公寓"):
        prefix, suffix = unit.split("专家公寓", 1)
        if prefix:
            unit_lines = [prefix, "专家公寓" + suffix]
    _para(doc, "", line=Pt(46), space_before=0, space_after=0)   # 首行留白（对齐样板 4.76cm）
    for text in (*unit_lines, "能源审计报告"):
        if text:
            _para(doc, text, size=30, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER,
                  line=Pt(50), space_before=0, space_after=0)
    _spacers(doc, max(14, 23 - 3 * (len(unit_lines) - 1)))
    for text in (org, date_text):
        if text:
            _para(doc, text, size=16, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER,
                  line=1.5, space_before=0, space_after=0)
    # 2026-09-29 修空白页：封面**不再追加"分页段落"**——原写法在封面刚好占满一页时
    # （有落款日期行时实测 y=727pt，已接近可用下边界）该空段落自身溢出到次页，
    # 它带来的分页又把信息表推到第 3 页 → 第 2 页变成空白页（中医/烟台实测，山东因无日期行幸免）。
    # 改为把"另起一页"交给**下一段**（信息表首标题）的 pageBreakBefore —— 落款坐标一字不动。


def _resolve_cover_date(base):
    """封面日期兜底：报告日期 → 审计结束月 → 当前月。

    数据补采可能在 report_date 来源缺失时把该字段重写为空。封面日期属于正式交付
    要素，装配阶段必须再次兜底，不能因上游空值静默删除整行。
    """
    for key in ("report_date", "audit_end"):
        value = str((base or {}).get(key) or "").strip()
        if value:
            return value
    return datetime.now().strftime("%Y年%m月")


def _build_info_page(doc, institution, team, coop):
    _info_title(doc, "能源审计机构信息表").paragraph_format.page_break_before = True
    _add_table(doc, institution)
    _info_title(doc, "能源审计组人员名单")
    _add_table(doc, team)
    _info_title(doc, "能源审计配合人员名单")
    _add_table(doc, coop)
    doc.add_paragraph()
    # 同上：信息页之后不再插分页段落，由目录标题承担（见 _build_toc_page）


def _build_toc_page(doc):
    _para(doc, "目  录", size=15, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER,
          line=1.5).paragraph_format.page_break_before = True
    _add_toc_field(doc.add_paragraph())


def _setup_page(doc):
    """页面参数按节应用（幂等；分节后对全部节再跑一次）。"""
    for s in doc.sections:
        s.page_width, s.page_height = Cm(21.0), Cm(29.7)
        s.top_margin = s.bottom_margin = Cm(2.54)
        s.left_margin = s.right_margin = Cm(3.17)
        s.header_distance = Cm(1.5)
        s.footer_distance = Cm(1.75)


# 附录2（建筑能耗数据信息表）为 7 列宽表，单独用横向页；其余章节与附录一律纵向。
# 用户口径（2026-09-28）：**只有附录2 相关表格所在页面横向，其他不要动**。
APX2_LANDSCAPE_HEADING = "附录2："


def _start_landscape_section(doc):
    """在当前位置插入分节符并切到横向（只作用于其后的内容）。"""
    doc.add_section(WD_SECTION.NEW_PAGE)
    s = doc.sections[-1]
    s.orientation = WD_ORIENT.LANDSCAPE
    s.page_width, s.page_height = Cm(29.7), Cm(21.0)
    # 页边距沿用纵向口径（2.54/3.17）→ 可用正文宽 23.36cm，7 列放得下
    return s


def _end_landscape_section(doc):
    """切回纵向（附录2 之后的附录继续纵向排版）。"""
    doc.add_section(WD_SECTION.NEW_PAGE)
    s = doc.sections[-1]
    s.orientation = WD_ORIENT.PORTRAIT
    s.page_width, s.page_height = Cm(21.0), Cm(29.7)
    return s


def _setup_styles(doc):
    """标题样式定义：宋体 15/14/12 加粗 + 大纲级别；Normal 宋体 12pt。"""
    normal = doc.styles["Normal"]
    normal.font.name = TNR
    normal.font.size = Pt(12)
    _ensure_rfonts(normal.element.get_or_add_rPr())
    for lv, size in ((1, 15), (2, 14), (3, 12)):
        st = doc.styles[f"Heading {lv}"]
        st.font.name = TNR
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = HEAD_COLOR
        _ensure_rfonts(st.element.get_or_add_rPr())
        pf = st.paragraph_format
        pf.keep_with_next = True
        pf.keep_together = True
        pf.space_before = Pt(0)
        pf.space_after = Pt(0)
        pf.line_spacing = 1.7
        ppr = st.element.get_or_add_pPr()
        if ppr.find(qn("w:outlineLvl")) is None:
            ol = OxmlElement("w:outlineLvl")
            ol.set(qn("w:val"), str(lv - 1))
            ppr.append(ol)


def _setup_bullet_numbering(doc):
    """把 numId=1 引用的 abstractNum lvl0 重定义为 Wingdings 实心圆点（对齐终稿）。"""
    root = doc.part.numbering_part.element
    num = next((n for n in root.findall(qn("w:num")) if n.get(qn("w:numId")) == "1"), None)
    if num is None:
        print("WARN: numbering.xml 无 numId=1，项目符号不可用")
        return
    aid = num.find(qn("w:abstractNumId")).get(qn("w:val"))
    ab = next((a for a in root.findall(qn("w:abstractNum"))
               if a.get(qn("w:abstractNumId")) == aid), None)
    if ab is None:
        print("WARN: abstractNum 缺失（numId=1）")
        return
    old = next((l for l in ab.findall(qn("w:lvl")) if l.get(qn("w:ilvl")) == "0"), None)
    new = parse_xml(
        f'<w:lvl {W_NS_DECL} w:ilvl="0">'
        '<w:start w:val="1"/><w:numFmt w:val="bullet"/>'
        f'<w:lvlText w:val="{BULLET_CHAR}"/><w:lvlJc w:val="left"/>'
        '<w:pPr><w:ind w:left="420" w:hanging="420"/></w:pPr>'
        '<w:rPr><w:rFonts w:ascii="Wingdings" w:hAnsi="Wingdings" w:hint="default"/></w:rPr>'
        '</w:lvl>')
    if old is not None:
        ab.replace(old, new)
    else:
        ab.append(new)


def _set_update_fields(doc):
    """settings.xml 写 <w:updateFields w:val="true"/>（打开时提示更新域）。"""
    el = doc.settings.element
    if el.find(qn("w:updateFields")) is None:
        uf = OxmlElement("w:updateFields")
        uf.set(qn("w:val"), "true")
        # CT_Settings is an ordered sequence: updateFields belongs after the
        # print/save flags and before hdrShapeDefaults, document defaults and
        # compatibility blocks. Appending it produces schema-invalid XML.
        el.insert_element_before(
            uf,
            "w:hdrShapeDefaults",
            "w:footnotePr",
            "w:endnotePr",
            "w:compat",
            "w:docVars",
            "w:rsids",
            "w:mathPr",
            "w:themeFontLang",
            "w:clrSchemeMapping",
            "w:doNotIncludeSubdocsInStats",
            "w:doNotAutoCompressPictures",
            "w:forceUpgrade",
            "w:captions",
            "w:readModeInkLockDown",
            "w:smartTagType",
            "w:schemaLibrary",
            "w:shapeDefaults",
            "w:doNotEmbedSmartTags",
            "w:decimalSymbol",
            "w:listSeparator",
        )


def _set_pg_num_start(doc, start=1):
    """正文节（分节后第 2 节）页码从 start 重起。

    2026-09-28：附录2 会再切横向/纵向节，正文节不再是「最后一节」，
    因此锁定 sections[1]；页码从正文节起连续，横向附录2 页沿用同一序列。
    """
    sectPr = doc.sections[1]._sectPr if len(doc.sections) > 1 else doc.sections[-1]._sectPr
    for el in sectPr.findall(qn("w:pgNumType")):
        sectPr.remove(el)
    pg = OxmlElement("w:pgNumType")
    pg.set(qn("w:start"), str(start))
    sectPr.insert_element_before(
        pg, "w:cols", "w:formProt", "w:vAlign", "w:noEndnote", "w:titlePg",
        "w:textDirection", "w:bidi", "w:rtlGutter", "w:docGrid",
        "w:printerSettings", "w:sectPrChange")


def _ensure_hf_parts(doc):
    """分节创建页眉/页脚部件（内容由 _inject_header_footer 按节映射 zip 级注入）。

    前置节：仅页眉部件（将注入「仅水印」模板）；不建页脚引用（前置页无页脚）。
    正文节及其后的所有节（含附录2 横向节、附录2 之后的纵向节）：页眉 + 页脚。
    调用时机必须在 add_section 之后（否则创建会被节克隆串件）。
    """
    if len(doc.sections) < 2:
        print(f"WARN: 期望 ≥2 节（前置/正文），实际 {len(doc.sections)} 节")
    pre = doc.sections[0]
    pre.header.is_linked_to_previous = False
    for body in doc.sections[1:]:          # 正文节 + 附录2 横向节 + 之后的节
        body.header.is_linked_to_previous = False
        body.footer.is_linked_to_previous = False


def _hf_target_map(z):
    """解析每节的页眉/页脚部件名：sectPr 引用 → r:id → rels → Target。

    返回按 document.xml 中 sectPr 出现顺序的列表；节序 = 前置节在前、正文节（body 级）在后。
    规避 Python 库保存时 header1/header2 部件序号分配顺序的不可依赖性。
    """
    doc = parse_xml(z.read("word/document.xml"))
    rid_map = {}
    try:
        rels = parse_xml(z.read("word/_rels/document.xml.rels"))
    except KeyError:
        rels = None
    if rels is not None:
        for rel in rels:
            rid_map[rel.get("Id")] = rel.get("Target")
    out = []
    for sp in doc.findall(".//" + qn("w:sectPr")):
        entry = {"header": [], "footer": []}
        for tag, key in ((qn("w:headerReference"), "header"),
                         (qn("w:footerReference"), "footer")):
            for ref in sp.findall(tag):
                tgt = (rid_map.get(ref.get(qn("r:id"))) or "").lstrip("/")
                if tgt and not tgt.startswith("word/"):
                    tgt = "word/" + tgt
                if tgt:
                    entry[key].append(tgt)
        out.append(entry)
    return out


def _inject_header_footer(out_path, unit):
    """按节映射注入页眉/页脚（2026-09-22 分节版）。

    - 前置节（封面/信息表/目录）：页眉 = 仅水印（header_template_prebody.xml）；无页脚。
    - 正文节及之后的全部节（第1~8章+附录，含附录2 横向节）：页眉 = 单位名+报告名+水印
      （header_template.xml）；页脚 = 居中 PAGE 纯数字（footer_template.xml）。
      2026-09-28：附录2 另切横向/纵向节后，按「第 1 节=前置，其余节=正文侧」统一注入。
    """
    hdr_path = os.path.join(_ASSETS_DIR, "header_template.xml")
    hdr_pre_path = os.path.join(_ASSETS_DIR, "header_template_prebody.xml")
    ftr_path = os.path.join(_ASSETS_DIR, "footer_template.xml")
    for p in (hdr_path, hdr_pre_path, ftr_path):
        if not os.path.exists(p):
            print(f"WARN: 模板缺失 {p}，跳过页眉页脚注入")
            return
    with open(hdr_path, encoding="utf-8") as f:
        hdr = f.read().replace("{{UNIT}}", unit)
    with open(hdr_pre_path, encoding="utf-8") as f:
        hdr_pre = f.read().replace("{{UNIT}}", unit)
    with open(ftr_path, encoding="utf-8") as f:
        ftr = f.read()
    out_path = os.fspath(out_path)
    tmp = out_path + ".tmp"
    with zipfile.ZipFile(out_path) as src:
        sec_maps = _hf_target_map(src)
        if len(sec_maps) < 2:
            print(f"WARN: 文档节数={len(sec_maps)}（期望 ≥2），按首节处理")
        pre_map, body_map = sec_maps[0], sec_maps[1]
        if pre_map["footer"]:
            print("WARN: 前置节存在页脚引用 {}（应为空）".format(pre_map["footer"]))
        override = {}
        for name in pre_map["header"]:
            override[name] = hdr_pre
        for m in sec_maps[1:]:                      # 正文侧全部节（含附录2 横向节）
            for name in m["header"]:
                override[name] = hdr
            for name in m["footer"]:
                override[name] = ftr
        if len(pre_map["header"]) != 1 or len(body_map["header"]) != 1 \
                or len(body_map["footer"]) != 1 or pre_map["footer"]:
            print(
                f"WARN: 节引用异常（前置 header={len(pre_map['header'])} footer={len(pre_map['footer'])}；"
                f"正文 header={len(body_map['header'])} footer={len(body_map['footer'])}）"
            )
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                fn = item.filename
                if fn in override:
                    dst.writestr(item, override[fn].encode("utf-8"))
                else:
                    dst.writestr(item, src.read(fn))
    _replace_with_retry(tmp, out_path)


def _replace_with_retry(src: str, dst: str, attempts: int = 5) -> None:
    """替换输出文件，遇到 Windows 偶发占用（杀软/索引/预览）重试。

    2026-09-28：实测同一命令连跑三个项目，前两个成功、第三个在 os.replace 报
    `WinError 5 拒绝访问`——刚写出的 6MB docx 被实时扫描短时占用。重试可消除这类假失败；
    真被 Word 打开的文件仍会失败（最后一次抛错，信息同前）。
    """
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.6)


# ---------------------------------------------------------------- T2 章节渲染

def _split_by_verify(text: str):
    """按句切分并把「含占位标记的句子」标出来：返回 [(片段, 是否红字), ...]。

    切分点＝句号/分号/中英文逗号（分隔符归属前一句）；只有整段含标记时才需要调用。
    逗号也作为边界，避免“已确认事实，……待进一步核实【待核实】”把整句都染红。
    """
    out = []
    for seg in re.split(r"(?<=[。；，,])", text):
        if not seg:
            continue
        out.append((seg, bool(VERIFY_MARK_RE.search(seg))))
    return out


def _body(doc, text, color=None, keep_with_next=False):
    """正文自然段：两端对齐、1.5 行距、首行缩进 2 字符（firstLineChars=200）。"""
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    pf = p.paragraph_format
    pf.line_spacing = 1.5
    pf.first_line_indent = Pt(24)
    pf.keep_with_next = keep_with_next
    ppr = p._p.get_or_add_pPr()
    ind = ppr.find(qn("w:ind"))
    if ind is not None:
        ind.set(qn("w:firstLineChars"), "200")
    if color is None and VERIFY_MARK_RE.search(text):
        for seg, is_mark in _split_by_verify(text):      # 句级红字（2026-10-16）
            _add_rich(p, seg, 12, RED_NOTE_COLOR if is_mark else None)
    else:
        _add_rich(p, text, 12, color)
    return p


_SUBSCRIPT_RE = re.compile(r"_\{([^{}]*)\}")


def _runs_with_subscript(p, text, size, bold, color=None):
    """段内 `_{...}` → Word 下标（2026-10-09 新增，供 5.3 指标符号段用）。

    例：`E_{jfgn}——单位建筑面积非供暖能耗，kgce/（m²·a）；` → E 正体 + jfgn 下标 + 破折号文本。
    只认带花括号的形式（`_{…}`），避免误伤正文里普通的英文下划线（如 chapter_md）。
    """
    pos = 0
    for m in _SUBSCRIPT_RE.finditer(text):
        if m.start() > pos:
            set_font(p.add_run(text[pos:m.start()]), size, bold, color)
        run = p.add_run(m.group(1))
        set_font(run, size, bold, color)
        run.font.subscript = True
        pos = m.end()
    if pos < len(text):
        set_font(p.add_run(text[pos:]), size, bold, color)


def _add_rich(p, text, size=12, color=None):
    """按 **…** 拆分内联加粗；段内 `_{...}` 转 Word 下标。"""
    for seg in re.split(r"(\*\*.+?\*\*)", text):
        if not seg:
            continue
        if seg.startswith("**") and seg.endswith("**") and len(seg) > 4:
            _runs_with_subscript(p, seg[2:-2], size, True, color)
        else:
            _runs_with_subscript(p, seg, size, False, color)


def _heading(doc, text, level):
    p = doc.add_paragraph(style=f"Heading {level}")
    if level == 1:
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        # 大章节另起一页（2026-09-29 用户定）：用**段落属性 pageBreakBefore**，
        # 不插手工分页符、不加空段落 → 不会产生空白页；目录/页码/页眉均不受影响。
        # 覆盖：第1~8章（H1）与附录总页「附录：」（见 _apx_h1）。
        p.paragraph_format.page_break_before = True
    set_font(p.add_run(text), {1: 15, 2: 14, 3: 12}[level], True)
    return p


def _apx_h1(doc, text):
    """附录总页标题：H1 样式但 12pt 不加粗左对齐（对齐终稿）。

    2026-09-29：`附录：` 总目录页也**另起一页**（用户定"附录算大章节"）。
    """
    p = doc.add_paragraph(style="Heading 1")
    set_font(p.add_run(text), 12, False)
    p.paragraph_format.page_break_before = True
    return p


def _plain_line(doc, text):
    """附录清单行：1.5 行距、无缩进、无对齐覆盖（对齐终稿）。"""
    p = doc.add_paragraph()
    p.paragraph_format.line_spacing = 1.5
    _add_rich(p, text, 12)
    return p


def _bullet(doc, text):
    """列表项：numId=1（Wingdings 圆点）+ 1.5 行距；缩进由编号定义提供。"""
    p = doc.add_paragraph()
    ppr = p._p.get_or_add_pPr()
    numpr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl"); ilvl.set(qn("w:val"), "0")
    numid = OxmlElement("w:numId"); numid.set(qn("w:val"), "1")
    numpr.append(ilvl)
    numpr.append(numid)
    ppr.append(numpr)
    p.paragraph_format.line_spacing = 1.5
    _add_rich(p, text, 12)
    return p


def _add_image_para(doc, path, width_cm=12.0):
    """图片独立段：居中、12cm 宽、无缩进（对齐规范；终稿缩进漂移不复制）。"""
    # 费用占比饼图收窄（2026-10-08 用户定）：`charts/cost_pie_*.png` 一律按 8.5cm 插入
    # （约半页宽）——原 12cm 会让一张饼图独占一行/一页、并把上一页的表格挤下去。
    # 其余图（流向图/柱状图/照片）维持 12cm 不变。
    if width_cm == 12.0 and "cost_pie_" in os.path.basename(str(path)):
        width_cm = 8.5
    # 竖向照片防独占整页（2026-10-29）：单图高度不得超过 11cm，
    # 否则两张竖构图（如院区平面图 + 主体建筑照片）无法同页，前页留下大片空白。
    try:
        from docx.image.image import Image as _DocxImage

        _im = _DocxImage.from_file(path)
        _h_cm = width_cm * _im.px_height / max(1, _im.px_width)
        if _im.px_height > _im.px_width and _h_cm > 10.0:
            width_cm = 10.0 * _im.px_width / max(1, _im.px_height)
    except Exception:
        pass
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pf = p.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.line_spacing = 1.5
    pf.keep_with_next = True  # 图片与紧随其后的图注保持同页（2026-10-29）
    r = p.add_run()
    r.add_picture(path, width=Cm(width_cm))
    return p


def _style_photo_paragraph(paragraph):
    """设备照片段落：居中、零段前后距、1.5 倍行距。"""
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pf = paragraph.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.line_spacing = 1.5


def _set_table_borders_none(table):
    """移除照片网格表格的全部可见边框。"""
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.first_child_found_in("w:tblBorders")
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        # OOXML requires tblBorders before shd/tblLayout/tblCellMar/tblLook.
        # python-docx writes tblLayout when autofit=False, so append at the end
        # would produce schema-invalid XML that Word may repair on open.
        following_tags = {
            qn("w:shd"),
            qn("w:tblLayout"),
            qn("w:tblCellMar"),
            qn("w:tblLook"),
            qn("w:tblCaption"),
            qn("w:tblDescription"),
        }
        for child in tbl_pr:
            if child.tag in following_tags:
                child.addprevious(borders)
                break
        else:
            tbl_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        tag = qn(f"w:{edge}")
        element = borders.find(tag)
        if element is None:
            element = OxmlElement(f"w:{edge}")
            borders.append(element)
        element.set(qn("w:val"), "nil")


def _prevent_table_row_split(row):
    tr_pr = row._tr.get_or_add_trPr()
    if tr_pr.find(qn("w:cantSplit")) is None:
        tr_pr.append(OxmlElement("w:cantSplit"))


def _add_photo_cell(cell, caption, srcs, project_dir):
    """无边框照片格：6.8cm 等比例图片 + 图注；缺图时写红色暂缺。"""
    paragraph = cell.paragraphs[0]
    inserted = False
    for src in srcs:
        path = os.path.join(project_dir, src)
        if not os.path.isfile(path):
            print(f"WARN: 图文件不存在: {path}")
            continue
        _style_photo_paragraph(paragraph)
        run = paragraph.add_run()
        run.add_picture(path, width=Cm(CHAPTER6_PHOTO_WIDTH_CM))
        inserted = True
        paragraph = cell.add_paragraph()

    if not srcs:
        print(f"WARN: 图清单缺少: {caption}")
    cap_para = paragraph
    cap_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap_para.paragraph_format.space_before = Pt(0)
    cap_para.paragraph_format.space_after = Pt(0)
    cap_para.paragraph_format.line_spacing = 1.5
    cap_run = cap_para.add_run(caption)
    cap_run.font.name = SONG
    cap_run.font.size = Pt(12)
    if not inserted:
        reason = "图片附件已登记，本地文件缺失" if srcs else "图片清单缺少"
        cap_run.text = f"{caption}（暂缺：{reason}）"
        cap_run.font.color.rgb = RED_NOTE_COLOR
    return inserted


def _chapter6_photo_block(lines, next_index, first_caption):
    """收集最多两条相邻的第六章照片图注，跳过二者之间的空行。"""
    captions = [first_caption]
    j = next_index
    while j < len(lines) and len(captions) < 2:
        candidate = lines[j].strip()
        if not candidate:
            j += 1
            continue
        if not CHAPTER6_PHOTO_CAPTION_RE.match(candidate):
            break
        captions.append(candidate)
        j += 1
    return captions, j


def _render_chapter6_photos(doc, captions, images, project_dir):
    """第六章照片排版：两张一行、6.8cm 等比例；末张单列时居中。"""
    if len(captions) == 1:
        caption = captions[0]
        srcs = images.get(caption) or []
        inserted = False
        for src in srcs:
            path = os.path.join(project_dir, src)
            if not os.path.isfile(path):
                print(f"WARN: 图文件不存在: {path}")
                continue
            _add_image_para(
                doc,
                path,
                width_cm=CHAPTER6_PHOTO_WIDTH_CM,
            )
            inserted = True
        if not srcs:
            print(f"WARN: 图清单缺少: {caption}")
        if inserted:
            _para(doc, caption, size=12, bold=False,
                  align=WD_ALIGN_PARAGRAPH.CENTER)
        else:
            reason = "图片附件已登记，本地文件缺失" if srcs else "图片清单缺少"
            _para(
                doc,
                f"{caption}（暂缺：{reason}）",
                size=12,
                color=RED_NOTE_COLOR,
                align=WD_ALIGN_PARAGRAPH.CENTER,
            )
        return inserted

    table = doc.add_table(rows=1, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_borders_none(table)
    _prevent_table_row_split(table.rows[0])
    for column in table.columns:
        column.width = Cm(CHAPTER6_PHOTO_COLUMN_WIDTH_CM)
    inserted_any = False
    for cell, caption in zip(table.rows[0].cells, captions):
        cell.width = Cm(CHAPTER6_PHOTO_COLUMN_WIDTH_CM)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        inserted_any = _add_photo_cell(
            cell, caption, images.get(caption) or [], project_dir
        ) or inserted_any
    return inserted_any


def _formula_para(doc, omml_xml):
    """公式段：居中、无缩进、间距 0/0、1.5 行距；内容为 OMML。"""
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pf = p.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.line_spacing = 1.5
    pf.keep_with_next = True
    p._p.append(parse_xml(omml_xml))
    return p


def _render_formula_line(doc, line, omml):
    """[FORMULAn] 占位行 → 前段 / 公式段 / 后段（对齐终稿三段式）。"""
    for k, seg in enumerate(re.split(r"\[FORMULA(\d+)\]", line)):
        if k % 2 == 0:
            if seg.strip():
                _body(doc, seg.strip())
        else:
            xml = omml.get(f"FORMULA{seg}")
            if not xml:
                raise RuntimeError(
                    f"公式库缺少 FORMULA{seg}（模板强依赖的 OMML 公式，缺失即阻断装配）"
                )
            _formula_para(doc, xml)


def _figure(doc, caption, images, project_dir, figure_issues=None):
    """图注行 → 先插可信图片；缺图时插入可见的红色“暂缺”说明。"""
    figure_issues = figure_issues or {}
    srcs = images.get(caption) or []
    inserted = False
    for src in srcs:
        path = os.path.join(project_dir, src)
        if not os.path.isfile(path):
            print(f"WARN: 图文件不存在: {path}")
            continue
        _add_image_para(doc, path)
        inserted = True

    if caption.startswith("图5.") and not inserted:
        issue = figure_issues.get(caption) or {}
        reason = _chapter5_visible_reason(issue)
        _para(
            doc,
            f"{caption}（暂缺：{reason}）",
            size=12,
            color=RED_NOTE_COLOR,
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
        return

    if not srcs:
        print(f"WARN: 图清单缺少: {caption}")
    _para(doc, caption, size=12, bold=False, align=WD_ALIGN_PARAGRAPH.CENTER)


def _load_omml():
    path = os.path.join(_ASSETS_DIR, "omml_formulas.json")
    if not os.path.exists(path):
        print(f"WARN: 公式库缺失: {path}")
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _load_images(project_dir):
    path = os.path.join(project_dir, "report_images.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = {}
    for e in data.get("images", []):
        cap = (e.get("caption") or "").strip()
        if cap and e.get("src"):
            out.setdefault(cap, []).append(e["src"])
    return out


def _validate_public_building_table_rows(rows) -> None:
    errors = []
    if len(rows) != 8:
        errors.append(f"应为 8 行，实际 {len(rows)} 行")
    if any(len(row) != 4 for row in rows):
        errors.append("每行必须为 4 列")
    if any(not all(str(cell).strip() for cell in row) for row in rows):
        errors.append("所有单元格必须非空，缺值写“—”")

    # Interleave the two label columns back into display order.
    ordered_labels = []
    for row in rows:
        if len(row) > 0:
            ordered_labels.append(str(row[0]).strip())
        if len(row) > 2:
            ordered_labels.append(str(row[2]).strip())
    errors.extend(
        PUBLIC_BUILDING_TABLE.missing_or_misordered_fields(ordered_labels)
    )
    if any(
        re.search(r"\{\{[^{}]+\}\}", str(cell))
        for row in rows
        for cell in row
    ):
        errors.append("含未解析模板占位符")
    if errors:
        raise ValueError(
            "公共建筑建筑信息统计表不符合固定 16 字段、4 列、8 行规则："
            + "；".join(dict.fromkeys(errors))
        )


def _render_md(doc, md_path, ctx, appendix=False):
    """行级 md 渲染器（内容层不变：只做元素映射，不做写作）。

    appendix=True 启用附录特例：'# 附录：' H1=12pt 不加粗左对齐；
    '附录N：…' 清单行=1.5 行距无缩进；'表N …' 行=居中加粗表题。
    """
    with open(md_path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    omml = ctx.get("omml") or {}
    images = ctx.get("images") or {}
    figure_issues = ctx.get("figure_issues") or {}
    project_dir = ctx["project_dir"]
    listing = False  # 附录总目录清单区（'附录：' 之后、首个 '## ' 之前）
    # 公共建筑族附录2 仅 3 列系数表，横向页会把表格拉宽 → 由 ctx 关闭横向（2026-10-29）
    apx2_landscape = ctx.get("apx2_landscape", True)
    in_apx2 = False  # 附录2 横向节区段（2026-09-28）
    current_appendix = 0
    appendix_table_counts = {}  # 各附录内已渲染表数；每个附录独立计数
    family_context = ctx.get("family_context")
    is_public_building_report = bool(
        getattr(family_context, "is_public_building", False)
    )
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line:
            continue
        if line == "<!-- pagebreak -->":
            _page_break(doc)
            continue
        if line.startswith("### "):
            _heading(doc, line[4:].strip(), 3)
        elif line.startswith("## "):
            listing = False
            head = line[3:].strip()
            appendix_heading = re.match(r"^附录\s*(\d+)\s*[:：]", head)
            if appendix and appendix_heading:
                current_appendix = int(appendix_heading.group(1))
            _apx_new_page = False      # 每个附录另起一页（2026-09-29 用户定）
            if appendix:
                if in_apx2 and not head.startswith(APX2_LANDSCAPE_HEADING):
                    _end_landscape_section(doc)   # 附录2 结束 → 切回纵向
                    in_apx2 = False
                elif (not in_apx2) and apx2_landscape and head.startswith(APX2_LANDSCAPE_HEADING):
                    _start_landscape_section(doc)  # 附录2 开始 → 切横向
                    in_apx2 = True
                else:
                    # 非分节切换的「附录N：」标题 → 另起一页。
                    # ⚠️ 附录2 走上面的 elif（已由分节符另起一页）→ **不重复设分页**，否则多一张空白页；
                    #    附录2 结束时把版面切回纵向的那条也同理（分节符本身即新页）。
                    _apx_new_page = bool(re.match(r"^附录\d+\s*[:：]", head))
            _h = _heading(doc, head, 2)
            if _apx_new_page:
                _h.paragraph_format.page_break_before = True
        elif line.startswith("# "):
            text = line[2:].strip()
            if appendix:
                _apx_h1(doc, text)
                listing = text.startswith("附录")
            else:
                _heading(doc, text, 1)
        elif line.startswith("- "):
            _bullet(doc, line[2:].strip())
        elif line.startswith("> "):
            _quoted = line[2:].strip()
            if RED_NOTE_RE.match(_quoted):
                _body(doc, _quoted, color=RED_NOTE_COLOR)
            else:
                _body(doc, _quoted)
        elif line.startswith("|"):
            rows = []
            while True:
                cells = [c.strip() for c in line.strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    rows.append(cells)
                if i >= len(lines):
                    break
                line = lines[i].strip()
                if not line.startswith("|"):
                    break
                i += 1
            if rows:
                # 建筑基本信息表（4 列键值对、无表头行）：首行不加粗、列等宽（2026-09-20）
                first_cell = rows[0][0].strip() if rows[0] else ""
                is_bldg = first_cell == "建筑物名称" or (
                    is_public_building_report and first_cell == "建筑名称"
                )
                is_pb_bldg = is_bldg and is_public_building_report
                if is_pb_bldg:
                    _validate_public_building_table_rows(rows)
                is_pb_metric_table = (
                    is_public_building_report
                    and len(rows) <= 14
                    and bool(rows[0])
                    and rows[0][0].strip() == "项目"
                    and any(
                        re.fullmatch(r"20\d{2}年", str(cell).strip())
                        for cell in rows[0][1:]
                    )
                )
                # 附录2 的逐月表（表头首列=月份）：行高收到 0.8cm，14 行 + 表题恰好一页（2026-09-28）
                _add_table(doc, rows, bold_first_row=not is_bldg,
                           equal_width_cm=3.66 if is_bldg else None,
                           row_height_cm=0.8 if (in_apx2 and bool(rows[0])
                                                 and rows[0][0].strip() == "月份") else 1.01,
                           keep_together=True if (is_pb_bldg or is_pb_metric_table) else None,
                           repeat_header=False if is_pb_bldg else True)
                # 表格下缘与后续正文、注释保留一个可读的短间距。
                gap = doc.add_paragraph()
                gap.paragraph_format.line_spacing = Pt(6)
                gap.paragraph_format.space_before = Pt(0)
                gap.paragraph_format.space_after = Pt(0)
        elif "[FORMULA" in line:
            _render_formula_line(doc, line, omml)
        elif line.startswith("**表") and line.endswith("**"):
            p_cap = _para(doc, line[2:-2].strip(), size=12, bold=True,
                          align=WD_ALIGN_PARAGRAPH.CENTER)
            p_cap.paragraph_format.keep_with_next = True
        elif re.match(r"^表\d+\s*[.\-–—]\s*\d+", line):
            # 裸表题（无 ** 包裹）：2026-09-20 新增，避免表题被当正文（两端对齐）导致 V3 P2
            p_cap = _para(doc, line, size=12, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER)
            p_cap.paragraph_format.keep_with_next = True
        elif appendix and (
            appendix_caption_title := _appendix_caption_title(line)
        ):
            table_number = appendix_table_counts.get(current_appendix, 0) + 1
            caption_line = f"表{table_number} {appendix_caption_title}"
            p_cap = _para(doc, caption_line, size=12, bold=True,
                          align=WD_ALIGN_PARAGRAPH.CENTER)
            p_cap.paragraph_format.keep_with_next = True
            # 附录1 内每张表、附录2 内除首张外的每张表继续执行原有分页规则。
            if current_appendix == 1 and table_number > 1:
                p_cap.paragraph_format.page_break_before = True
            elif current_appendix == 2 and in_apx2 and table_number > 1:
                _page_break(doc)
            appendix_table_counts[current_appendix] = table_number
        elif line.startswith("**") and line.endswith("**") and len(line) > 4:
            _para(doc, line[2:-2].strip(), size=12, bold=True,
                  align=WD_ALIGN_PARAGRAPH.CENTER)
        elif CHAPTER6_PHOTO_CAPTION_RE.match(line):
            captions, i = _chapter6_photo_block(lines, i, line)
            _render_chapter6_photos(doc, captions, images, project_dir)
        elif re.match(r"^图\d+\.\d+", line):
            _figure(doc, line, images, project_dir, figure_issues)
        elif appendix and listing:
            _plain_line(doc, line)
        else:
            if RED_NOTE_RE.match(line):
                _body(doc, line, color=RED_NOTE_COLOR)
            else:
                next_nonempty = ""
                for lookahead in lines[i:]:
                    if lookahead.strip():
                        next_nonempty = lookahead.strip()
                        break
                keep_with_next = (
                    line.endswith("按下式计算：")
                    or line.endswith("按下列公式计算：")
                    or line == "式中："
                    or (
                        "——" in line
                        and "——" in next_nonempty
                    )
                )
                _body(doc, line, keep_with_next=keep_with_next)


def _render_chapters(doc, project_dir, ctx):
    md_dir = os.path.join(project_dir, "chapter_md")
    if not os.path.isdir(md_dir):
        print(f"WARN: 无 chapter_md 目录: {md_dir}")
        return
    for name in CHAPTERS:
        path = None
        for cand in (f"{name}_import.md", f"{name}.md"):
            p = os.path.join(md_dir, cand)
            if os.path.exists(p):
                path = p
                break
        if path is None:
            print(f"WARN: 缺章节 md: {name}")
            continue
        _render_md(doc, path, ctx)


def _render_appendix(doc, project_dir, ctx):
    path = os.path.join(project_dir, "chapter_md", "appendix.md")
    if not os.path.exists(path):
        print(f"WARN: 缺附录 md: {path}")
        return
    _render_md(doc, path, ctx, appendix=True)


def _fill_missing_dict(target, source):
    """只补空值，不覆盖项目当前数据。"""
    if not isinstance(target, dict) or not isinstance(source, dict):
        return
    for key, value in source.items():
        if key not in target or target[key] in (None, "", [], {}):
            target[key] = value
        elif isinstance(target[key], dict) and isinstance(value, dict):
            _fill_missing_dict(target[key], value)


def _load_report_data(project_dir):
    """读取项目元数据；主数据被摘要覆盖时，从邻近备份补齐缺失字段。

    交付断言文件曾被误配到 data.json，导致完整项目数据被很小的检查摘要覆盖。
    装配器不应因此输出“××单位”和空白机构信息表，也不能擅自改写 data.json。
    这里以当前文件为主，按修改时间从新到旧，仅用 data.json.bak-* 补空字段。
    """
    data_path = os.path.join(project_dir, "data.json")
    with open(data_path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"data.json 顶层必须是对象: {data_path}")

    candidates = sorted(
        (
            path for path in glob.glob(os.path.join(project_dir, "data.json.bak-*"))
            if os.path.isfile(path)
        ),
        key=os.path.getmtime,
        reverse=True,
    )
    for candidate in candidates:
        try:
            with open(candidate, encoding="utf-8") as f:
                backup = json.load(f)
        except (OSError, ValueError) as exc:
            print(f"WARN: 跳过不可读数据备份 {candidate}: {exc}")
            continue
        _fill_missing_dict(data, backup)

    base = data.setdefault("base", {})
    if not isinstance(base, dict):
        base = {}
        data["base"] = base
    unit = (
        str(base.get("unit_name") or "").strip()
        or str(base.get("entrust_unit") or "").strip()
        or os.path.basename(os.path.normpath(project_dir))
    )
    base["unit_name"] = unit
    if not base.get("audit_org_name") and base.get("auditor"):
        base["audit_org_name"] = base["auditor"]
    return data


def resolve_project_family(project_dir):
    data = _load_report_data(project_dir)
    try:
        return resolve_report_family(data.get("base") or {})
    except ReportFamilyUnsupported as exc:
        raise ReportFamilyContractError(str(exc)) from exc


def _chapter_path(project_dir, number):
    md_dir = os.path.join(project_dir, "chapter_md")
    for name in (f"ch{number}_import.md", f"ch{number}.md"):
        path = os.path.join(md_dir, name)
        if os.path.isfile(path):
            return path
    return ""


def validate_family_inputs(project_dir, family_context):
    """校验报告族的强制输入；附录名称只按地区标准包执行。"""
    if not family_context.is_public_building:
        return

    missing = [
        f"ch{number}.md"
        for number in range(1, 9)
        if not _chapter_path(project_dir, number)
    ]
    if missing:
        raise ReportFamilyContractError(
            f"{family_context.label}报告缺少章节：" + "、".join(missing)
        )

    if not family_context.is_zhejiang_public_building:
        return

    appendix = os.path.join(project_dir, "chapter_md", "appendix.md")
    if not os.path.isfile(appendix):
        raise ReportFamilyContractError(
            "浙江公共建筑报告缺少附录：chapter_md/appendix.md"
        )
    with open(appendix, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    compact = re.sub(r"\s+", "", text)
    required_appendices = {
        "附录1": r"附录1[：:]?建筑能耗数据信息表",
        "附录2": r"附录2[：:]?各种能源折标准煤参考系数",
    }
    missing_appendices = [
        label
        for label, pattern in required_appendices.items()
        if not re.search(pattern, compact)
    ]
    if missing_appendices:
        raise ReportFamilyContractError(
            "浙江公共建筑报告附录名称必须为「附录1：建筑能耗数据信息表」、"
            "「附录2：各种能源折标准煤参考系数」；缺失或命名不符："
            + "、".join(missing_appendices)
        )
    if "附录3" in compact:
        raise ReportFamilyContractError(
            "浙江公共建筑报告只允许附录1、附录2，不得出现附录3"
        )


def validate_reporting_period_tables(project_dir, data):
    """不完整年度只能出现在正文说明中，不得进入任何报告表格。"""
    incomplete_years = set(REPORTING_PERIODS.incomplete_report_years(data))
    if not incomplete_years:
        return

    violations = []
    report_paths = [
        _chapter_path(project_dir, number)
        for number in range(1, 9)
    ]
    report_paths.append(
        os.path.join(project_dir, "chapter_md", "appendix.md")
    )
    for path in (item for item in report_paths if os.path.isfile(item)):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line_no, line in enumerate(fh, 1):
                stripped = line.strip()
                table_text = stripped.lstrip("*").strip()
                is_table_content = stripped.startswith("|")
                is_table_title = bool(re.match(r"^(?:附?表\d)", table_text))
                if not (is_table_content or is_table_title):
                    continue
                for year in sorted(incomplete_years):
                    if re.search(rf"(?<!\d){year}\s*年", stripped):
                        violations.append(
                            f"{os.path.basename(path)}:{line_no} "
                            f"含不完整年度{year}年"
                        )

    if violations:
        raise ReportFamilyContractError(
            "不完整年度数据不得出现在表格中；请在正文保留说明并从年度表、"
            "指标表及逐月附表中移除："
            + "；".join(violations[:8])
        )
    return


def _info_rows(base, data):
    institution = [
        ["机构名称", base.get("audit_org_name") or ""],
        ["地址", base.get("audit_org_address") or ""],
        ["负责人", base.get("audit_org_contact") or ""],
        ["联系方式", base.get("audit_org_phone") or ""],
    ]
    team_rows = [
        [m.get("role", ""), m.get("name", ""), m.get("education", ""),
         m.get("certification", ""), m.get("major", "")]
        for m in data.get("audit_team", [])
    ]
    coop_rows = [
        [c.get("role", ""), c.get("dept", ""), c.get("name", ""),
         c.get("gender", ""), c.get("position", "")]
        for c in data.get("cooperation", [])
    ]
    team = [["组内职务", "姓名", "学历", "所获资质", "专业"]] + (team_rows or [["【待补充数据】"] * 5])
    coop = [["组内职务", "部门", "姓名", "性别", "职务"]] + (coop_rows or [["【待补充数据】"] * 5])
    return institution, team, coop


def build(project_dir, out_path=None, figure_policy="placeholder"):
    data = _load_report_data(project_dir)
    family_context = resolve_project_family(project_dir)
    validate_family_inputs(project_dir, family_context)
    if getattr(family_context, "is_public_building", False):
        validate_reporting_period_tables(project_dir, data)
    strict = figure_policy == "strict"
    figure_validation = _validate_chapter5_figures(project_dir, strict=False)
    issue_payload = {
        "policy": figure_policy,
        "batch_id": (
            figure_validation["manifest"].get("batch_id")
            if isinstance(figure_validation.get("manifest"), dict)
            else ""
        ),
        "issues": figure_validation["issues"],
    }
    try:
        _atomic_write_json(
            os.path.join(project_dir, CHAPTER5_FIGURE_ISSUES),
            issue_payload,
        )
    except OSError as exc:
        print(f"WARN: 无法写入第5章图表问题清单: {exc}")
    if strict and figure_validation["issues"]:
        detail = "；".join(
            issue["reason"] for issue in figure_validation["issues"][:5]
        )
        raise FigureBindingError(detail)
    base = data.get("base", {})
    unit = base.get("unit_name") or os.path.basename(os.path.normpath(project_dir))
    org = base.get("audit_org_name") or base.get("auditor") or ""
    date_text = _resolve_cover_date(base)

    if not out_path:
        out_path = os.path.join(project_dir, "output", "_script_build",
                                f"{unit}能源审计报告.docx")

    doc = Document()
    _setup_page(doc)
    _setup_styles(doc)
    _setup_bullet_numbering(doc)
    _set_update_fields(doc)
    _build_cover(doc, unit, org, date_text)
    _build_info_page(doc, *_info_rows(base, data))
    _build_toc_page(doc)
    doc.add_section(WD_SECTION.NEW_PAGE)  # 2026-09-22：前置节（封面/信息表/目录）｜正文节（1~8章+附录）
    _setup_page(doc)  # 幂等：分节后两节统一页面参数
    images = _load_images(project_dir)
    for caption in list(images):
        if caption.startswith("图5."):
            del images[caption]
    images.update(figure_validation["safe_images"])
    figure_issues = {}
    for issue in figure_validation["issues"]:
        caption = str(issue.get("caption") or "").strip()
        if caption:
            figure_issues[caption] = issue
    ctx = {
        "project_dir": project_dir,
        "family_context": family_context,
        "omml": _load_omml(),
        "images": images,
        "figure_issues": figure_issues,
        # 公共建筑族附录2 为 3 列系数表，保持纵向；其他族沿用 7 列宽表横向
        "apx2_landscape": not getattr(family_context, "is_public_building", False),
    }
    _render_chapters(doc, project_dir, ctx)
    _render_appendix(doc, project_dir, ctx)
    _set_pg_num_start(doc)   # 正文节页码从 1 重起
    _ensure_hf_parts(doc)    # 分节后创建：前置节仅页眉、正文节页眉+页脚
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    doc.save(out_path)
    _inject_header_footer(out_path, unit)
    return out_path, doc


def main(argv=None):
    # Windows 终端常为 GBK；图注含 m³ 等字符时不能让编码异常改变退出码。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(
        description="能源审计报告装配器（T1~T4：封面+信息表+目录+第1~8章+附录+页眉水印页脚）")
    ap.add_argument("--project-dir", required=True, help="项目目录（含 data.json / chapter_md/）")
    ap.add_argument("--out", help="输出 docx 路径（默认 output/_script_build/）")
    ap.add_argument(
        "--figure-policy",
        choices=("placeholder", "strict"),
        default="placeholder",
        help="缺图策略：placeholder=可见暂缺并继续，strict=阻断装配",
    )
    a = ap.parse_args(argv)
    try:
        out, doc = build(a.project_dir, a.out, a.figure_policy)
    except ReportFamilyContractError as exc:
        print(f"[错误] 报告族输入校验失败：{exc}")
        return 3
    except FigureBindingError as exc:
        print(f"[错误] 第5章图表强绑定校验失败：{exc}")
        return 2
    om = len(doc.element.body.findall(".//" + qn("m:oMath")))
    print(f"OK -> {out} | paras={len(doc.paragraphs)} tables={len(doc.tables)} oMath={om}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
