# 5.3 严格模板合同阻断级校验测试：真实生成器 -> 装配器渲染 -> ea_docx_asserts 断言。
import importlib.util
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from docx import Document

ROOT = Path(__file__).resolve().parents[5]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPTS = Path(__file__).resolve().parents[1]
ASSETS = SCRIPTS.parent / "assets"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILDER = _load(SCRIPTS / "build_energy_audit_docx.py", "ea_builder_ch5_53_gate_test")
ASSERTS = _load(SCRIPTS / "ea_docx_asserts.py", "ea_asserts_ch5_53_gate_test")

from tools.energy_audit import chapter5_53_templates as contracts
from tools.energy_audit import indicators as ind
from tools.energy_audit.chapter5_agent import generate_chapter5_md

OMML = json.loads((ASSETS / "omml_formulas.json").read_text(encoding="utf-8"))
YEARS = ["2022", "2023", "2024"]
DEFAULT_PEOPLE = {"2022": 228, "2023": 229, "2024": 234}


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    monkeypatch.setattr(ind, "audit_db_benchmark", lambda *a, **k: None)
    monkeypatch.setattr(ind, "lookup_coefficient_from_db", lambda *a, **k: None)


def _render_markdown(md):
    doc = Document()
    lines = md.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        if line.startswith("### "):
            BUILDER._heading(doc, line[4:].strip(), 3)
        elif line.startswith("## "):
            BUILDER._heading(doc, line[3:].strip(), 2)
        elif line.startswith("# "):
            BUILDER._heading(doc, line[2:].strip(), 1)
        elif line.startswith("|"):
            rows = []
            while i < len(lines):
                cur = lines[i].strip()
                if not cur.startswith("|"):
                    break
                cells = [c.strip() for c in cur.strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            if rows:
                BUILDER._add_table(doc, rows, bold_first_row=True)
            continue
        elif "[FORMULA" in line:
            BUILDER._render_formula_line(doc, line, OMML)
        elif line.startswith("**表") and line.endswith("**") or line.startswith("**") and line.endswith("**") and len(line) > 4:
            BUILDER._para(doc, line[2:-2].strip(), size=12, bold=True)
        else:
            BUILDER._body(doc, line)
        i += 1
    return doc


def _make_report(category, people_by_year=None, **extra):
    if people_by_year is None:
        people_by_year = dict(DEFAULT_PEOPLE)
    data = {
        "energy_data": {
            y: {
                "electricity": {"total": 1200},
                "water": {"total": 240},
                "natural_gas": {"total": 100},
                "heat": {"total": 120},
            }
            for y in YEARS
        },
        "cost_data": {
            y: {"electricity": {"total": 100}, "water": {"total": 10}}
            for y in YEARS
        },
    }
    cfg = {
        "unit_name": "测试单位",
        "building_area": 1000,
        "people_count": (
            sum(people_by_year.values()) / len(people_by_year)
            if people_by_year else 0
        ),
        "beds_count": 0,
        "institution_category": category,
        "people_by_year": dict(people_by_year),
        "chart_dir": ".",
        "chapter5_manifest_path": "nonexistent.json",
        "heating_area": 800,
    }
    cfg.update(extra)
    md = generate_chapter5_md(data, cfg, {"figures": []})
    doc = _render_markdown(md)
    base = {
        "institution_category": category,
        "unit_name": "测试单位",
        "unit_short": "测试单位",
        "unit_func": cfg.get("unit_func", ""),
        "children_func": cfg.get("children_func", ""),
        "specific_type": cfg.get("specific_type", ""),
    }
    project_data = {
        "base": base,
        "energy_yearly": [
            {"year": int(y), "people_count": v}
            for y, v in people_by_year.items()
        ],
    }
    return doc, project_data


def _xml_and_headings(doc):
    buf = io.BytesIO()
    doc.save(buf)
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as z:
        xml = z.read("word/document.xml").decode("utf-8")
        hids = ASSERTS._heading_style_ids(z)
    return xml, hids


def _replace_once(xml, old, new):
    assert old in xml, f"测试锚点不存在: {old[:48]}"
    return xml.replace(old, new, 1)


def _p_xml(text):
    return (
        '<w:p><w:r><w:t xml:space="preserve">'
        + escape(text)
        + "</w:t></w:r></w:p>"
    )


def _insert_paragraph_after(xml, anchor, text):
    pos = xml.index(anchor)
    end = xml.index("</w:p>", pos) + len("</w:p>")
    return xml[:end] + _p_xml(text) + xml[end:]


def _insert_paragraph_before(xml, anchor, text):
    pos = xml.index(anchor)
    start = xml.rfind("<w:p>", 0, pos)
    assert start >= 0, f"未找到锚点所在段落: {anchor[:40]}"
    return xml[:start] + _p_xml(text) + xml[start:]


def _gate(xml, project_data, headings):
    return ASSERTS.ch5_53_template_ok(xml, project_data, headings)


CANONICAL_CASES = [
    ("党政机关", {}),
    ("政务服务中心", {}),
    ("场馆机构", {}),
    ("医疗机构", {"beds_count": 100}),
    ("教育机构", {"unit_func": "E", "children_func": "A"}),
    ("教育机构", {"unit_func": "E", "children_func": "C"}),
]


@pytest.mark.parametrize("category,extra", CANONICAL_CASES)
def test_generated_docx_passes_strict_gate_and_legacy_5_3_checks(category, extra):
    doc, project_data = _make_report(category, **extra)
    xml, hids = _xml_and_headings(doc)

    ok, why = _gate(xml, project_data, hids)
    assert ok, why

    legacy_checks = (
        ("ch5_531_leadin_ok", (xml,)),
        ("ch5_std_symbol_ok", (xml, hids)),
        ("ch5_53_conclusion_ok", (xml, hids)),
        ("ch5_532_note_ok", (xml, hids)),
        ("ch5_53_removal_ok", (xml, hids)),
        ("ch5_533_people_ok", (xml, hids)),
        ("ch5_534_water_ok", (xml, hids)),
    )
    for name, args in legacy_checks:
        legacy_ok, legacy_why = getattr(ASSERTS, name)(*args)
        assert legacy_ok, f"{name}: {legacy_why}"


DEGRADED_CASES = [
    ("medical_missing_beds", "医疗机构", DEFAULT_PEOPLE, {"beds_count": 0}),
    ("medical_missing_people", "医疗机构", {}, {"beds_count": 100}),
    ("government_missing_people", "党政机关", {}, {}),
]


@pytest.mark.parametrize("label,category,people,extra", DEGRADED_CASES)
def test_deterministic_pending_placeholder_is_not_false_blocked(label, category, people, extra):
    doc, project_data = _make_report(category, people_by_year=people, **extra)
    xml, hids = _xml_and_headings(doc)

    ok, why = _gate(xml, project_data, hids)
    assert ok, f"{label}: {why}"

    for name, args in (
        ("ch5_53_conclusion_ok", (xml, hids)),
        ("ch5_533_people_ok", (xml, hids)),
        ("ch5_534_water_ok", (xml, hids)),
    ):
        legacy_ok, legacy_why = getattr(ASSERTS, name)(*args)
        assert legacy_ok, f"{label} {name}: {legacy_why}"


def test_definition_rewrite_is_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)
    assert _gate(xml, project_data, hids)[0] is True

    tampered = _replace_once(
        xml,
        "在统计报告期内，党政机关日常办公过程中",
        "在运行过程中，党政机关日常办公过程中",
    )
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.1 定义段被改写或缺失" in why


