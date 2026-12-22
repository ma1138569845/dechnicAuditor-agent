"""
第5章子Agent v2 —— 能源资源消费/消耗指标分析

完整结构：
  总述 → 5.1概况(流向图) → 5.2数据(按类型动态H3+费用) → 5.3指标 → 5.4建筑能耗基准

数据来源：
  生产路径 = ea-calculation/scripts/caliber_agent.py（data.json → manual dict → load_from_user）
  备用路径 = load_from_db 直查 ts_institution_energy_main/data（dt 旧分类 1=能耗,2=费用,3=供冷,4=供热,5=交通；仅 CLI 调试用）
"""

import argparse, hashlib, json, math, os, re, sys, tempfile, uuid
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from tools.energy_audit._paths import PROJECT_ROOT

from tools.energy_audit.chart_utils import setup_chart_font, chart_text

from tools.energy_audit.indicators import (
    YearlyEnergyData,
    calc_unit_area_non_heating_energy,
    calc_unit_area_electricity,
    calc_per_capita_energy,
    special_energy_map,
    calc_water_indicator,
    calc_baseline,
    institution_category_to_type,
    project_sub_type,
    COEFFICIENTS,
)
from tools.energy_audit.institution_org_map import (org_type_for as _org_type_for, special_note_for as _special_note_for)
from tools.energy_audit.chapter5_53_templates import (
    MEDICAL_ELECTRICITY_NOTE,
    MEDICAL_WATER_NOTE,
    SERVICE_WATER_NOTE,
    annual_people_sentence,
    conclusion_sentence,
    electricity_template,
    heating_template,
    missing_input_sentence,
    non_heating_template,
    people_composition_sentence,
    per_capita_template,
    render_template_block,
    resolve_profile,
    special_energy_note,
    standard_for,
    water_template,
)

# 能源类型中英文映射（使用 indicators 中的标准 key）
_ENERGY_CN_MAP = {
    'electricity': '电', 'water': '水', 'natural_gas': '天然气',
    'heat': '热', 'diesel': '柴油', 'gasoline': '汽油',
}

# 5.2 小节标题用名（正式报告"用电/用水/用热/用气情况分析"）
_TITLE_NAME = {
    'electricity': '电', 'water': '水', 'natural_gas': '气',
    'heat': '热', 'diesel': '油', 'gasoline': '油',
}

# 数值口径（2026-10-15 用户定）：整数不带小数位，小数保留两位；禁千分位。
# 5.2 段1 的"逐年精确数值一句"由 author 从 **数据参考** 行抄录，此前一律 `:.2f`
# → 报告里出现 `1127220.00 kWh`、`5090273.00 kWh` 这类"整数带无意义小数位"。
def _fmt_qty(v) -> str:
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return str(v or "")
    return f"{f:.0f}" if abs(f - round(f)) < 1e-6 else f"{f:.2f}"


def _strip_trailing_zeros(text: str) -> str:
    """把"整数带零小数尾巴"的写法统一成整数：5090273.00 → 5090273（含表格单元格）。

    只剥全零小数（`.00`/`.0`/`.000`），真小数（163107.70、23.07、73.10）原样保留；
    千分位不在本函数处理（另有禁千分位口径）。
    """
    return re.sub(r"(?<![\d.])(\d+)\.0+(?![\d])", r"\1", text or "")


# 原始 energy_code → indicators 标准 key 的映射
def _normalize_energy_code(code: str) -> str:
    code = str(code or '').strip().lower()
    mapping = {
        'electricity': 'electricity', '45': 'electricity', '电能': 'electricity',
        'water': 'water', '01': 'water', '水': 'water',
        'natural_gas': 'natural_gas', '25': 'natural_gas', '天然气': 'natural_gas',
        'heat': 'heat', '50': 'heat', '热能': 'heat', '供热': 'heat', '热量': 'heat',
        'diesel': 'diesel', '300302': 'diesel', '柴油': 'diesel',
        'gasoline': 'gasoline', 'petrol': 'gasoline', '300301': 'gasoline', '汽油': 'gasoline',
    }
    return mapping.get(code, code)


def _coeff_info(energy_type: str) -> dict:
    """返回能源类型的中文/单位/折标系数信息（基于 indicators.COEFFICIENTS）。"""
    std = _normalize_energy_code(energy_type)
    name = _ENERGY_CN_MAP.get(std, energy_type)
    unit_map = {
        'electricity': 'kWh', 'water': 'm³', 'natural_gas': 'm³',
        'heat': 'GJ', 'diesel': 'kg', 'gasoline': 'kg',
    }
    coeff = COEFFICIENTS.get(std, 0)
    return {
        'name': name,
        'unit': unit_map.get(std, ''),
        'coeff': coeff,
        'display': f"{'kgce' if std != 'heat' else 'tce'}/{unit_map.get(std, '')}",
    }


# ============================================================
# 数据加载
# ============================================================

def load_from_db(config: dict) -> dict:
    """从 ts_institution_energy_main + ts_institution_energy_data 加载能耗和费用数据"""
    from tools.energy_audit.pg_query import PgDataQuery
    from tools.energy_audit.db_config import get_pg_config
    # 调用方 config['database'] 为显式覆盖；缺项/未提供时走统一解析链
    db_cfg = get_pg_config(config.get('database'))

    with PgDataQuery(db_cfg) as db:
        customer_id = config.get('customer_id')
        y1, y2 = int(config['year_start']), int(config['year_end'])

        # 新两表结构统一查询：value1..value12 由 period_code 展开生成（见 pg_query）
        rows = db.get_institution_energy(customer_id=customer_id)

        # 建筑表：聚合供热面积（5.3.5 采暖建筑面积；部分建筑供暖项目不能拿总面积兜底）
        # 权威源 ts_institution_build.heat_area；查询失败/全 0 时上层再走建筑总面积兜底
        heating_area = 0.0
        garage_area = 0.0
        try:
            buildings = db.get_institution_build(customer_id=customer_id)
            heating_area = sum(float(b.get('heat_area') or 0) for b in buildings)
            garage_area = sum(float(b.get('garage_area') or 0) for b in buildings)
        except Exception:
            heating_area = 0.0
            garage_area = 0.0

    def _in_range(r):
        try:
            y = int(r.get('year') or 0)
        except (TypeError, ValueError):
            return False
        return y1 <= y <= y2

    # 1. 能耗 (data_type=1)  2. 费用 (data_type=2)  3. 分项 (data_type=3,4,5)
    energy_rows = [r for r in rows if str(r.get('data_type')) == '1' and _in_range(r)]
    cost_rows = [r for r in rows if str(r.get('data_type')) == '2' and _in_range(r)]
    sub_rows = [r for r in rows if str(r.get('data_type')) in ('3', '4', '5') and _in_range(r)]

    # 整理为结构化数据
    energy_data = {}  # {year: {energy_code: {name, unit, monthly: [v1..v12], total, building_total?}}}
    cost_data = {}    # 同上
    for r in energy_rows:
        y = str(r['year'])
        code = r['energy_code']
        entry = {
            'name': r['energy_name'] or '',
            'unit': r['energy_unit'] or '',
            'monthly': [float(r.get(f'value{i}', 0) or 0) for i in range(1, 13)],
            'total': float(r['unit_total_value'] or 0),
        }
        # 合署办公追溯：整栋建筑用量 > 本单位用量时记录
        building_total = float(r.get('building_total_value') or 0)
        if building_total > entry['total'] > 0:
            entry['building_total'] = building_total
            entry['co_location_ratio'] = round(building_total / entry['total'], 2)
        energy_data.setdefault(y, {})[code] = entry
    for r in cost_rows:
        y = str(r['year'])
        code = r['energy_code']
        cost_data.setdefault(y, {})[code] = {
            'name': r['energy_name'] or '',
            'unit': '万元',
            'monthly': [float(r.get(f'value{i}', 0) or 0) for i in range(1, 13)],
            'total': float(r['unit_total_value'] or 0),
        }

    sub_items = {}  # {year: {data_type: unit_total_value}}
    for r in sub_rows:
        y = str(r['year'])
        dt = r['data_type']
        sub_items.setdefault(y, {})[f'data_type_{dt}'] = float(r['unit_total_value'] or 0)

    return {
        'energy_data': energy_data,
        'cost_data': cost_data,
        'sub_items': sub_items,
        'heating_area': heating_area,
        'garage_area': garage_area,
        'from_db': True,
    }


def load_from_user(config: dict) -> dict:
    """用户手动输入或Excel提供的数据"""
    manual = config.get('manual', {})
    return {
        'energy_data': manual.get('energy_data', {}),
        'cost_data': manual.get('cost_data', {}),
        'sub_items': manual.get('sub_items', {}),
        'heating_area': float(config.get('heating_area', 0) or 0),
        # 供暖电耗明细（kWh，总电的子集，须从总电量剔除后计非供暖能耗）
        'heating_energy_kwh_map': config.get('heating_energy_kwh_map', {}) or {},
        # 折标系数（data.json 持久化）：md 与 indicators.json 同口径
        'coefficients': config.get('coefficients', {}) or {},
        'garage_area': float(config.get('garage_area', 0) or 0),
        'from_db': False,
    }


# ============================================================
# 数据转换与计算（统一复用 indicators.py）
# ============================================================

