"""5.3 指标模板合同：生成脚本与交付断言共用同一套确定性规则。

生成链路（chapter5_agent.py）只调用本模块输出定义、OMML 公式占位、式中变量、
用能人数说明和表后结论句；ea_docx_asserts.py 复用同一份模板做阻断级严格比对，
避免“脚本一套、写作层一套、断言再一套”。
"""
from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

try:
    from tools.energy_audit.institution_org_map import (
        action_desc_for,
        org_type_for,
        special_note_for,
    )
except ImportError:  # 以文件路径单独加载时（ea_docx_asserts.py）
    import sys
    from pathlib import Path

    _root = Path(__file__).resolve().parents[2]
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))
    from tools.energy_audit.institution_org_map import (
        action_desc_for,
        org_type_for,
        special_note_for,
    )


VALID_INSTITUTION_TYPES = {
    "medical", "service", "venue", "education", "government", "other",
}

_STANDARD_BY_TYPE = {
    "medical": "DB37/T 2673-2019《医疗机构能源消耗定额标准》",
    "government": "DB37/T 2672-2019《党政机关能源消耗定额标准》",
    "education": "DB37/T 2671-2019《教育机构能源消耗定额标准》",
    "venue": "DB37/T 3780-2019《场馆机构能源消耗定额标准》",
    "service": "DB37/T 3781-2019《政务服务中心能源消耗定额标准》",
    "other": "DB37/T 2672-2019《党政机关能源消耗定额标准》",
}
WATER_STANDARD = "DB37/T 4452-2021《山东省教育、卫生等服务业用水定额》"

MEDICAL_ELECTRICITY_NOTE = (
    "注：医疗机构常规用能系统电耗包括照明插座用电、空调用电、电梯用电、"
    "水泵用电、通风机用电等。不包括特殊用能系统中的用电。"
)
MEDICAL_WATER_NOTE = (
    "注：分子采用全院年用水总量近似住院部年用水总量，包含不计入定额口径的用水，"
    "分子偏大、指标偏高；分母按床位数×365近似全年实际开放床日数，未考虑实际开放床位变化，"
    "分母偏大、指标偏低。"
)
SERVICE_WATER_NOTE = (
    "注：政务服务中心取水指标按《山东省教育、卫生等服务业用水定额》"
    "（DB37/T 4452-2021）表2“机关”行（行业代码 S91～S96、T97 中国共产党机关、"
    "国家机构等）对标，先进值 10 m³/（人·a）、通用值 25 m³/（人·a）；"
    "按该标准表1，机关取水量不含对外服务的政务大厅用水，本项目政务大厅未单独计量，"
    "暂按全量计；机关人数按在编在岗及工作时间超过半年的非在编人员计，不含流动人员。"
)

# 标准公式的字符签名（取 OMML 中 m:t 的文档顺序；用于断言公式未被改写/压平）
FORMULA_SIGNATURES = {
    "FORMULA1": "Ejfgn=E−Egn−EjtM",
    "FORMULA2": "Ejd=EDM",
    "FORMULA3": "Er=EP",
    "FORMULA4": "Vuc=VkNp",
    "FORMULA5": "Ejngn=EgnMgn",
    "FORMULA6": "Vz=WzΣi=1365Ni×103",
    "FORMULA11": "Nu=Nu1+Nu2+0.5×Nu3",
    "FORMULA12": "Vu=WuNu",
    "FORMULA13": "Ns=Ns1+2×Ns2+Ns3",
    "FORMULA14": "Vs=WuNs",
    "FORMULA15": "Vui=VjNc×1000",
}


@dataclass(frozen=True)
class InstitutionProfile:
    institution_type: str
    org_type: str
    action_desc: str
    special_note: str
    water_kind: str


@dataclass(frozen=True)
class SectionTemplate:
    definition: str
    formula_keys: tuple[str, ...]
    variables: tuple[str, ...]
    title: str = ""
    metric_name: str = ""
    unit: str = ""
    water_kind: str = ""


