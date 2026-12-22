"""chapter5_agent 5.3 确定性模板生成集成测试（不依赖 PG/Qdrant）。"""
import pytest

from tools.energy_audit import chapter5_53_templates as ch
from tools.energy_audit import indicators as ind
from tools.energy_audit.chapter5_agent import generate_chapter5_md


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    monkeypatch.setattr(ind, "audit_db_benchmark", lambda *a, **k: None)
    monkeypatch.setattr(ind, "lookup_coefficient_from_db", lambda *a, **k: None)


def _config(cat, **extra):
    cfg = {
        "unit_name": "测试单位",
        "building_area": 1000,
        "people_count": 234,
        "beds_count": 0,
        "institution_category": cat,
        "people_by_year": {"2022": 228, "2023": 229, "2024": 234},
        "chart_dir": ".",
        "chapter5_manifest_path": "nonexistent.json",
        "heating_area": 800,
    }
    cfg.update(extra)
    return cfg


def _generate(cat, **extra):
    years = ["2022", "2023", "2024"]
    data = {
        "energy_data": {
            y: {
                "electricity": {"total": 1200},
                "water": {"total": 240},
                "natural_gas": {"total": 100},
                "heat": {"total": 120},
            }
            for y in years
        },
        "cost_data": {
            y: {"electricity": {"total": 100}, "water": {"total": 10}}
            for y in years
        },
    }
    return generate_chapter5_md(data, _config(cat, **extra), {"figures": []})


def _section(md, sec):
    start = md.index(f"### {sec} ")
    tail = md[start:]
    next_idx = len(tail)
    for marker in ("### 5.3.", "## 5.4"):
        i = tail.find(marker, 5)
        if i >= 0:
            next_idx = min(next_idx, i)
    return tail[:next_idx]


def test_government_generation_outputs_locked_templates_and_conclusions():
    md = _generate("党政机关")
    s1 = _section(md, "5.3.1")
    assert "党政机关单位建筑面积非供暖能耗：在统计报告期内，党政机关日常办公过程中" in s1
    assert s1.count("[FORMULA1]") == 1 and "式中：" in s1
    for var in ("E_{jfgn}——", "E——", "E_{gn}——", "E_{jt}——", "M——"):
        assert var in s1
    assert ch.special_energy_note(ch.resolve_profile("government")) in s1
    assert "分别为0.49kgce/（m²·a）" in s1
    assert "均低于《党政机关能源消耗定额标准》（DB37/T 2672-2019）" in s1

    s2 = _section(md, "5.3.2")
    assert s2.count("[FORMULA2]") == 1
    assert ch.MEDICAL_ELECTRICITY_NOTE not in s2
    assert "均低于《党政机关能源消耗定额标准》" in s2

    s3 = _section(md, "5.3.3")
    assert s3.count("[FORMULA3]") == 1
    assert "党政机关用能人数包括在岗在编的人员、各类编外工作人员。" in s3
    assert "用能人数分别为228 人、229 人、234 人。" in s3
    assert "人均综合能耗分别为20.12kgce/（p·a）、20.03kgce/（p·a）、19.61kgce/（p·a）" in s3

    s4 = _section(md, "5.3.4")
    assert s4.startswith("### 5.3.4 人均机关取水量")
    assert s4.count("[FORMULA4]") == 1
    assert ch.SERVICE_WATER_NOTE not in s4
    assert "均低于《山东省教育、卫生等服务业用水定额》（DB37/T 4452-2021）中先进值" in s4

    s5 = _section(md, "5.3.5")
    assert s5.startswith("### 5.3.5 单位采暖建筑面积供暖能耗")
    assert s5.count("[FORMULA5]") == 1
    for var in ("E_{jngn}——", "E_{gn}——", "M_{gn}——"):
        assert var in s5
    assert "单位采暖建筑面积供暖能耗分别为" in s5


def test_service_uses_agency_water_formula_and_service_note():
    s4 = _section(_generate("政务服务中心"), "5.3.4")
    assert s4.startswith("### 5.3.4 人均机关取水量")
    assert "[FORMULA4]" in s4 and "[FORMULA15]" not in s4
    assert ch.SERVICE_WATER_NOTE in s4
    assert "单位建筑面积年取水量" not in s4
    assert "均低于《山东省教育、卫生等服务业用水定额》" in s4