def _convert_to_yearly_energy_data(energy_data: dict, config: dict,
                                   cost_data: Optional[dict] = None) -> list[YearlyEnergyData]:
    """把 chapter5_agent 的 energy_data / cost_data 结构转换为 indicators.YearlyEnergyData 列表。

    cost_data（万元）一并注入 *_cost_wan 字段，供 5.4.2 费用基准按「三条规则」判定
    （2026-09-20 补：此前漏注导致 calc_baseline 的 cost 为空、表5.8 走全均值兜底，与正式报告口径分叉）。
    """
    area = config.get('building_area', 0)
    people = config.get('people_count', 0)
    people_by_year = config.get('people_by_year') or {}
    cost_data = cost_data or {}
    _cost_field = {
        'electricity': 'electricity_cost_wan', 'water': 'water_cost_wan',
        'natural_gas': 'natural_gas_cost_wan', 'heat': 'heating_cost_wan',
        'gasoline': 'petrol_cost_wan',
    }

    yd_list = []
    for y in sorted(energy_data.keys()):
        y_data = energy_data.get(y, {})
        year_people = people_by_year.get(str(y), people_by_year.get(y, people))
        kwargs = {
            'year': int(y),
            'building_area': float(area),
            'people_count': float(year_people or people or 0),
        }
        # 5.3 剔除项（2026-10-19）：特殊设备（独立计量+有当年电量）、施工项目用电、交通电
        _sp = (config.get('_special_map') or {}).get(int(y)) or {}
        kwargs['special_electricity_kwh'] = float(_sp.get('kwh') or 0)
        kwargs['special_area_m2'] = float(_sp.get('area') or 0)
        kwargs['construction_electricity_kwh'] = float(
            (config.get('_construction_map') or {}).get(int(y)) or 0)
        kwargs['transportation_electricity_kwh'] = float(
            (config.get('_transport_elec_map') or {}).get(int(y)) or 0)
        for code, info in y_data.items():
            std = _normalize_energy_code(code)
            val = float(info.get('total', 0) or 0)
            if std == 'electricity':
                kwargs['electricity_kwh'] = kwargs.get('electricity_kwh', 0) + val
            elif std == 'water':
                kwargs['water_m3'] = kwargs.get('water_m3', 0) + val
            elif std == 'natural_gas':
                kwargs['natural_gas_m3'] = kwargs.get('natural_gas_m3', 0) + val
            elif std == 'heat':
                kwargs['heating_energy_heat'] = kwargs.get('heating_energy_heat', 0) + val
            elif std == 'gasoline':
                kwargs['transportation_petrol_kg'] = kwargs.get('transportation_petrol_kg', 0) + val
            elif std == 'diesel':
                kwargs['transportation_diesel_kg'] = kwargs.get('transportation_diesel_kg', 0) + val
        for code, info in (cost_data.get(y) or {}).items():
            fld = _cost_field.get(_normalize_energy_code(code))
            if fld:
                kwargs[fld] = kwargs.get(fld, 0) + float(info.get('total', 0) or 0)
        yd_list.append(YearlyEnergyData(**kwargs))
    return yd_list


def calc_yearly_tce(energy_data: dict, years: list) -> dict:
    """计算每年总TCE（复用 indicators.YearlyEnergyData.total_energy_tce）。"""
    config = {'building_area': 0, 'people_count': 0}
    yd_list = _convert_to_yearly_energy_data(energy_data, config)
    return {str(yd.year): yd.total_energy_tce for yd in yd_list}


def _co_location_note(en: dict, year: str, codes: list, unit_name: str) -> str:
    """生成合署办公追溯说明（仅当存在 building_total > unit_total 时输出）。

    数据来源说明：ts_institution_energy_main 同时维护两个值 —
      total_value = 整栋建筑的合署办公总量
      real_value  = 本单位实际用量（本次审计目标值）
    """
    y_data = en.get(year, {})
    notes = []
    for code in codes:
        info = y_data.get(code, {})
        building = info.get('building_total', 0)
        unit = info.get('total', 0)
        if building > unit > 0:
            c = _coeff_info(code)
            ratio = round(building / unit, 2)
            notes.append(
                f"- **{c['name']}**：整栋建筑共消耗 **{building:.2f} {c['unit']}**，"
                f"其中{unit_name}实际用量 **{unit:.2f} {c['unit']}**（合署比 {ratio}，即建筑总量是本单位用量的 {ratio} 倍）"
            )
    if not notes:
        return ""
    header = "**📌 合署办公场景说明**：本审计周期内，能源消耗数据涉及合署办公情形，"\
             "DB 中 `ts_institution_energy_main` 同时维护两个数值字段：\n\n"\
             "- `total_value`：整栋建筑的合署办公总量（含同楼其他单位）\n"\
             "- `real_value`：本次审计对象的本单位实际用量（审计报告目标值）\n\n"\
             "本报告所有指标均以 `real_value` 为准。各能源合署情况如下：\n\n"
    return header + "\n".join(notes) + "\n\n"


# ============================================================
# Markdown 生成
# ============================================================

def _manifest_figure(manifest: dict | None, kind: str,
                     energy_code: str = "", year: str = "") -> dict:
    """按生成语义取图；图号、图注和顺序均由本次 manifest 唯一决定。"""
    for item in (manifest or {}).get("figures", []) or []:
        if str(item.get("kind") or "") != kind:
            continue
        if energy_code and str(item.get("energy_code") or "") != energy_code:
            continue
        if year and str(item.get("year") or "") != str(year)[:4]:
            continue
        return item
    return {}