def _category_to_type(institution_category: Any) -> str:
    """与 indicators.institution_category_to_type 保持同优先级。"""
    if not institution_category:
        return "medical"
    cat = str(institution_category).lower()
    if any(k in cat for k in ("医疗", "医院", "卫生", "床")):
        return "medical"
    if any(k in cat for k in ("教育", "学校", "大学", "中学", "小学", "幼儿园")):
        return "education"
    if any(k in cat for k in (
        "场馆", "体育", "文化", "科技", "展览", "博物馆", "图书馆", "体育馆"
    )):
        return "venue"
    if any(k in cat for k in ("政务", "服务", "行政", "审批", "便民", "窗口")):
        return "service"
    return "government"


def _education_is_higher(
    unit_func: str,
    children_func: str,
    specific_type: str,
    sub_type: str,
) -> bool:
    sub = str(sub_type or "")
    if sub.startswith("高等教育"):
        return True
    if sub and any(tag in sub for tag in (
        "中等教育", "初等教育", "学前教育", "其他教育", "职业学校"
    )):
        return False
    code = str(children_func or "").strip().upper()
    if code in {"A", "B"}:
        return True
    if code in {"C", "D", "E", "F", "G", "H"}:
        return False
    text = f"{specific_type or ''}{sub}"
    return any(token in text for token in (
        "大学", "学院", "本科", "专科", "高等院校", "高校", "高等专科"
    ))


def resolve_profile(
    institution_type: str = "",
    *,
    institution_category: str = "",
    unit_func: str = "",
    children_func: str = "",
    specific_type: str = "",
    sub_type: str = "",
) -> InstitutionProfile:
    inst_type = str(institution_type or "").strip()
    if inst_type not in VALID_INSTITUTION_TYPES:
        inst_type = _category_to_type(institution_category)
    if inst_type not in VALID_INSTITUTION_TYPES:
        inst_type = "government"

    if inst_type == "medical":
        water_kind = "medical"
    elif inst_type == "venue":
        water_kind = "venue"
    elif inst_type == "education":
        water_kind = (
            "education_higher"
            if _education_is_higher(unit_func, children_func, specific_type, sub_type)
            else "education_other"
        )
    else:
        water_kind = "agency"

    return InstitutionProfile(
        institution_type=inst_type,
        org_type=org_type_for(inst_type),
        action_desc=action_desc_for(inst_type),
        special_note=special_note_for(inst_type),
        water_kind=water_kind,
    )


def resolve_institution_type(institution_category: Any) -> str:
    return _category_to_type(institution_category)


def plain_template_text(text: str) -> str:
    """把 Markdown 下标标记转为 Word 中的可见文本。"""
    return re.sub(r"_\{([^{}]+)\}", r"\1", str(text or ""))


def normalize_formula_text(text: str) -> str:
    s = re.sub(r"\s+", "", str(text or ""))
    s = s.replace("－", "−").replace("—", "−").replace("–", "−")
    # OMML 的 n 元运算符字符在 m:chr/@m:val 中写作 U+2211；报告签名统一记作 U+03A3。
    return s.replace("∑", "Σ")


def omml_signature(xml: str) -> str:
    """按文档顺序提取 OMML 的可见公式字符（m:t + m:chr），用于严格签名比对。"""
    raw = str(xml or "").strip()
    if not raw:
        return ""
    try:
        import xml.etree.ElementTree as ET

        # 输入是本进程刚生成的 OMML 片段（chapter5_agent），不来自外部文档。
        root = ET.fromstring(raw)  # noqa: S314 -- parses OMML we generate, never untrusted input
        parts: list[str] = []
        for el in root.iter():
            tag = el.tag.rsplit("}", 1)[-1]
            if tag == "t":
                parts.append(el.text or "")
            elif tag == "chr":
                parts.append(
                    el.attrib.get(
                        "{http://schemas.openxmlformats.org/officeDocument/2006/math}val",
                        el.attrib.get("val", ""),
                    )
                )
        return normalize_formula_text("".join(parts))
    except Exception:
        # 片段不是完整 XML 时仍按 m:t / m:chr 的字面顺序兜底。
        token_re = re.compile(
            r'<m:t[^>]*>([^<]*)</m:t>|<m:chr\b[^>]*m:val="([^"]*)"'
        )
        parts = []
        for t_text, chr_val in token_re.findall(raw):
            parts.append(t_text or chr_val or "")
        return normalize_formula_text("".join(parts))


