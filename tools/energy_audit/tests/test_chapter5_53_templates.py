"""5.3 模板合同（生成器与阻断断言共用）的纯规则测试。"""
import json
from pathlib import Path

from tools.energy_audit import chapter5_53_templates as ch


ROOT = Path(__file__).resolve().parents[3]
FORMULAS = ROOT / "skills" / "energy-audit" / "energy-audit-report" / "assets" / "omml_formulas.json"


def test_profile_mapping_by_institution_type():
    gov = ch.resolve_profile("", institution_category="党政机关")
    svc = ch.resolve_profile("", institution_category="政务服务中心")
    venue = ch.resolve_profile("", institution_category="场馆机构")
    med = ch.resolve_profile("", institution_category="医疗机构")
    assert (gov.org_type, gov.water_kind) == ("党政机关", "agency")
    assert (svc.org_type, svc.water_kind) == ("政务服务中心", "agency")
    assert (venue.org_type, venue.water_kind) == ("场馆机构", "venue")
    assert (med.org_type, med.water_kind) == ("医疗机构", "medical")


def test_education_splits_higher_and_other_by_dict_code_or_specific_type():
    higher = ch.resolve_profile("", institution_category="教育", unit_func="E", children_func="A")
    college = ch.resolve_profile("", institution_category="教育", unit_func="E", children_func="B")
    primary = ch.resolve_profile("", institution_category="教育", unit_func="E", children_func="F")
    kindergarten = ch.resolve_profile("", institution_category="教育", unit_func="E", children_func="G")
    by_text = ch.resolve_profile("", institution_category="教育", specific_type="某某职业学院")
    assert higher.water_kind == "education_higher"
    assert college.water_kind == "education_higher"
    assert primary.water_kind == "education_other"
    assert kindergarten.water_kind == "education_other"
    assert by_text.water_kind == "education_higher"


def _profile_for_water_kind(kind):
    if kind == "medical":
        return ch.resolve_profile("medical")
    if kind == "venue":
        return ch.resolve_profile("venue")
    if kind == "education_higher":
        return ch.resolve_profile("education", unit_func="E", children_func="A")
    if kind == "education_other":
        return ch.resolve_profile("education", unit_func="E", children_func="F")
    return ch.resolve_profile("service")


def test_water_templates_use_expected_formula_keys_and_titles():
    expected = {
        "medical": (("FORMULA6",), "单位开放床日用水量"),
        "venue": (("FORMULA15",), "单位建筑面积年取水量"),
        "education_higher": (("FORMULA11", "FORMULA12"), "标准人数年均取水量"),
        "education_other": (("FORMULA13", "FORMULA14"), "标准人数年均取水量"),
        "agency": (("FORMULA4",), "人均机关取水量"),
    }
    for kind, (keys, title) in expected.items():
        tpl = ch.water_template(_profile_for_water_kind(kind))
        assert tpl.formula_keys == keys
        assert tpl.title == title
        block = ch.render_template_block(tpl)
        for key in keys:
            assert f"[{key}]" in block
        assert "式中：" in block
        assert "单位为" in block


def test_all_5_3_templates_render_definition_formula_variables():
    profile = ch.resolve_profile("", institution_category="党政机关")
    for tpl in (
        ch.non_heating_template(profile),
        ch.electricity_template(profile),
        ch.per_capita_template(profile),
        ch.water_template(profile),
        ch.heating_template(profile),
    ):
        assert "统计报告期内" in tpl.definition
        assert tpl.definition.endswith("计算公式如下：")
        block = ch.render_template_block(tpl)
        for key in tpl.formula_keys:
            assert f"[{key}]" in block
        for var in tpl.variables:
            assert ch.plain_template_text(var) in ch.plain_template_text(block)


def test_formula_assets_match_shared_signatures_including_new_water_formulas():
    data = json.loads(FORMULAS.read_text(encoding="utf-8"))
    for key, expected in ch.FORMULA_SIGNATURES.items():
        assert key in data, f"missing {key}"
        assert ch.omml_signature(data[key]) == expected


def test_annual_people_sentence_uses_each_year_and_medical_average_label():
    med = ch.resolve_profile("medical")
    gov = ch.resolve_profile("government")
    differing = ch.annual_people_sentence(
        "测试单位", ["2022", "2023", "2024"], [228, 229, 234], gov
    )
    assert differing == "经统计，测试单位2022年-2024年用能人数分别为228 人、229 人、234 人。"
    same = ch.annual_people_sentence(
        "测试单位", ["2022", "2023", "2024"], [234, 234, 234], med
    )
    assert same == "经统计，测试单位2022年-2024年平均用能人数均为 234 人。"


def test_conclusion_same_tier_uses_jun_and_cross_tier_uses_qizhong():
    std = "DB37/T 2672-2019《党政机关能源消耗定额标准》"
    benchmark = {"引导值": 10, "基准值": 20, "约束值": 30}
    same = ch.conclusion_sentence(
        "测试单位", "单位建筑面积非供暖能耗", "kgce/（m²·a）",
        ["2022", "2023", "2024"], [9.0, 9.0, 9.0],
        ["低于引导值", "低于引导值", "低于引导值"], std, benchmark,
    )
    assert "均低于《党政机关能源消耗定额标准》（DB37/T 2672-2019）中引导值10kgce/（m²·a）" in same
    assert "分别为9kgce/（m²·a）、9kgce/（m²·a）、9kgce/（m²·a）" in same

    cross = ch.conclusion_sentence(
        "测试单位", "单位建筑面积非供暖能耗", "kgce/（m²·a）",
        ["2022", "2023", "2024"], [9.0, 15.0, 35.0],
        ["低于引导值", "低于基准值", "高于约束值"], std, benchmark,
    )
    assert "其中" in cross
    assert "均低于" not in cross and "均高于" not in cross
    assert "2022年低于" in cross and "2023年低于" in cross and "2024年高于" in cross


def test_conclusion_without_benchmark_is_honest_placeholder():
    sentence = ch.conclusion_sentence(
        "测试单位", "单位建筑面积年取水量", "L/（m²·a）",
        ["2022", "2023"], [240.0, 240.0], ["—", "—"],
        ch.WATER_STANDARD, None, water=True,
    )
    assert sentence.endswith("暂无定额标准可对标。")


def test_missing_input_sentence_for_medical_water_keeps_standard_wording():
    med = ch.resolve_profile("medical")
    assert ch.missing_input_sentence(med, "5.3.4") == (
        "床位数【待补充】：采集侧无床位数数据，暂无法计算单位开放床日用水量。"
    )