def generate_chapter5_md(data: dict, config: dict,
                         figures_manifest: dict | None = None) -> str:
    en = data.get('energy_data', {})
    co = data.get('cost_data', {})
    years = sorted(en.keys())
    if not years:
        return "# 第5章\n\n无数据，请提供能耗数据。\n"

    years_short = [y[:4] for y in years]
    area = config.get('building_area', 0)
    unit_name = config.get('unit_name', '被审计单位')
    unit_short = (config.get('unit_short') or '').strip() or unit_name

    # 收集所有能源代码
    all_codes = set()
    for y_data in en.values():
        all_codes.update(y_data.keys())
    all_codes = sorted(all_codes)

    calc_yearly_tce(en, years)
    md = "# 第5章 能源资源消费/消耗指标分析\n\n"

    # ===== 总述 =====
    md += f"为全面准确分析{unit_name}用能情况和用能规律，此次能源审计工作选取{unit_name}"
    md += f"{years_short[0]}年-{years_short[-1]}年完整年周期内"
    md += "、".join([_coeff_info(c)['name'] for c in all_codes])
    md += "等用能数据，并根据近三年总用能及各项用能数据进行计算分析。\n\n"

    # ===== 5.1 概况 =====
    md += "## 5.1能源资源消费/消耗概况\n\n"
    md += f"{unit_name}主要用能类型包括"
    md += "、".join([_coeff_info(c)['name'] for c in all_codes])
    md += "。能源流向如图5.1所示。\n\n"
    chart_dir = config.get('chart_dir', './charts')
    if figures_manifest is None:
        figures_manifest = load_chapter5_manifest(config, chart_dir)
    flow_fig = _manifest_figure(figures_manifest, "energy_flow")
    if flow_fig:
        md += f"{flow_fig['caption']}\n\n"

    latest_year = years[-1]
    # 2026-10-09 收口：5.1 = 一句话概述 + 图5.1，图注之后不得再有内容（见 chapter5-templates §5.1）。
    # 原先在此注入的两行"写作参考"已删除——它们正是 5.1 明令不得出现的内容：
    #   · **能源消费结构（写作参考）**…：属"能源结构表"，且含各品种折算 tce 与占比
    #   · **逐年能耗对比（写作参考）**…：含综合能耗数值（铁律：综合能耗只在 5.3.3 给出）
    # 且两行的位置正落在图5.1 之后，违反"图后无内容"。

    # ===== 合署办公追溯说明 =====
    md += _co_location_note(en, latest_year, all_codes, unit_name)


    # ===== 5.2 数据（按类型动态H3） =====
    md += "## 5.2 能源资源消耗/消费数据\n\n"
    chart_dir = config.get('chart_dir', './charts')
    fig_no = 2  # 图5.1 已用于 5.1 概况；5.2 内图号连续递增

    # 主要能源分类（对齐正式报告 5.2 小节划分，公共函数）
    major_codes, minor_codes = _classify_energy_types(en, years)

    section_idx = 1
    for code in major_codes:
        c = _coeff_info(code)
        std = _normalize_energy_code(code)
        title_name = _TITLE_NAME.get(std, c['name'])
        section_num = f"5.2.{section_idx}"
        section_idx += 1
        md += f"### {section_num} 用{title_name}情况分析\n\n"

        # 逐年总量（写作参考数据行，正式报告 5.2 无表，author 转文字）
        vals_txt = "；".join(
            f"{str(y)[:4]}年{c['name']}量 {_fmt_qty(en.get(y, {}).get(code, {}).get('total', 0))} {c['unit']}"
            for y in years)
        md += f"**数据参考**：{vals_txt}\n\n"

        # 逐月数据参考行（有月度数据才输出，author 写逐月分析需精确值）
        monthly_ok = False
        monthly_rows = []
        for y in years:
            m = en.get(y, {}).get(code, {}).get('monthly', []) or []
            if any(float(v or 0) > 0 for v in m):
                monthly_ok = True
            monthly_rows.append((m + [0] * 12)[:12])
        if monthly_ok:
            for y, m in zip(years, monthly_rows):
                m_txt = " / ".join(f"{i + 1}月 {_fmt_qty(v)}" for i, v in enumerate(m))
                md += f"**逐月参考**：{str(y)[:4]}年 {m_txt}\n"
            md += "\n"

        # 图号、图注与文件由本次生成清单唯一决定；不再以“文件恰好存在”为真值。
        total_fig = _manifest_figure(figures_manifest, "total", code)
        if total_fig:
            md += f"{total_fig['caption']}\n\n"
            fig_no += 1
        monthly_fig = _manifest_figure(figures_manifest, "monthly", code)
        if monthly_ok and monthly_fig:
            md += f"{monthly_fig['caption']}\n\n"
            fig_no += 1

    # 其他用能分析（次要能源合并小节，正式报告 5.2.4 结构）
    if minor_codes:
        section_num = f"5.2.{section_idx}"
        section_idx += 1
        md += f"### {section_num} 其他用能分析\n\n"
        for code in minor_codes:
            c = _coeff_info(code)
            vals_txt = "；".join(
                f"{str(y)[:4]}年{c['name']}量 {_fmt_qty(en.get(y, {}).get(code, {}).get('total', 0))} {c['unit']}"
                for y in years)
            md += f"- {c['name']}：{vals_txt}\n"
        md += "\n"

    # 费用分析（最后一节；仅当至少一项费用 > 0 且 ≥1 年有数据才生成，2026-09-05 口径：
    # 避免费用全空项目出现空壳费用节）
    has_any_cost = any(
        float(co.get(y, {}).get(c, {}).get('total', 0) or 0) > 0
        for y in years for c in co.get(y, {})
    )
    if has_any_cost:
        cost_section_num = f"5.2.{section_idx}"
        md += f"### {cost_section_num} 能源资源费用分析\n\n"
    if has_any_cost:
        # 表5.1 对齐正式报告：年份行 ×（电费/供暖费/水费/油费/燃气费/合计）列，
        # 单位元（万元×10000）；油费=汽油费+柴油费；任一年>0 的列才显示（无 0 值列）
        cost_cols = [
            ('electricity', '电费'),
            ('water', '水费'),
            ('heat', '供暖费'),
            (('gasoline', 'diesel'), '油费'),
            ('natural_gas', '燃气费'),
        ]
        cols_ok = []
        for codes, label in cost_cols:
            codes_l = codes if isinstance(codes, tuple) else (codes,)
            if any(float(co.get(y, {}).get(c, {}).get('total', 0) or 0) > 0
                   for y in years for c in codes_l):
                cols_ok.append((codes_l, label))
        md += "**表5.1 各项能源费用统计表**\n\n"
        header = "| 类型\\时间 |" + "".join(f" {label}（元） |" for _, label in cols_ok) + " 合计（元） |"
        sep = "|------|" + "".join("------|" for _ in cols_ok) + "------|"
        md += header + "\n" + sep + "\n"
        for y in years:
            y4 = str(y)[:4]
            vals = []
            total = 0.0
            for codes_l, _label in cols_ok:
                v = sum(float(co.get(y, {}).get(c, {}).get('total', 0) or 0)
                        for c in codes_l)
                vals.append(v)
                total += v
            # 数值口径（2026-10-15/16）：整数不带小数位、小数两位（此前一律 :.2f
            # → 表里出现 599756.00 这类"整数带无意义小数位"）
            md += f"| {y4}年 |" + "".join(f" {_fmt_qty(v * 10000)} |" for v in vals) \
                  + f" {_fmt_qty(total * 10000)} |\n"
        md += "\n"
        # 能源费用占比饼图（每年一张，连号，与正式报告一致）
        pie_no = fig_no
        for y in years:
            y4 = str(y)[:4]
            pie_fig = _manifest_figure(figures_manifest, "cost_pie", year=y4)
            if not pie_fig:
                continue
            md += f"{pie_fig['caption']}\n\n"
            pie_no += 1

    # ===== 5.3 指标（统一复用 indicators.py） =====
    md += "## 5.3 能耗资源消耗/消费指标\n\n"

    # 统一转换为 YearlyEnergyData 并计算指标
    institution_type = institution_category_to_type(config.get('institution_category', ''))
    bed_count = config.get('beds_count', 0) or 0
    # 5.3 剔除项（2026-10-19）：特殊设备（独立计量+有当年电量）/ 施工项目用电 / 交通电
    config['_special_map'] = special_energy_map(data.get('equipment') or [])
    config['_construction_map'] = {
        int(ey.get('year')): float(ey.get('construction_electricity_kwh') or 0)
        for ey in (data.get('energy_yearly') or [])
        if float(ey.get('construction_electricity_kwh') or 0) > 0
    }
    config['_transport_elec_map'] = {
        int(ey.get('year')): float(ey.get('transport_electricity_kwh') or 0)
        for ey in (data.get('energy_yearly') or [])
        if float(ey.get('transport_electricity_kwh') or 0) > 0
    }
    yd_list = _convert_to_yearly_energy_data(en, config, co)

    # 二级维度查询串（2026-09-20）：分档/等级·气候区/场馆类型·省市档；表2 用「·供暖类型」。
    # config 由 caliber_agent 注入 unit_func/children_func/地址/行政区划代码；缺值时返回 ''
    # 并退回该 (机构, 指标) 的默认行（会打 warning）。
    st_non_heating = project_sub_type(config, institution_type, 'unit_area_non_heating')
    st_elec = project_sub_type(config, institution_type, 'unit_area_elec')
    st_capita = project_sub_type(config, institution_type, 'per_capita_energy')
    st_water = project_sub_type(config, institution_type, 'water_per_person')
    st_heating = project_sub_type(config, institution_type, 'unit_area_heating')
    _profile = resolve_profile(
        institution_type,
        institution_category=config.get('institution_category', ''),
        unit_func=config.get('unit_func', ''),
        children_func=config.get('children_func', ''),
        specific_type=config.get('specific_type', ''),
        sub_type=st_water,
    )

    # 注入供暖电耗明细（energy_data dict 无法承载"总电的子集"，走 data 顶层 map 通道；
    # 缺失该 map 时供暖电耗=0 → 非供暖能耗未剔除供暖电耗，与 indicators.json 口径不一致）
    hk_map = data.get('heating_energy_kwh_map') or {}
    for yd in yd_list:
        hk = hk_map.get(str(yd.year))
        if hk:
            yd.heating_energy_kwh = float(hk)

    # 注入地下车库面积（D8：5.3.1/5.3.2 分母 = 建筑面积 − garage_area）
    garage_area = float(data.get('garage_area') or config.get('garage_area') or 0)
    for yd in yd_list:
        yd.garage_area = garage_area

    # 注入持久化折标系数（data.json coefficients，与 indicators.json 同口径；
    # 空 dict 跳过，indicators 内部走四级兜底）
    coeff = data.get('coefficients') or {}
    if coeff:
        for yd in yd_list:
            yd.coefficients = dict(coeff)

    if not yd_list:
        md += "（无可用能耗数据，无法计算指标）\n\n"
    else:
        table_no = 2  # 表5.1 = 各项能源费用统计表（5.2 费用节）
        has_people = any(float(getattr(yd, 'people_count', 0) or 0) > 0
                         for yd in yd_list)
        # 5.3.1 单位建筑面积非供暖能耗
        md += "### 5.3.1 单位建筑面积非供暖能耗\n\n"
        # 定义/公式/式中/变量/结论均由模板合同确定性生成，author 不得改写。
        md += render_template_block(non_heating_template(_profile))
        md += special_energy_note(_profile) + "\n\n"
        _garage = float(getattr(yd_list[0], 'garage_area', 0) or 0) if yd_list else 0
        if _garage > 0 and area:
            md += (f"注：按定额标准统计口径，地下车库面积不计入建筑面积统计，"
                   f"本指标计算分母按建筑面积扣除地下车库后 {area - _garage:.0f} m²"
                   f"（{area:.0f} − {_garage:.0f}）计取。\n\n")
        md += (f"{unit_short}{years_short[0]}年-{years_short[-1]}年"
               f"单位建筑面积非供暖能耗指标如表5.{table_no}所示：\n\n")
        md += f"**表5.{table_no} 单位建筑面积非供暖能耗**\n\n"
        table_no += 1
        md += "| 统计周期 | " + " | ".join(f"{y}年" for y in years) + " |\n"
        md += "|------|" + "|".join(["------"]*len(years)) + "|\n"
        _nh_rows = {
            'nh_elec': ["| 年耗电量（kWh） |"],
            'nh_heat_elec': ["| 供暖耗电量（kWh） |"],
            'nh_coeff': ["| 折标系数（kgce/kWh） |"],
            'nh': ["| 非供暖能耗（kgce） |"],
            'area': ["| 建筑面积（m²） |"],
            'm2': ["| 单位建筑面积非供暖能耗（kgce/（m²·a）） |"],
            'cons': ["| 定额标准约束值（kgce/（m²·a）） |"],
            'base': ["| 定额标准基准值（kgce/（m²·a）） |"],
            'guide': ["| 定额标准引导值（kgce/（m²·a）） |"],
            'ev': ["| 评价结果 |"],
        }
        _elec_coeff = yd_list[0].get_coefficient('electricity') if yd_list else 0.31
        _nh_results = []
        for yd in yd_list:
            r = calc_unit_area_non_heating_energy(yd)
            if 'benchmark' not in r:
                from tools.energy_audit.indicators import compare_with_benchmark
                r['benchmark'] = compare_with_benchmark(
                    r['kgce_per_m2'], institution_type=institution_type,
                    sub_type=st_non_heating)
            _nh_results.append((yd.year, r))
            _nh_rows['nh_elec'].append(f" {yd.electricity_kwh:.2f} |")
            _nh_rows['nh_heat_elec'].append(f" {float(getattr(yd, 'heating_energy_kwh', 0) or 0):.2f} |")
            _nh_rows['nh_coeff'].append(f" {_elec_coeff:g} |")
            _nh_rows['nh'].append(f" {r['non_heating_kgce']:.2f} |")
            _nh_rows['area'].append(f" {r['building_area_m2']:.0f} |")
            _nh_rows['m2'].append(f" {r['kgce_per_m2']:.2f} |")
            _nh_rows['cons'].append(f" {r['benchmark'].get('约束值', ''):.2f} |")
            _nh_rows['base'].append(f" {r['benchmark'].get('基准值', ''):.2f} |")
            _nh_rows['guide'].append(f" {r['benchmark'].get('引导值', ''):.2f} |")
            _nh_rows['ev'].append(f" {r['benchmark']['评价结果']} |")
        if not any((float(getattr(yd, 'heating_energy_kwh', 0) or 0) > 0) for yd in yd_list):
            _nh_rows.pop('nh_heat_elec', None)
        for _k in ('nh_elec', 'nh_heat_elec', 'nh_coeff', 'nh', 'area', 'm2', 'cons', 'base', 'guide', 'ev'):
            if _k in _nh_rows:
                md += "".join(_nh_rows[_k]) + "\n"
        md += "\n"
        _nh_first_bm = _nh_results[0][1].get('benchmark') or {}
        _nh_tpl = non_heating_template(_profile)
        _nh_concl = conclusion_sentence(
            unit_short,
            _nh_tpl.metric_name,
            _nh_tpl.unit,
            [y for y, _ in _nh_results],
            [f"{r['kgce_per_m2']:.2f}" for _, r in _nh_results],
            [(r.get('benchmark') or {}).get('评价结果', '—') for _, r in _nh_results],
            standard_for(_profile, "5.3.1"),
            _nh_first_bm,
        )
        if _nh_concl:
            md += _nh_concl + "\n\n"

        # 5.3.2 常规用能系统单位建筑面积电耗
        md += "### 5.3.2 常规用能系统单位建筑面积电耗\n\n"
        md += render_template_block(electricity_template(_profile))
        # 医疗标准注仅在医疗机构出现，位置固定在「式中」变量段之后、引表句之前。
        if institution_type == 'medical':
            md += MEDICAL_ELECTRICITY_NOTE + "\n\n"
        if area:
            md += (f"{unit_short}{years_short[0]}年-{years_short[-1]}年"
                   f"常规用能系统单位建筑面积电耗指标如表5.{table_no}所示：\n\n")
            md += f"**表5.{table_no} 常规用能系统单位建筑面积电耗**\n\n"
            table_no += 1
            # 转置布局（指标项为行、年份为列；基础行按 chapter5-spec 补齐，2026-09-20）
            cols_elec = {"年耗电量（kWh）": [], "供暖耗电量（kWh）": [], "建筑面积（m²）": [],
                         "单位建筑面积电耗（kWh/m²）": [], "定额标准约束值（kWh/m²）": [], "定额标准基准值（kWh/m²）": [], "定额标准引导值（kWh/m²）": [], "评价结果": []}
            _elec_results = []
            for yd in yd_list:
                r = calc_unit_area_electricity(yd, institution_type=institution_type,
                                               sub_type=st_elec)
                _elec_results.append((yd.year, r))
                cols_elec["年耗电量（kWh）"].append(f"{yd.electricity_kwh:.2f}")
                cols_elec["供暖耗电量（kWh）"].append(f"{float(getattr(yd, 'heating_energy_kwh', 0) or 0):.2f}")
                cols_elec["建筑面积（m²）"].append(f"{r['building_area_m2']:.0f}")
                cols_elec["单位建筑面积电耗（kWh/m²）"].append(f"{r['kwh_per_m2']:.2f}")
                cols_elec["定额标准约束值（kWh/m²）"].append(f"{r['benchmark'].get('约束值', ''):.2f}")
                cols_elec["定额标准基准值（kWh/m²）"].append(f"{r['benchmark'].get('基准值', ''):.2f}")
                cols_elec["定额标准引导值（kWh/m²）"].append(f"{r['benchmark'].get('引导值', ''):.2f}")
                cols_elec["评价结果"].append(str(r['benchmark']['评价结果']))
            if not any((float(getattr(yd, 'heating_energy_kwh', 0) or 0) > 0) for yd in yd_list):
                cols_elec.pop("供暖耗电量（kWh）", None)
            md += "| 统计周期 | " + " | ".join(f"{y}年" for y in years) + " |\n"
            md += "|------|" + "|".join(["------"]*len(years)) + "|\n"
            for name, vals in cols_elec.items():
                md += f"| {name} | " + " | ".join(vals) + " |\n"
            _elec_tpl = electricity_template(_profile)
            _elec_first_bm = (_elec_results[0][1].get('benchmark') or {}) if _elec_results else {}
            _elec_concl = conclusion_sentence(
                unit_short,
                _elec_tpl.metric_name,
                _elec_tpl.unit,
                [y for y, _ in _elec_results],
                [f"{r['kwh_per_m2']:.2f}" for _, r in _elec_results],
                [(r.get('benchmark') or {}).get('评价结果', '—') for _, r in _elec_results],
                standard_for(_profile, "5.3.2"),
                _elec_first_bm,
            )
            if _elec_concl:
                md += _elec_concl + "\n\n"
        md += "\n"

        # 5.3.3 人均综合能耗
        md += "### 5.3.3 人均综合能耗\n\n"
        _pc_tpl = per_capita_template(_profile)
        md += render_template_block(_pc_tpl)
        md += people_composition_sentence(_profile) + "\n\n"
        if has_people:
            _pc_people = [getattr(yd, 'people_count', 0) for yd in yd_list]
            md += annual_people_sentence(unit_short, years, _pc_people, _profile) + "\n\n"
            md += (f"{unit_short}{years_short[0]}年-{years_short[-1]}年"
                   f"人均综合能耗指标如表5.{table_no}所示：\n\n")
            md += f"**表5.{table_no} 人均综合能耗**\n\n"
            table_no += 1
            # 转置布局（指标项为行、年份为列；基础行列按 chapter5-spec 计算过程表，2026-09-20）
            cols_pc = {
                "年耗电量（kWh）": [], "折标系数（kgce/kWh）": [],
                "供热量（GJ）": [], "折标系数（tce/GJ）": [],
                "用汽油量（kg）": [], "折标系数（kgce/kg）": [],
                "天然气量（m³）": [], "折标系数（kgce/m³）": [],
                "综合能耗（tce）": [], "用能人数": [],
                "人均综合能耗（kgce/（p·a））": [],
                "定额标准约束值（kgce/（p·a））": [], "定额标准基准值（kgce/（p·a））": [], "定额标准引导值（kgce/（p·a））": [], "评价结果": [],
            }
            _pc_results = []
            for yd in yd_list:
                r = calc_per_capita_energy(yd, institution_type=institution_type,
                                           sub_type=st_capita)
                _pc_results.append((yd.year, r))
                cols_pc["年耗电量（kWh）"].append(f"{yd.electricity_kwh:.2f}")
                cols_pc["折标系数（kgce/kWh）"].append(f"{yd.get_coefficient('electricity'):g}")
                cols_pc["供热量（GJ）"].append(f"{yd.heating_energy_heat:.2f}")
                cols_pc["折标系数（tce/GJ）"].append(f"{yd.get_coefficient('heat'):g}")
                cols_pc["用汽油量（kg）"].append(f"{yd.transportation_petrol_kg:.2f}")
                cols_pc["折标系数（kgce/kg）"].append(f"{yd.get_coefficient('gasoline'):g}")
                cols_pc["天然气量（m³）"].append(f"{yd.natural_gas_m3:.2f}")
                cols_pc["折标系数（kgce/m³）"].append(f"{yd.get_coefficient('natural_gas'):g}")
                cols_pc["综合能耗（tce）"].append(f"{r['total_kgce']/1000:.2f}")
                cols_pc["用能人数"].append(
                    _fmt_qty(r.get('people_count', yd.people_count))
                )
                cols_pc["人均综合能耗（kgce/（p·a））"].append(f"{r['kgce_per_person']:.2f}")
                cols_pc["定额标准约束值（kgce/（p·a））"].append(f"{r['benchmark'].get('约束值', ''):.2f}")
                cols_pc["定额标准基准值（kgce/（p·a））"].append(f"{r['benchmark'].get('基准值', ''):.2f}")
                cols_pc["定额标准引导值（kgce/（p·a））"].append(f"{r['benchmark'].get('引导值', ''):.2f}")
                cols_pc["评价结果"].append(str(r['benchmark']['评价结果']))
            for _qty, _coeff_key in (("年耗电量（kWh）", "折标系数（kgce/kWh）"),
                                     ("供热量（GJ）", "折标系数（tce/GJ）"),
                                     ("用汽油量（kg）", "折标系数（kgce/kg）"),
                                     ("天然气量（m³）", "折标系数（kgce/m³）")):
                if not any(v.strip() not in ('0.00', '') and float(v.replace(',', '')) > 0 for v in cols_pc[_qty]):
                    cols_pc.pop(_qty, None)
                    cols_pc.pop(_coeff_key, None)
            md += "| 统计周期 | " + " | ".join(f"{y}年" for y in years) + " |\n"
            md += "|------|" + "|".join(["------"]*len(years)) + "|\n"
            for name, vals in cols_pc.items():
                md += f"| {name} | " + " | ".join(vals) + " |\n"
            _pc_concl = conclusion_sentence(
                unit_short,
                _pc_tpl.metric_name,
                _pc_tpl.unit,
                [y for y, _ in _pc_results],
                [r['kgce_per_person'] for _, r in _pc_results],
                [(r.get('benchmark') or {}).get('评价结果', '—') for _, r in _pc_results],
                standard_for(_profile, "5.3.3"),
                [r.get('benchmark') for _, r in _pc_results],
            )
            if _pc_concl:
                md += _pc_concl + "\n\n"
        else:
            md += missing_input_sentence(_profile, "5.3.3") + "\n\n"
        md += "\n"

        # 5.3.4 取水指标（定义/公式/变量/注/结论均由模板合同按机构类型确定性生成）
        _w_tpl = water_template(_profile)
        md += f"### 5.3.4 {_w_tpl.title}\n\n"
        _w_notes = []
        if _profile.water_kind == "medical":
            _w_notes.append(MEDICAL_WATER_NOTE)
        elif _profile.institution_type == "service":
            _w_notes.append(SERVICE_WATER_NOTE)
        md += render_template_block(_w_tpl, notes=_w_notes)
        if _profile.water_kind == "medical":
            if bed_count:
                md += (f"{unit_short}{years_short[0]}年-{years_short[-1]}年"
                       f"单位开放床日用水量指标如表5.{table_no}所示：\n\n")
                md += f"**表5.{table_no} 单位开放床日用水量**\n\n"
                table_no += 1
                # 转置布局（指标项为行、年份为列，2026-09-06）；水对标行为通用值/先进值（引导值无）
                # 2026-10-20 用户定：行名与 4452 式(5) 的变量对齐（W_z / ΣN_i / V_z），
                # 补「全年实际开放床日数（床·日）」行，读者可直接用表内两行复算指标；
                # 单位统一为标准写法 L/（床·日）。
                cols_bed = {
                    "年用水总量（m³）": [],
                    "全年实际开放床日数（床·日）": [],
                    "单位开放床日用水量（L/（床·日））": [],
                    "定额标准先进值（L/（床·日））": [],
                    "定额标准通用值（L/（床·日））": [],
                    "评价结果": [],
                }
                _bed_results = []
                for yd in yd_list:
                    r = calc_water_indicator(yd, institution_type='medical',
                                             bed_count=bed_count, sub_type=st_water)
                    _bed_results.append((yd.year, r))
                    _w = float(r['total_water_m3'] or 0)
                    cols_bed["年用水总量（m³）"].append(
                        f"{_w:.0f}" if _w.is_integer() else f"{_w:.2f}")
                    cols_bed["全年实际开放床日数（床·日）"].append(f"{int(bed_count) * 365}")
                    cols_bed["单位开放床日用水量（L/（床·日））"].append(f"{r['L_per_bed_day']:.2f}")
                    cols_bed["定额标准通用值（L/（床·日））"].append(f"{r['benchmark'].get('约束值', ''):.2f}")
                    cols_bed["定额标准先进值（L/（床·日））"].append(f"{r['benchmark'].get('基准值', ''):.2f}")
                    cols_bed["评价结果"].append(str(r['benchmark']['评价结果']))
                md += "| 统计周期 | " + " | ".join(f"{y}年" for y in years) + " |\n"
                md += "|------|" + "|".join(["------"]*len(years)) + "|\n"
                for name, vals in cols_bed.items():
                    md += f"| {name} | " + " | ".join(vals) + " |\n"
                _bed_concl = conclusion_sentence(
                    unit_short,
                    _w_tpl.metric_name,
                    _w_tpl.unit,
                    [y for y, _ in _bed_results],
                    [r['L_per_bed_day'] for _, r in _bed_results],
                    [(r.get('benchmark') or {}).get('评价结果', '—') for _, r in _bed_results],
                    standard_for(_profile, "5.3.4"),
                    [r.get('benchmark') for _, r in _bed_results],
                    water=True,
                )
                if _bed_concl:
                    md += _bed_concl + "\n\n"
            else:
                # 医院缺床位数：不降级成机关口径，标注待补充（2026-09-05 修复）
                md += missing_input_sentence(_profile, "5.3.4") + "\n\n"
        elif _profile.water_kind == "venue":
            if area:
                md += (f"{unit_short}{years_short[0]}年-{years_short[-1]}年"
                       f"单位建筑面积年取水量指标如表5.{table_no}所示：\n\n")
                md += f"**表5.{table_no} 单位建筑面积年取水量**\n\n"
                table_no += 1
                # 转置布局（指标项为行、年份为列，2026-09-06）
                cols_va = {"取水量（m³）": [], "建筑面积（m²）": [], "单位建筑面积年取水量（L/（m²·a））": [], "评价结果": []}
                _va_results = []
                for yd in yd_list:
                    r = calc_water_indicator(yd, institution_type=institution_type,
                                             building_area=area, sub_type=st_water)
                    _va_results.append((yd.year, r))
                    cols_va["取水量（m³）"].append(f"{r['total_water_m3']:.2f}")
                    cols_va["建筑面积（m²）"].append(f"{area:.0f}")
                    cols_va["单位建筑面积年取水量（L/（m²·a））"].append(f"{r['L_per_area']:.2f}")
                    cols_va["评价结果"].append("—")
                md += "| 统计周期 | " + " | ".join(f"{y}年" for y in years) + " |\n"
                md += "|------|" + "|".join(["------"]*len(years)) + "|\n"
                for name, vals in cols_va.items():
                    md += f"| {name} | " + " | ".join(vals) + " |\n"
                _va_concl = conclusion_sentence(
                    unit_short,
                    _w_tpl.metric_name,
                    _w_tpl.unit,
                    [y for y, _ in _va_results],
                    [r['L_per_area'] for _, r in _va_results],
                    ["—" for _ in _va_results],
                    standard_for(_profile, "5.3.4"),
                    None,
                    water=True,
                )
                if _va_concl:
                    md += _va_concl + "\n\n"
            else:
                md += missing_input_sentence(_profile, "5.3.4") + "\n\n"
        else:
            # 人均口径：教育（高校 / 中小学、幼儿园按标准人数）与党政机关、政务服务中心
            if has_people:
                _w_title = _w_tpl.title
                md += (f"{unit_short}{years_short[0]}年-{years_short[-1]}年"
                       f"{_w_title}指标如表5.{table_no}所示：\n\n")
                md += f"**表5.{table_no} {_w_title}**\n\n"
                table_no += 1
                # 转置布局（指标项为行、年份为列，2026-09-06）；水对标行为先进值/通用值（引导值无）
                # 2026-10-20 用户定：先进值在前、通用值在后（与 4452 表2 列序、莘县样板一致）
                cols_w = {"取水量（m³）": [], "用能人数": [], f"{_w_title}（m³/（人·a））": [], "定额标准先进值（m³/（人·a））": [], "定额标准通用值（m³/（人·a））": [], "评价结果": []}
                _w_results = []
                for yd in yd_list:
                    r = calc_water_indicator(yd, institution_type=institution_type,
                                             sub_type=st_water)
                    _w_results.append((yd.year, r))
                    cols_w["取水量（m³）"].append(f"{r['total_water_m3']:.2f}")
                    cols_w["用能人数"].append(
                        _fmt_qty(r.get('people_count', yd.people_count))
                    )
                    cols_w[f"{_w_title}（m³/（人·a））"].append(f"{r['m3_per_person']:.2f}")
                    cols_w["定额标准通用值（m³/（人·a））"].append(f"{r['benchmark'].get('约束值', ''):.2f}")
                    cols_w["定额标准先进值（m³/（人·a））"].append(f"{r['benchmark'].get('基准值', ''):.2f}")
                    cols_w["评价结果"].append(str(r['benchmark']['评价结果']))
                md += "| 统计周期 | " + " | ".join(f"{y}年" for y in years) + " |\n"
                md += "|------|" + "|".join(["------"]*len(years)) + "|\n"
                for name, vals in cols_w.items():
                    md += f"| {name} | " + " | ".join(vals) + " |\n"
                _w_concl = conclusion_sentence(
                    unit_short,
                    _w_tpl.metric_name,
                    _w_tpl.unit,
                    [y for y, _ in _w_results],
                    [r['m3_per_person'] for _, r in _w_results],
                    [(r.get('benchmark') or {}).get('评价结果', '—') for _, r in _w_results],
                    standard_for(_profile, "5.3.4"),
                    [r.get('benchmark') for _, r in _w_results],
                    water=True,
                )
                if _w_concl:
                    md += _w_concl + "\n\n"
            else:
                md += missing_input_sentence(_profile, "5.3.4") + "\n\n"
        md += "\n"

        # 5.3.5 单位采暖建筑面积供暖能耗（有供暖能耗的项目必写；无供暖跳过）
        from tools.energy_audit.indicators import calc_unit_area_heating_energy
        has_heating = any((getattr(yd, 'heating_energy_heat', 0) or 0) > 0 or
                          (getattr(yd, 'heating_energy_kwh', 0) or 0) > 0 or
                          (getattr(yd, 'heating_energy_gas', 0) or 0) > 0 for yd in yd_list)
        if has_heating:
            # 采暖建筑面积兜底链：data 顶层(load_from_db 聚合) → data['buildings'] 聚合
            # (生产 data.json 权威) → 建筑总面积（2026-09-02 用户确认口径）
            heating_area = ((data.get('heating_area', 0) or 0)
                            or sum(float(b.get('heating_area') or 0)
                                   for b in (data.get('buildings') or []))
                            or area)
            _h_tpl = heating_template(_profile)
            md += "### 5.3.5 单位采暖建筑面积供暖能耗\n\n"
            md += render_template_block(_h_tpl)
            md += (f"{unit_short}{years_short[0]}年-{years_short[-1]}年"
                   f"单位采暖建筑面积供暖能耗指标如表5.{table_no}所示：\n\n")
            md += f"**表5.{table_no} 单位采暖建筑面积供暖能耗**\n\n"
            table_no += 1
            # 转置布局（指标项为行、年份为列；基础行列按 chapter5-spec 计算过程表，2026-09-20）
            cols_h = {
                "供暖电耗（kWh）": [], "电折标系数（kgce/kWh）": [],
                "供热量（GJ）": [], "热力折标系数（tce/GJ）": [],
                "供暖能耗（kgce）": [], "采暖建筑面积（m²）": [],
                "单位采暖建筑面积供暖能耗（kgce/m²）": [],
                "定额标准约束值（kgce/m²）": [], "定额标准基准值（kgce/m²）": [], "定额标准引导值（kgce/m²）": [], "评价结果": [],
            }
            _h_results = []
            for yd in yd_list:
                r = calc_unit_area_heating_energy(yd, heating_area=heating_area,
                                                  institution_type=institution_type,
                                                  sub_type=st_heating)
                _h_results.append((yd.year, r))
                ev = r['benchmark']['评价结果'] if r.get('benchmark') else '—'
                cols_h["供暖电耗（kWh）"].append(f"{float(getattr(yd, 'heating_energy_kwh', 0) or 0):.2f}")
                cols_h["电折标系数（kgce/kWh）"].append(f"{yd.get_coefficient('electricity'):g}")
                cols_h["供热量（GJ）"].append(f"{yd.heating_energy_heat:.2f}")
                cols_h["热力折标系数（tce/GJ）"].append(f"{yd.get_coefficient('heat'):g}")
                cols_h["供暖能耗（kgce）"].append(f"{r['heating_energy_kgce']:.2f}")
                cols_h["采暖建筑面积（m²）"].append(f"{r['heating_area_m2']:.0f}")
                cols_h["单位采暖建筑面积供暖能耗（kgce/m²）"].append(f"{r['kgce_per_m2']:.2f}")
                cols_h["定额标准约束值（kgce/m²）"].append(f"{r['benchmark'].get('约束值', ''):.2f}" if r.get('benchmark') else '—')
                cols_h["定额标准基准值（kgce/m²）"].append(f"{r['benchmark'].get('基准值', ''):.2f}" if r.get('benchmark') else '—')
                cols_h["定额标准引导值（kgce/m²）"].append(f"{r['benchmark'].get('引导值', ''):.2f}" if r.get('benchmark') else '—')
                cols_h["评价结果"].append(str(ev))
            if not any((float(getattr(yd, 'heating_energy_kwh', 0) or 0) > 0) for yd in yd_list):
                cols_h.pop("供暖电耗（kWh）", None)
                cols_h.pop("电折标系数（kgce/kWh）", None)
            if not any((yd.heating_energy_heat or 0) > 0 for yd in yd_list):
                cols_h.pop("供热量（GJ）", None)
                cols_h.pop("热力折标系数（tce/GJ）", None)
            md += "| 统计周期 | " + " | ".join(f"{y}年" for y in years) + " |\n"
            md += "|------|" + "|".join(["------"]*len(years)) + "|\n"
            for name, vals in cols_h.items():
                md += f"| {name} | " + " | ".join(vals) + " |\n"
            _h_concl = conclusion_sentence(
                unit_short,
                _h_tpl.metric_name,
                _h_tpl.unit,
                [y for y, _ in _h_results],
                [r['kgce_per_m2'] for _, r in _h_results],
                [(r.get('benchmark') or {}).get('评价结果', '—') for _, r in _h_results],
                standard_for(_profile, "5.3.5"),
                [r.get('benchmark') for _, r in _h_results],
            )
            if _h_concl:
                md += _h_concl + "\n\n"
            md += "\n"

    # ===== 5.4 建筑能耗基准（复用 indicators.calc_baseline） =====
    md += "## 5.4 建筑能耗基准\n\n"

    # 5.4.1 用量基准
    md += "### 5.4.1 能源资源用量基准\n\n"
    # 原半条规则句已移除：规则段＋逐品种推导由 author 按 chapter5-templates 补写（2026-09-20）
    # 数值表由 calc_baseline 产出（三条规则），author 不重算
    bl = calc_baseline(yd_list) if yd_list else {'usage': {}, 'cost': {}}
    md += f"**表5.{table_no} 能源资源用量基准表**\n\n"
    table_no += 1
    md += "| 能源类型 | 用量基准 | 单位 | 计算方法 |\n"
    md += "|----------|----------|------|----------|\n"
    for label, info in bl.get('usage', {}).items():
        md += f"| {label} | {info['基准值']:.2f} | {info.get('单位', '')} | {info.get('方法', '')} |\n"
    if not bl.get('usage'):
        for code in all_codes:
            vals = [en.get(y, {}).get(code, {}).get('total', 0) for y in years]
            avg = sum(vals) / len(vals) if vals else 0
            c = _coeff_info(code)
            md += f"| {c['name']} | {avg:.2f} | {c['unit']} | 三年均值 |\n"
    md += "\n"

    # 5.4.2 费用基准
    md += "### 5.4.2 能源资源费用基准\n\n"
    if co:
        md += f"**表5.{table_no} 能源资源费用基准表**\n\n"
        md += "| 能源类型 | 费用基准（万元） | 计算方法 |\n"
        md += "|----------|---------------|----------|\n"
        for label, info in bl.get('cost', {}).items():
            md += f"| {label} | {info['基准值']:.2f} | {info.get('方法', '')} |\n"
        if not bl.get('cost'):
            for code in all_codes:
                vals = [co.get(y, {}).get(code, {}).get('total', 0) for y in years]
                avg = sum(vals) / len(vals) if vals else 0
                c = _coeff_info(code)
                md += f"| {c['name']} | {avg:.2f} | 三年均值 |\n"
        md += "\n"
    else:
        md += "（费用数据待用户提供）\n\n"

    # 数值口径统一（2026-10-16）：5.3/5.4 各表的 `.2f` 会把整数写成 `5090273.00`，
    # 与"整数不带小数位、小数两位、禁千分位"（rules.md《3b》）冲突。
    # 这里在输出前统一剥掉整数的零小数尾巴（真小数如 163107.70 / 23.07 原样保留），
    # 比逐个改 50 处 f-string 更稳、也不会漏。
    return _strip_trailing_zeros(md)