def special_energy_note(profile: InstitutionProfile) -> str:
    return (
        f"注：{profile.org_type}内的{profile.special_note}等特定功能的用能"
        f"不计入{profile.org_type}非供暖能耗，计算单位建筑面积非供暖能耗时，"
        f"应同时剔除特殊用能系统对应的建筑面积。"
    )


def non_heating_template(profile: InstitutionProfile) -> SectionTemplate:
    return SectionTemplate(
        definition=(
            f"{profile.org_type}单位建筑面积非供暖能耗：在统计报告期内，"
            f"{profile.org_type}{profile.action_desc}过程中，除供暖能耗和交通能耗之外"
            f"消耗的各种能源实物量，包括机构内供冷、通风、照明、生活热水、电梯、"
            f"办公设备以及机构内供暖系统的热水循环泵电耗、供暖用的风机电耗等所使用的能耗，"
            f"按照规定的计算方法和单位折算为标准煤后的总和与建筑面积的比值。"
            f"单位为千克标准煤每平方米年，kgce/（m²·a）。计算公式如下："
        ),
        formula_keys=("FORMULA1",),
        variables=(
            "E_{jfgn}——单位建筑面积非供暖能耗，单位为千克标准煤每平方米年，kgce/（m²·a）；",
            "E——综合能耗，单位为千克标准煤每年，kgce/a；",
            "E_{gn}——供暖能耗，单位为千克标准煤每年，kgce/a；",
            "E_{jt}——交通能耗，单位为千克标准煤每年，kgce/a；",
            "M——建筑面积，单位为平方米，m²。",
        ),
        title="单位建筑面积非供暖能耗",
        metric_name="单位建筑面积非供暖能耗",
        unit="kgce/（m²·a）",
    )


def electricity_template(profile: InstitutionProfile) -> SectionTemplate:
    return SectionTemplate(
        definition=(
            f"{profile.org_type}常规用能系统单位建筑面积电耗：在统计报告期内，"
            f"{profile.org_type}{profile.action_desc}过程中，由照明插座、空调、动力等"
            f"用能系统消耗的电量总和与建筑面积的比值。单位为千瓦时每平方米年，"
            f"kWh/（m²·a）。计算公式如下："
        ),
        formula_keys=("FORMULA2",),
        variables=(
            "E_{jd}——常规用能系统单位建筑面积电耗，单位为千瓦时每平方米年，kWh/（m²·a）；",
            "E_{D}——电量总和，单位为千瓦时每年，kWh/a；",
            "M——建筑面积，单位为平方米，m²。",
        ),
        title="常规用能系统单位建筑面积电耗",
        metric_name="常规用能系统单位建筑面积电耗",
        unit="kWh/（m²·a）",
    )


def per_capita_template(profile: InstitutionProfile) -> SectionTemplate:
    return SectionTemplate(
        definition=(
            f"{profile.org_type}人均综合能耗：在统计报告期内，{profile.org_type}"
            f"综合能耗与用能人数的比值。单位为千克标准煤每人年，kgce/（p·a）。"
            f"计算公式如下："
        ),
        formula_keys=("FORMULA3",),
        variables=(
            "E_{r}——人均综合能耗，单位为千克标准煤每人年，kgce/（p·a）；",
            "E——综合能耗，单位为千克标准煤每年，kgce/a；",
            "P——用能人数，单位为人，p。",
        ),
        title="人均综合能耗",
        metric_name="人均综合能耗",
        unit="kgce/（p·a）",
    )