def test_missing_omml_formula_is_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = re.sub(r"<m:oMath[ >].*?</m:oMath>", "", xml, count=1, flags=re.DOTALL)
    assert tampered != xml
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.1 公式 OMML 不符" in why
    assert "无 OMML 公式" in why


def test_wrong_formula_object_is_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = re.sub(
        r"<m:oMath[ >].*?</m:oMath>",
        lambda _m: OMML["FORMULA2"],
        xml,
        count=1,
        flags=re.DOTALL,
    )
    assert tampered != xml
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.1 公式 OMML 不符" in why
    assert "Ejd=EDM" in why


def test_variable_explanation_rewrite_is_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = _replace_once(
        xml,
        "——单位建筑面积非供暖能耗，单位为千克标准煤每平方米年",
        "——单位面积能耗，单位为千克标准煤每平方米年",
    )
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.1 变量说明第 1 项不符" in why


def test_variable_order_change_is_blocked():
    doc, project_data = _make_report("党政机关")
    first = next(p for p in doc.paragraphs if p.text.startswith("Ejfgn——"))
    second = next(p for p in doc.paragraphs if p.text.startswith("E——综合能耗"))
    first._p.addprevious(second._p)

    xml, hids = _xml_and_headings(doc)
    ok, why = _gate(xml, project_data, hids)
    assert not ok
    assert "5.3.1 变量说明第 1 项不符" in why