# ============================================================
# 图表（matplotlib + graphviz）
# ============================================================

# ============================================================
# 图5.1 能源流向图
# ============================================================
# 引擎：energy_flow_chart_v3 —— 横式层级黑白图，样式与参照包
#   （`energy-audit/scripts/make_flow_figs_v3.py` + references/energy-flow-diagrams.md）一致：
#   白底黑框直角细线、正交主线走线、宋体、纯黑白、图内不画标题（标题交 Word 图注）。
# 数据：**库登记树优先**（ts_energy_flow + ts_energy_flow_level → data.json
#   `energy_flow_trees` → config 同名键）。2026-09-24 之前是"按能源类型+设备类别推断"，
#   终端设备还会退到硬编码默认值（烟台法院图上写"分体式空调"，现场实为冷水机组+多联机+
#   冷却塔+冷冻/冷却泵共 20 台套）——现在以平台登记为准，未登记才降级。
# 降级：① 无库树 → "能源品种 → 用能系统"两层简化图（不编造设备名）；
#       ② 全新引擎异常 → 旧 graphviz 实现（`energy_flow_chart.py`，保留不删）。
# 契约：产物恒为 charts/energy_flow.png（装配链/图号断言不感知本次改造）。

_FLOW_TAXONOMY = {
    # 降级图口径：与平台"电力流向图（限定版）"等模板同源的两层分类（能源品种 → 用能系统）
    'electricity': ['照明和插座用电', '空调用电', '动力用电', '特殊用电'],
    'water': ['生活用水', '生态用水'],
    'natural_gas': ['厨房用气'],
    'heat': ['供暖用热'],
    'gasoline': ['公务用车用油'],
    'diesel': ['公务用车用油'],
}