def water_template(profile: InstitutionProfile) -> SectionTemplate:
    if profile.water_kind == "medical":
        return SectionTemplate(
            definition=(
                "医疗机构单位开放床日用水量：在统计报告期内，医疗机构住院部年用水总量"
                "与全年实际开放床日数的比值。单位为升每床日，L/（床·日）。计算公式如下："
            ),
            formula_keys=("FORMULA6",),
            variables=(
                "V_{z}——三级、二级、一级综合医院住院部单位开放床日用水量，单位为升每床日，L/（床·日）；",
                "W_{z}——三级、二级、一级综合医院住院部年用水总量（包括住院部、医技部、教学科研、后勤、行政管理等用水量，不包括洗衣、制药、试验用水量和家属区、宿舍、幼儿园、招待所等用水量和外供水量），单位为立方米每年，m³/a；",
                "N_{i}——三级、二级、一级综合医院第 i 日的实际开放床日数，单位为床·日。",
            ),
            title="单位开放床日用水量",
            metric_name="单位开放床日用水量",
            unit="L/（床·日）",
            water_kind=profile.water_kind,
        )
    if profile.water_kind == "venue":
        return SectionTemplate(
            definition=(
                "场馆机构单位建筑面积年取水量：在统计报告期内，场馆机构年取水量与"
                "建筑面积的比值。单位为升每平方米年，L/（m²·a）。计算公式如下："
            ),
            formula_keys=("FORMULA15",),
            variables=(
                "V_{ui}——单位建筑面积年取水量，单位为升每平方米年，L/（m²·a）；",
                "V_{j}——年取水量，单位为立方米每年，m³/a；",
                "N_{c}——建筑面积，单位为平方米，m²。",
            ),
            title="单位建筑面积年取水量",
            metric_name="单位建筑面积年取水量",
            unit="L/（m²·a）",
            water_kind=profile.water_kind,
        )
    if profile.water_kind == "education_higher":
        return SectionTemplate(
            definition=(
                "教育机构标准人数年均取水量：在统计报告期内，教育机构年用水量与"
                "标准人数的比值。单位为立方米每人年，m³/（p·a）。计算公式如下："
            ),
            formula_keys=("FORMULA11", "FORMULA12"),
            variables=(
                "V_{u}——高等院校标准人数年均取水量，单位为立方米每人年，m³/（p·a）；",
                "W_{u}——学校年用水量，单位为立方米每年，m³/a；",
                "N_{u}——高等院校标准人数，单位为人，p；",
                "N_{u1}——全日制统招生人数，单位为人，p；",
                "N_{u2}——留学生人数，单位为人，p；",
                "N_{u3}——教职工人数，单位为人，p。",
            ),
            title="标准人数年均取水量",
            metric_name="标准人数年均取水量",
            unit="m³/（p·a）",
            water_kind=profile.water_kind,
        )
    if profile.water_kind == "education_other":
        return SectionTemplate(
            definition=(
                "教育机构标准人数年均取水量：在统计报告期内，教育机构年用水量与"
                "标准人数的比值。单位为立方米每人年，m³/（p·a）。计算公式如下："
            ),
            formula_keys=("FORMULA13", "FORMULA14"),
            variables=(
                "V_{s}——中等教育、初等教育或学前教育学校标准人数年均取水量，单位为立方米每人年，m³/（p·a）；",
                "W_{u}——学校年用水量，单位为立方米每年，m³/a；",
                "N_{s}——中等教育、初等教育或学前教育学校标准人数，单位为人，p；",
                "N_{s1}——非住宿生人数，单位为人，p；",
                "N_{s2}——住宿生人数，单位为人，p；",
                "N_{s3}——教职工人数，单位为人，p。",
            ),
            title="标准人数年均取水量",
            metric_name="标准人数年均取水量",
            unit="m³/（p·a）",
            water_kind=profile.water_kind,
        )
    return SectionTemplate(
        definition=(
            f"{profile.org_type}人均机关取水量：在统计报告期内，{profile.org_type}"
            f"年机关取水量与机关人数的比值。单位为立方米每人年，m³/（p·a）。"
            f"计算公式如下："
        ),
        formula_keys=("FORMULA4",),
        variables=(
            "V_{uc}——人均机关取水量，单位为立方米每人年，m³/（p·a）；",
            "V_{k}——年机关取水量，单位为立方米每年，m³/a；",
            "N_{p}——机关人数，单位为人，p。",
        ),
        title="人均机关取水量",
        metric_name="人均机关取水量",
        unit="m³/（p·a）",
        water_kind=profile.water_kind,
    )


def heating_template(profile: InstitutionProfile) -> SectionTemplate:
    return SectionTemplate(
        definition=(
            f"{profile.org_type}单位采暖建筑面积供暖能耗：在统计报告期内，"
            f"{profile.org_type}供暖系统所消耗的能源折算为标准煤后的总和与"
            f"采暖建筑面积的比值。单位为千克标准煤每平方米年，kgce/（m²·a）。"
            f"计算公式如下："
        ),
        formula_keys=("FORMULA5",),
        variables=(
            "E_{jngn}——单位采暖建筑面积供暖能耗，单位为千克标准煤每平方米年，kgce/（m²·a）；",
            "E_{gn}——供暖能耗，单位为千克标准煤每年，kgce/a；",
            "M_{gn}——采暖建筑面积，单位为平方米，m²。",
        ),
        title="单位采暖建筑面积供暖能耗",
        metric_name="单位采暖建筑面积供暖能耗",
        unit="kgce/（m²·a）",
    )