def test_venue_uses_area_water_formula_without_agency_note():
    s4 = _section(_generate("场馆机构"), "5.3.4")
    assert s4.startswith("### 5.3.4 单位建筑面积年取水量")
    assert "[FORMULA15]" in s4 and "[FORMULA4]" not in s4
    assert ch.SERVICE_WATER_NOTE not in s4
    assert "分别为240L/（m²·a）" in s4
    assert s4.rstrip().endswith("暂无定额标准可对标。")


def test_medical_electricity_and_water_notes_templates_and_table_order():
    s2 = _section(_generate("医疗机构", beds_count=100), "5.3.2")
    assert ch.MEDICAL_ELECTRICITY_NOTE in s2

    md = _generate("医疗机构", beds_count=100)
    s3 = _section(md, "5.3.3")
    assert "医疗机构用能人数包括在岗在编的人员、各类编外工作人员、门诊人数、床位数。" in s3
    assert "平均用能人数分别为228 人、229 人、234 人。" in s3

    s4 = _section(md, "5.3.4")
    assert s4.startswith("### 5.3.4 单位开放床日用水量")
    assert s4.count("[FORMULA6]") == 1
    assert ch.MEDICAL_WATER_NOTE in s4
    assert "| 年用水总量（m³） |" in s4
    assert "| 全年实际开放床日数（床·日） | 36500 |" in s4
    assert s4.index("定额标准先进值（L/（床·日））") < s4.index("定额标准通用值（L/（床·日））")
    assert "分别为6.58L/（床·日）" in s4
    assert "均低于《山东省教育、卫生等服务业用水定额》（DB37/T 4452-2021）中先进值" in s4


def test_medical_without_beds_keeps_template_and_pending_sentence():
    s4 = _section(_generate("医疗机构", beds_count=0), "5.3.4")
    assert s4.startswith("### 5.3.4 单位开放床日用水量")
    assert "医疗机构单位开放床日用水量：在统计报告期内" in s4
    assert "[FORMULA6]" in s4 and "式中：" in s4
    assert ch.MEDICAL_WATER_NOTE in s4
    assert "床位数【待补充】：采集侧无床位数数据，暂无法计算单位开放床日用水量。" in s4
    assert "| 全年实际开放床日数（床·日） |" not in s4


def test_education_higher_uses_nu_then_vu():
    s4 = _section(_generate("教育机构", unit_func="E", children_func="A"), "5.3.4")
    assert s4.startswith("### 5.3.4 标准人数年均取水量")
    assert "[FORMULA11]" in s4 and "[FORMULA12]" in s4
    assert s4.index("[FORMULA11]") < s4.index("[FORMULA12]")
    assert "[FORMULA13]" not in s4 and "[FORMULA14]" not in s4
    for var in ("N_{u}——高等院校标准人数", "N_{u1}——全日制统招生人数",
                "N_{u2}——留学生人数", "N_{u3}——教职工人数"):
        assert var in s4


def test_education_other_uses_ns_then_vs():
    s4 = _section(_generate("教育机构", unit_func="E", children_func="C"), "5.3.4")
    assert s4.startswith("### 5.3.4 标准人数年均取水量")
    assert "[FORMULA13]" in s4 and "[FORMULA14]" in s4
    assert s4.index("[FORMULA13]") < s4.index("[FORMULA14]")
    assert "[FORMULA11]" not in s4 and "[FORMULA12]" not in s4
    for var in ("N_{s}——中等教育、初等教育或学前教育学校标准人数",
                "N_{s1}——非住宿生人数", "N_{s2}——住宿生人数", "N_{s3}——教职工人数"):
        assert var in s4


def test_education_specific_type_alone_selects_higher_template():
    s4 = _section(_generate("教育机构", specific_type="普通高等专科学校"), "5.3.4")
    assert "[FORMULA11]" in s4 and "[FORMULA12]" in s4


def test_same_yearly_people_uses_jun_sentence():
    s3 = _section(_generate("党政机关", people_by_year={"2022": 234, "2023": 234, "2024": 234}), "5.3.3")
    assert "用能人数均为 234 人。" in s3
    assert "分别为234 人" not in s3