# chapter5_agent 标准 key → 流向图 key（旧 graphviz 兜底用）
_FLOW_KEY_MAP = {
    'electricity': 'electricity_kwh',
    'water': 'water_m3',
    'natural_gas': 'natural_gas_m3',
    'heat': 'heating_energy_heat_gj',
    'gasoline': 'petrol_kg',
    'diesel': 'diesel_kg',
}


def _flow_trees_from_config(config: dict) -> list:
    """库登记流向树（data.json → config.energy_flow_trees）；无 → []"""
    trees = config.get('energy_flow_trees') or []
    return [t for t in trees if isinstance(t, dict) and (t.get('name') or '').strip()]


def _fallback_flow_trees(en: dict) -> list:
    """无库树时的两层简化图：能源品种 → 用能系统（只用品类分类，不编造设备名）。"""
    codes = set()
    for y_data in (en or {}).values():
        codes.update((y_data or {}).keys())
    trees, seen = [], set()
    for code in sorted(codes, key=lambda c: _MAJOR_ORDER.index(_normalize_energy_code(c))
                       if _normalize_energy_code(c) in _MAJOR_ORDER else 99):
        std = _normalize_energy_code(code)
        systems = _FLOW_TAXONOMY.get(std)
        if not systems or std in seen:
            continue
        seen.add(std)
        trees.append({
            'name': _coeff_info(code)['name'],
            'children': [{'name': s, 'children': []} for s in systems],
        })
    return trees