def render_template_block(
    template: SectionTemplate,
    *,
    notes: Iterable[str] = (),
    extra: Iterable[str] = (),
) -> str:
    parts = [template.definition]
    parts.extend(f"[{key}]" for key in template.formula_keys)
    parts.append("式中：")
    parts.extend(template.variables)
    parts.extend(notes)
    parts.extend(extra)
    return "\n\n".join(parts) + "\n\n"


def people_composition_sentence(profile: InstitutionProfile) -> str:
    if profile.institution_type == "medical":
        return "医疗机构用能人数包括在岗在编的人员、各类编外工作人员、门诊人数、床位数。"
    if profile.institution_type == "education":
        return "教育机构用能人数包括在岗在编的教职员工、各类编外工作人员及学生人数。"
    return f"{profile.org_type}用能人数包括在岗在编的人员、各类编外工作人员。"


def _fmt_qty(value: Any) -> str:
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        return str(value or "")
    return f"{num:.0f}" if abs(num - round(num)) < 1e-6 else f"{num:.2f}"


def annual_people_sentence(
    unit_short: str,
    years: Sequence[Any],
    people_counts: Sequence[Any],
    profile: InstitutionProfile,
) -> str:
    if not years or not people_counts:
        return ""
    ys = [str(y)[:4] for y in years]
    span = f"{ys[0]}年" if ys[0] == ys[-1] else f"{ys[0]}年-{ys[-1]}年"
    label = "平均用能人数" if profile.institution_type == "medical" else "用能人数"
    counts = [_fmt_qty(v) for v in people_counts]
    if len(set(counts)) == 1:
        return f"经统计，{unit_short}{span}{label}均为 {counts[0]} 人。"
    return (
        f"经统计，{unit_short}{span}{label}分别为"
        + "、".join(f"{v} 人" for v in counts)
        + "。"
    )


def missing_input_sentence(profile: InstitutionProfile, section: str) -> str:
    """采集侧缺少必要分母时的固定占位句（不得静默换口径）。"""
    if section == "5.3.3":
        return "用能人数【待补充】：采集侧无用能人数数据，暂无法计算人均综合能耗。"
    if section == "5.3.4":
        if profile.water_kind == "medical":
            return "床位数【待补充】：采集侧无床位数数据，暂无法计算单位开放床日用水量。"
        if profile.water_kind == "venue":
            return "建筑面积【待补充】：采集侧无建筑面积数据，暂无法计算单位建筑面积年取水量。"
        title = water_template(profile).title
        return f"用能人数【待补充】：采集侧无用能人数数据，暂无法计算{title}。"
    return ""


def standard_for(profile: InstitutionProfile, section: str) -> str:
    if section == "5.3.4":
        return WATER_STANDARD
    return _STANDARD_BY_TYPE.get(profile.institution_type, _STANDARD_BY_TYPE["government"])