def test_conclusion_tamper_and_verdict_are_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = _replace_once(
        xml,
        "均低于《党政机关能源消耗定额标准》",
        "存在较大节能空间，均低于《党政机关能源消耗定额标准》",
    )
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.1 表后结论句与模板/表内值不一致" in why


def test_old_formula_symbol_is_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = _insert_paragraph_after(
        xml,
        "特定功能的用能不计入党政机关非供暖能耗",
        "Ejrcn——旧符号",
    )
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "出现旧公式符号 Ejrcn" in why


def test_non_medical_medical_electricity_note_is_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = _insert_paragraph_before(
        xml,
        "常规用能系统单位建筑面积电耗指标如表5.3所示",
        contracts.MEDICAL_ELECTRICITY_NOTE,
    )
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.2 非医疗机构误用医疗标准注" in why


def test_non_service_water_note_is_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = _insert_paragraph_before(
        xml,
        "人均机关取水量指标如表5.5所示",
        contracts.SERVICE_WATER_NOTE,
    )
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.4 非政务服务中心误用政务取水说明" in why


def test_non_medical_water_note_is_blocked():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = _insert_paragraph_before(
        xml,
        "人均机关取水量指标如表5.5所示",
        contracts.MEDICAL_WATER_NOTE,
    )
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.4 非医疗机构误用医疗取水说明" in why


def test_medical_report_missing_medical_note_is_blocked():
    doc, project_data = _make_report("医疗机构", beds_count=100)
    xml, hids = _xml_and_headings(doc)

    tampered = _replace_once(xml, contracts.MEDICAL_ELECTRICITY_NOTE, "")
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.2 医疗标准注缺失或被改写" in why


def test_annual_people_sentence_cannot_collapse_to_latest_year():
    doc, project_data = _make_report("党政机关")
    xml, hids = _xml_and_headings(doc)

    tampered = _replace_once(
        xml,
        "经统计，测试单位2022年-2024年用能人数分别为228 人、229 人、234 人。",
        "经统计，测试单位2022年-2024年用能人数均为 234 人。",
    )
    ok, why = _gate(tampered, project_data, hids)
    assert not ok
    assert "5.3.3 年度用能人数说明不符" in why


def test_strict_template_gate_is_blocking_and_family_scoped():
    assert "ch5_53_template" not in ASSERTS.P1_NONBLOCKING
    for name in (
        "ch5_531_leadin",
        "ch5_std_symbol",
        "ch5_53_conclusion",
        "ch5_532_note",
        "ch5_53_removal",
        "ch5_533_people",
        "ch5_534_water",
    ):
        assert name not in ASSERTS.P1_NONBLOCKING
    assert "ch5_53_template" in ASSERTS.PUBLIC_BUILDING_SKIP
    assert "ch5_53_template" in ASSERTS.ZHEJIANG_PUBLIC_INSTITUTION_SKIP


def test_builder_missing_formula_raises_instead_of_warn():
    doc = Document()
    with pytest.raises(RuntimeError, match="FORMULA99"):
        BUILDER._render_formula_line(doc, "[FORMULA99]", {})