def _generate_flow_diagram(en: dict, config: dict, output_dir: str) -> str:
    """5.1 能源资源流向图。库树优先 → 两层简化 → 旧 graphviz。全部失败返回 ''。"""
    trees = _flow_trees_from_config(config) or _fallback_flow_trees(en)
    if trees:
        try:
            from tools.energy_audit.energy_flow_chart_v3 import draw_energy_flow_forest
            path = draw_energy_flow_forest(
                trees,
                unit_name=config.get('unit_name', ''),
                out_path=os.path.join(output_dir, 'energy_flow.png'),
            )
            if path and os.path.exists(path):
                return path
        except Exception:
            pass
    return _generate_flow_diagram_graphviz(en, config, output_dir)


def _generate_flow_diagram_graphviz(en: dict, config: dict, output_dir: str) -> str:
    """兜底（保留不删）：旧 graphviz"能源类型+设备类别"三层推断图。失败返回 ''。"""
    try:
        from tools.energy_audit.energy_flow_chart import draw_energy_flow_diagram
    except Exception:
        return ''
    codes = set()
    for y_data in en.values():
        codes.update(y_data.keys())
    flow_keys = []
    for c in sorted(codes):
        fk = _FLOW_KEY_MAP.get(_normalize_energy_code(c))
        if fk and fk not in flow_keys:
            flow_keys.append(fk)
    if not flow_keys:
        return ''
    try:
        return draw_energy_flow_diagram(
            energy_types=flow_keys,
            equipment=config.get('equipment') or None,
            unit_name=config.get('unit_name', ''),
            output_path=os.path.join(output_dir, 'energy_flow'),
        )
    except Exception:
        return ''