def display_standard(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith("《"):
        return s
    m = re.match(r"^(DB[^《]+)《(.+)》$", s)
    if m:
        return f"《{m.group(2)}》（{m.group(1).strip()}）"
    return s


def _fmt_numeric(value: Any) -> str:
    """报告数值口径：整数不带小数位，小数保留两位；非数值原样返回。"""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ""
        candidate = text.replace(",", "")
    else:
        candidate = value
    try:
        num = float(candidate)
    except (TypeError, ValueError):
        return str(value or "").strip()
    if abs(num - round(num)) < 1e-6:
        return f"{num:.0f}"
    return f"{num:.2f}"


def _fmt_threshold(value: Any) -> str:
    return _fmt_numeric(value)


def _format_metric_value(value: Any) -> str:
    return _fmt_numeric(value)


def _join_years(years: Sequence[str]) -> str:
    ys = [f"{str(y)[:4]}年" for y in years]
    if not ys:
        return ""
    if len(ys) == 1:
        return ys[0]
    if len(ys) == 2:
        return f"{ys[0]}和{ys[1]}"
    return "、".join(ys[:-1]) + "和" + ys[-1]


def _threshold_clause(
    evaluation: str,
    benchmark: Mapping[str, Any] | None,
    unit: str,
    standard_display: str,
    *,
    water: bool,
) -> str | None:
    if not benchmark or not standard_display:
        return None
    level = str(evaluation or "").strip()
    if level in {"", "—", "-", "暂无定额标准可对标"}:
        return None
    if water:
        advanced = _fmt_threshold(benchmark.get("基准值"))
        general = _fmt_threshold(benchmark.get("约束值"))
        if level == "低于先进值" and advanced:
            return f"低于{standard_display}中先进值{advanced}{unit}"
        if level == "低于通用值" and general and advanced:
            return (
                f"低于{standard_display}中通用值{general}{unit}，"
                f"但高于先进值{advanced}{unit}"
            )
        if level == "高于通用值" and general:
            return f"高于{standard_display}中通用值{general}{unit}"
        return None
    guide = _fmt_threshold(benchmark.get("引导值"))
    base = _fmt_threshold(benchmark.get("基准值"))
    constraint = _fmt_threshold(benchmark.get("约束值"))
    if level == "低于引导值" and guide:
        return f"低于{standard_display}中引导值{guide}{unit}"
    if level == "低于基准值" and base and guide:
        return (
            f"低于{standard_display}中基准值{base}{unit}，"
            f"但高于引导值{guide}{unit}"
        )
    if level == "低于约束值" and constraint and base:
        return (
            f"低于{standard_display}中约束值{constraint}{unit}，"
            f"但高于基准值{base}{unit}"
        )
    if level == "高于约束值" and constraint:
        return f"高于{standard_display}中约束值{constraint}{unit}"
    return None


def conclusion_sentence(
    unit_short: str,
    metric_name: str,
    unit: str,
    years: Sequence[Any],
    values: Sequence[Any],
    evaluations: Sequence[Any],
    standard: str = "",
    benchmarks: Mapping[str, Any] | Sequence[Mapping[str, Any] | None] | None = None,
    *,
    water: bool = False,
) -> str:
    """按表内数值与评价结果输出唯一、纯事实的 5.3 结论句。"""
    if not years or not values:
        return ""
    ys = [str(y)[:4] for y in years]
    vals = [_format_metric_value(v) for v in values]
    span = f"{ys[0]}年" if len(ys) == 1 else f"{ys[0]}年-{ys[-1]}年"
    if len(vals) == 1:
        value_part = f"为{vals[0]}{unit}"
    else:
        value_part = "分别为" + "、".join(f"{v}{unit}" for v in vals)

    evals = [str(e or "").strip() for e in evaluations]
    if benchmarks is None:
        bench_list: list[Mapping[str, Any] | None] = [None] * len(ys)
    elif isinstance(benchmarks, Mapping):
        bench_list = [benchmarks] * len(ys)
    else:
        bench_list = list(benchmarks)
    if len(bench_list) < len(ys):
        bench_list.extend([None] * (len(ys) - len(bench_list)))

    std = display_standard(standard)
    clauses = [
        _threshold_clause(evals[i], bench_list[i], unit, std, water=water)
        if i < len(evals) else None
        for i in range(len(ys))
    ]
    if not std or not evals or any(c is None for c in clauses):
        eval_part = "暂无定额标准可对标"
    elif len(set(evals)) == 1:
        eval_part = f"均{clauses[0]}"
    else:
        groups: OrderedDict[str, list[str]] = OrderedDict()
        for year, ev in zip(ys, evals):
            groups.setdefault(ev, []).append(year)
        parts = []
        for idx, (ev, grouped_years) in enumerate(groups.items()):
            # 同一组用首个年份对应的下标取阈值；各年定额在本项目中同档。
            ref_i = ys.index(grouped_years[0])
            clause = clauses[ref_i]
            parts.append(f"{_join_years(grouped_years)}{clause}")
        eval_part = "其中" + "；".join(parts)

    prefix = f"{unit_short}{span}{metric_name}" if unit_short else f"{span}{metric_name}"
    return f"{prefix}{value_part}，{eval_part}。"