def _generate_total_bar_chart(years, totals, name_cn, unit, output_dir, fname) -> bool:
    """三年总量对比柱状图（正式报告 图5.N  Y1年-Y3年总XX量）。"""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        setup_chart_font(plt)
    except ImportError:
        return False
    y_labels = [str(y)[:4] for y in years]
    fig, ax = plt.subplots(figsize=(7, 4))
    bars = ax.bar(y_labels, totals, color='#4C8BF5', width=0.5)
    for b, v in zip(bars, totals):
        # 0 值代表“该年未统计/无独立计量”，柱顶标“—”而不是 0.00，避免读成零消耗
        label = f'{v:.2f}' if v > 0 else '—'
        ax.text(b.get_x() + b.get_width() / 2, b.get_height(), label,
                ha='center', va='bottom', fontsize=9)
    ax.set_title(chart_text(f'{y_labels[0]}年-{y_labels[-1]}年总{name_cn}量（单位：{unit}）'))
    ax.grid(True, alpha=0.3, axis='y')
    from matplotlib.ticker import FuncFormatter
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _pos: f'{v:.0f}'))  # 2026-10-09 禁用科学计数法（1e6）：固定输出完整数字，与柱顶标注口径一致
    ax.tick_params(axis='y', labelsize=9)
    from matplotlib.ticker import FuncFormatter
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _pos: f'{v:.0f}'))  # 2026-10-09 禁用科学计数法（1e6）：固定输出完整数字，与柱顶标注口径一致
    ax.tick_params(axis='y', labelsize=9)
    fig.savefig(os.path.join(output_dir, fname), dpi=150, bbox_inches='tight', facecolor='white')
    plt.close(fig)
    return True


def _generate_monthly_grouped_bar(years, series_map, name_cn, unit, output_dir, fname) -> bool:
    """三年逐月分组柱状图（正式报告 图5.N  Y1年-Y3年逐月XX量）。"""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        import numpy as np
        setup_chart_font(plt)
    except ImportError:
        return False
    months_cn = ['1月', '2月', '3月', '4月', '5月', '6月', '7月', '8月', '9月', '10月', '11月', '12月']
    y_labels = [str(y)[:4] for y in years]
    x = np.arange(12)
    n = max(len(years), 1)
    width = 0.8 / n
    fig, ax = plt.subplots(figsize=(12, 4.5))
    for i, y in enumerate(years):
        vals = [float(v or 0) for v in (series_map.get(y) or [0] * 12)[:12]]
        ax.bar(x + (i - (n - 1) / 2) * width, vals, width, label=f'{str(y)[:4]}年')
    ax.set_xticks(x)
    ax.set_xticklabels(months_cn)
    ax.legend()
    ax.set_title(chart_text(f'{y_labels[0]}年-{y_labels[-1]}年逐月{name_cn}量（单位：{unit}）'))
    ax.grid(True, alpha=0.3, axis='y')
    fig.savefig(os.path.join(output_dir, fname), dpi=150, bbox_inches='tight', facecolor='white')
    plt.close(fig)
    return True


def _type_tce_3y(en: dict, years: list, code: str) -> float:
    """某能源类型三年折标煤量(tce)。heat 系数 0.03412 已为 tce/GJ 量纲，×1000 转 kgce 统一口径。"""
    c = _coeff_info(code)
    std = _normalize_energy_code(code)
    coeff = c['coeff'] * 1000 if std == 'heat' else c['coeff']
    return sum(
        float(en.get(y, {}).get(code, {}).get('total', 0) or 0) for y in years
    ) * coeff / 1000


# 主要能源小节固定顺序（对齐正式报告 5.2：电→水→气→热→油）
_MAJOR_ORDER = ['electricity', 'water', 'natural_gas', 'heat', 'gasoline', 'diesel']

CHAPTER5_MANIFEST_NAME = "chapter5_figures.json"
CHAPTER5_MANIFEST_SCHEMA = 1


class ChartGenerationError(RuntimeError):
    """第5章图表未全部生成时抛出；不得留下可被装配误用的清单。"""


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest_path(config: dict, output_dir: str) -> str:
    explicit = str(config.get("chapter5_manifest_path") or "").strip()
    if explicit:
        return os.path.abspath(explicit)
    return os.path.join(os.path.dirname(os.path.abspath(output_dir)),
                        CHAPTER5_MANIFEST_NAME)


def _display_src(path: str, project_dir: str) -> str:
    path = os.path.abspath(path)
    try:
        rel = os.path.relpath(path, project_dir)
    except ValueError:
        return path.replace("\\", "/")
    if rel == ".." or rel.startswith("../") or rel.startswith("..\\"):
        return path.replace("\\", "/")
    return rel.replace("\\", "/")


def _atomic_json_write(path: str, payload: dict):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".", suffix=".tmp",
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


def load_chapter5_manifest(config: dict, output_dir: str) -> dict:
    path = _manifest_path(config, output_dir)
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        manifest = json.load(f)
    return manifest if isinstance(manifest, dict) else {}


def _known_chart_files(output_dir: str) -> list:
    """只列出第5章生成器拥有的文件，绝不递归清理 charts/。"""
    names = []
    patterns = (
        re.compile(r"^energy_flow\.png$"),
        re.compile(r"^chart_.+_(?:total|monthly)\.png$"),
        re.compile(r"^cost_pie_\d{4}\.png$"),
    )
    for name in os.listdir(output_dir):
        if any(p.match(name) for p in patterns):
            names.append(os.path.join(output_dir, name))
    return names


def _classify_energy_types(en: dict, years: list):
    """主要/次要能源分类（对齐正式报告 5.2 小节划分）：
    主要 = 折标能耗占比≥5% 或 水；其余归"其他用能分析"。
    返回 (major_codes, minor_codes)，major 按固定顺序电→水→气→热→油。"""
    all_codes = set()
    for y_data in en.values():
        all_codes.update(y_data.keys())
    type_tce = {code: _type_tce_3y(en, years, code) for code in all_codes}
    total_tce_all = sum(type_tce.values()) or 1
    major_codes, minor_codes = [], []
    for code in sorted(all_codes):
        std = _normalize_energy_code(code)
        if std == 'water' or (type_tce.get(code, 0) / total_tce_all >= 0.05):
            major_codes.append(code)
        else:
            minor_codes.append(code)
    major_codes.sort(key=lambda c: _MAJOR_ORDER.index(_normalize_energy_code(c))
                     if _normalize_energy_code(c) in _MAJOR_ORDER else 99)
    return major_codes, minor_codes


# ============================================================
# 费用占比饼图查色表（2026-10-08 用户定，唯一权威）
# ============================================================
# 颜色按**品种固定**，不得按品种出现顺序取色 —— 否则同一种能源在不同年份/
# 不同报告里会换色（实测：山东省立医院东院区 2023 热费=红、中医医院 2024 热费=橙、
# 用户截图中电费变蓝）。用户指定采用"第三张图"那套配色：
#   电费=蓝、供暖费/热费=绿、水费=橙、天然气费=紫、汽油费=黄、柴油等其他=灰。
COST_PIE_COLOR_MAP = (
    ('电', '#4472C4'),      # 蓝
    ('热', '#70AD47'),      # 绿（热费）
    ('供暖', '#70AD47'),    # 绿（供暖费）
    ('水', '#ED7D31'),      # 橙
    ('天然气', '#9C6BD6'),  # 紫
    ('燃气', '#9C6BD6'),    # 紫
    ('汽油', '#FFC000'),    # 黄
    ('油', '#FFC000'),      # 黄（"油费"等）
    ('柴油', '#A5A5A5'),    # 灰
)
COST_PIE_COLOR_FALLBACK = ('#A5A5A5', '#5B9BD5', '#ED7D31', '#70AD47', '#FFC000')


def cost_pie_colors(names) -> list:
    """按品种名查固定颜色；同一张图内不重复取色（防两个品种撞色）。"""
    used, picked = set(), []
    all_colors = COST_PIE_COLOR_FALLBACK + tuple(c for _, c in COST_PIE_COLOR_MAP)
    for name in names:
        s = str(name or '')
        color = ''
        for key, val in COST_PIE_COLOR_MAP:
            if key in s and val not in used:
                color = val
                break
        if not color:
            color = next((c for c in all_colors if c not in used), '#A5A5A5')
        used.add(color)
        picked.append(color)
    return picked


def generate_charts(data: dict, config: dict,
                    output_dir: str = './charts') -> dict:
    """生成第5章全部图表：
    - energy_flow.png（5.1 流向图）
    - chart_{code}_total.png（各能源类型三年总量柱，5.2）
    - chart_{code}_monthly.png（各能源类型三年逐月分组柱，有月度数据才画）
    - cost_pie_{year}.png（各年费用占比饼图，5.2 费用节）

    返回并原子写入 `chapter5_figures.json`。单张预期图失败时保留该图号与
    图注，条目写 `status=missing` + `reason`，其余图继续生成；装配器据此写
    可见“暂缺”，不会误用旧图或可疑图。
    """
    os.makedirs(output_dir, exist_ok=True)
    en = data.get('energy_data', {})
    years = sorted(en.keys())
    manifest_path = _manifest_path(config, output_dir)
    if os.path.exists(manifest_path):
        os.unlink(manifest_path)

    # 第5章图表目录只清理本生成器拥有的命名，其他附件/图片原样保留。
    for path in _known_chart_files(output_dir):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass

    if not years:
        manifest = {
            "schema_version": CHAPTER5_MANIFEST_SCHEMA,
            "batch_id": uuid.uuid4().hex,
            "figures": [],
        }
        _atomic_json_write(manifest_path, manifest)
        return manifest

    figures = []

    def add_figure(kind: str, caption: str, filename: str,
                   energy_code: str = "", year: str = ""):
        figures.append({
            "figure_no": f"5.{len(figures) + 1}",
            "caption": caption,
            "src": filename,
            "kind": kind,
            "energy_code": energy_code,
            "year": str(year)[:4],
        })

    def mark_missing(filename: str, reason: str):
        for item in figures:
            if item.get("src") == filename:
                item.update({
                    "status": "missing",
                    "reason": str(reason),
                    "src": "",
                    "sha256": "",
                })
                return

    add_figure("energy_flow", "图5.1 能源资源流向图", "energy_flow.png")

    major_codes, _minor = _classify_energy_types(en, years)
    y1, y3 = str(years[0])[:4], str(years[-1])[:4]
    for code in major_codes:
        c = _coeff_info(code)
        title_name = _TITLE_NAME.get(_normalize_energy_code(code), c['name'])
        add_figure(
            "total",
            f"图5.{len(figures) + 1} {y1}年-{y3}年总用{title_name}量（单位：{c['unit']}）",
            f"chart_{code}_total.png",
            energy_code=code,
        )
        has_monthly = any(
            any(float(v or 0) > 0
                for v in (en.get(y, {}).get(code, {}).get('monthly', []) or []))
            for y in years
        )
        if has_monthly:
            add_figure(
                "monthly",
                f"图5.{len(figures) + 1} {y1}年-{y3}年逐月用{title_name}量（单位：{c['unit']}）",
                f"chart_{code}_monthly.png",
                energy_code=code,
            )

    co = data.get('cost_data', {})
    cost_years = []
    for y in years:
        # 费用占比饼图只在该年有 ≥2 类费用时才有意义（单品种为满圆 100%，无信息量）
        positive_costs = [
            entry for entry in (co.get(y) or {}).values()
            if float((entry or {}).get('total', 0) or 0) > 0
        ]
        if len(positive_costs) >= 2:
            cost_years.append(y)
            add_figure(
                "cost_pie",
                f"图5.{len(figures) + 1} {str(y)[:4]}年能源费用占比",
                f"cost_pie_{str(y)[:4]}.png",
                year=str(y),
            )

    try:
        # 5.1 能源资源流向图
        try:
            flow_path = _generate_flow_diagram(en, config, output_dir)
            if not flow_path or not os.path.isfile(flow_path):
                mark_missing("energy_flow.png", "能源资源流向图生成失败")
        except Exception as exc:
            mark_missing("energy_flow.png", f"能源资源流向图生成失败: {exc}")

        # 5.2 各能源类型：总量柱 + 逐月分组柱
        for code in major_codes:
            c = _coeff_info(code)
            totals = []
            series_map = {}
            has_monthly = False
            for y in years:
                info = en.get(y, {}).get(code, {})
                totals.append(float(info.get('total', 0) or 0))
                monthly = info.get('monthly', [0] * 12) or []
                series_map[y] = monthly
                has_monthly = has_monthly or any(float(v or 0) > 0 for v in monthly)
            total_name = f'chart_{code}_total.png'
            try:
                total_ok = _generate_total_bar_chart(
                    years, totals, c['name'], c['unit'], output_dir,
                    total_name)
            except Exception as exc:
                total_ok = False
                total_reason = f"{c['name']}总量图生成失败: {exc}"
            else:
                total_reason = f"{c['name']}总量图生成失败"
            if not total_ok:
                mark_missing(total_name, total_reason)
            if has_monthly:
                monthly_name = f'chart_{code}_monthly.png'
                try:
                    monthly_ok = _generate_monthly_grouped_bar(
                        years, series_map, c['name'], c['unit'], output_dir,
                        monthly_name)
                except Exception as exc:
                    monthly_ok = False
                    monthly_reason = f"{c['name']}逐月图生成失败: {exc}"
                else:
                    monthly_reason = f"{c['name']}逐月图生成失败"
                if not monthly_ok:
                    mark_missing(monthly_name, monthly_reason)

        # 能源费用占比饼图（每年一张，正式报告 5.2 费用分析节）
        if cost_years:
            try:
                import matplotlib
                matplotlib.use('Agg')
                import matplotlib.pyplot as plt
                setup_chart_font(plt)
            except Exception as exc:
                for y in cost_years:
                    mark_missing(
                        f'cost_pie_{str(y)[:4]}.png',
                        f"费用饼图生成失败: matplotlib 不可用或初始化失败: {exc}",
                    )
                cost_years = []
            for y in cost_years:
                pie_name = f'cost_pie_{str(y)[:4]}.png'
                fig = None
                try:
                    labels, values = [], []
                    for code, entry in (co.get(y) or {}).items():
                        v = float(entry.get('total', 0) or 0)
                        if v > 0:
                            label = entry.get('name') or _coeff_info(code)['name'] + '费'
                            labels.append(label)
                            values.append(v)
                    fig, ax = plt.subplots(figsize=(4.6, 3.9))
                    total = sum(values) or 1.0
                    outer = [lab if 100.0 * v / total >= 5 else ''
                             for lab, v in zip(labels, values)]
                    wedges, _t_out, _t_in = ax.pie(
                        values, labels=outer, colors=cost_pie_colors(labels),
                        startangle=90, counterclock=False,
                        labeldistance=1.05, pctdistance=0.62,
                        textprops={'fontsize': 8.5},
                        autopct=lambda p: (f'{p:.1f}%' if p >= 5 else ''),
                        wedgeprops={'linewidth': 0.5, 'edgecolor': 'white'})
                    small = []
                    for i, (lab, v) in enumerate(zip(labels, values)):
                        pct = 100.0 * v / total
                        if pct < 5:
                            ang = math.radians(
                                (wedges[i].theta1 + wedges[i].theta2) / 2.0
                            )
                            small.append([lab, pct, ang])
                    if small:
                        small.sort(key=lambda r: math.sin(r[2]), reverse=True)
                        ys = [1.05 * math.sin(r[2]) for r in small]
                        for k in range(1, len(ys)):
                            if ys[k - 1] - ys[k] < 0.26:
                                ys[k] = ys[k - 1] - 0.26
                        for (lab, pct, ang), ty in zip(small, ys):
                            tx = 1.22 if math.cos(ang) >= 0 else -1.22
                            ax.annotate(
                                f'{lab} {pct:.1f}%',
                                xy=(0.9 * math.cos(ang), 0.9 * math.sin(ang)),
                                xytext=(tx, ty),
                                ha='left' if tx > 0 else 'right',
                                va='center', fontsize=8,
                                annotation_clip=False,
                                arrowprops=dict(
                                    arrowstyle='-', lw=0.6, color='#808080'))
                    ax.set_title(
                        chart_text(f'{str(y)[:4]}年能源费用占比'),
                        fontsize=11)
                    fig.savefig(
                        os.path.join(output_dir, pie_name),
                        dpi=150, bbox_inches='tight', facecolor='white')
                except Exception as exc:
                    mark_missing(pie_name, f"费用饼图生成失败: {exc}")
                finally:
                    if fig is not None:
                        plt.close(fig)
    except Exception as exc:
        if os.path.exists(manifest_path):
            os.unlink(manifest_path)
        if isinstance(exc, ChartGenerationError):
            raise
        raise ChartGenerationError(f"第5章图表生成失败: {exc}") from exc

    project_dir = os.path.dirname(manifest_path)
    for item in figures:
        if item.get("status") == "missing":
            continue
        path = os.path.join(output_dir, item["src"])
        if not os.path.isfile(path):
            item.update({
                "status": "missing",
                "reason": f"预期图表生成失败或不存在: {item['caption']}",
                "src": "",
                "sha256": "",
            })
            continue
        item["status"] = "available"
        item["src"] = _display_src(path, project_dir)
        item["sha256"] = _sha256_file(path)

    manifest = {
        "schema_version": CHAPTER5_MANIFEST_SCHEMA,
        "batch_id": uuid.uuid4().hex,
        "figures": figures,
    }
    _atomic_json_write(manifest_path, manifest)
    return manifest


# ============================================================
# 主流程
# ============================================================

def generate(config: dict, output_path: str | None = None,
             skip_charts: bool = False) -> str:
    # 加载
    if config.get('manual'):
        data = load_from_user(config)
    else:
        data = load_from_db(config)

    if not data['energy_data']:
        print("[WARN] 无能耗数据，请检查数据库或提供手动数据")
        return ""

    # 图表
    chart_dir = config.get('chart_dir', './charts')
    manifest = load_chapter5_manifest(config, chart_dir)
    if not skip_charts:
        manifest = generate_charts(data, config, chart_dir)

    # Markdown
    md = generate_chapter5_md(data, config, manifest)

    if output_path:
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(md)
        print(f"Saved: {output_path} ({len(md)} chars)")

    return md


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', help='JSON config path')
    parser.add_argument('--project-id', type=int)
    parser.add_argument('--customer-id', type=int)
    parser.add_argument('--year-start', type=int, default=2022)
    parser.add_argument('--year-end', type=int, default=2024)
    parser.add_argument('--building-area', type=float, default=0)
    parser.add_argument('--people-count', type=int, default=1)
    parser.add_argument('--unit-name', default='被审计单位')
    parser.add_argument('--output', default='chapter5_output.md')
    parser.add_argument('--chart-dir', default='./charts')

    args = parser.parse_args()
    if args.config:
        with open(args.config, encoding="utf-8") as f:
            config = json.load(f)
    else:
        config = {
            'project_id': args.project_id,
            'customer_id': args.customer_id,
            'year_start': args.year_start,
            'year_end': args.year_end,
            'building_area': args.building_area,
            'people_count': args.people_count,
            'unit_name': args.unit_name,
            'chart_dir': args.chart_dir,
        }

    md = generate(config, args.output)
    print(f"Done: {len(md)} chars")


if __name__ == '__main__':
    main()
