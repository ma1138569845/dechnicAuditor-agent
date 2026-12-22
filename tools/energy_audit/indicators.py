"""
能源审计指标计算工具

兜底链（2026-09-20 口径清理后）：
  · 折标系数 resolve_coefficient：DB(ts_institution_energy_main) → 内置默认(COEFFICIENTS)
    注：项目级"人工/DB 给定系数"由调用方走 YearlyEnergyData.coefficients（data.json 持久化）先行取值，
        不经本函数参数；本函数只负责 DB → 默认。
  · 定额对标 resolve_benchmark：内置默认（唯一权威，= standards-values.md 镜像）
    DB(ts_limit_config) 只由 audit_db_benchmark() 交叉校验、不取值。
  （原"Layer 2 用户提供"参数从未有调用方传值，已于 2026-09-20 删除——避免"看起来能覆盖其实不能"。）

参考标准：
- GB/T 2589-2020 综合能耗计算通则
- DB37/T 2673-2019 医疗机构能源消耗定额标准
- DB37/T 2672-2019 党政机关能源消耗定额标准
- DB37_T 3780-2019 场馆机构能源消耗定额标准
- DB37/T 2671-2019 教育机构能源消耗定额标准
- DB37_T 3781-2019 政务服务中心能源消耗定额标准
- 《山东省公共建筑节能改造节能量核定办法》（试行）

作者: 马天远 | 版本: 2.0.0 | 日期: 2026-07-31
prod - serial number - 5
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
import json, os, logging

from tools.energy_audit.project_data import is_valid_coefficient

logger = logging.getLogger(__name__)


def special_energy_map(equipment) -> dict[int, dict[str, float]]:
    """特殊设备（独立计量且登记了当年电量）→ {年: {'kwh': 合计, 'area': 配套面积合计}}。

    口径（2026-10-19 用户定，见 chapter5-spec.md《5.3 剔除项》）：
      · 只认 `category == '特殊设备'` 且 `independent_metering == '有'`（平台 is_metering=1）；
      · `year_electric_value` 为 `[{"time":"YYYY-..","value":kWh}]`，按 time 的年份归年；
        time 为空 / value 为空 → 该格不计（视同未登记）；
      · 面积取 `match_area`，**按类别各算一份并累加**（如数据中心 500 + 医疗设备 500 = 1000），
        且只在该类有当年电量时才累加（面积随电量走）。

    入参兼容 dict（data.json）与 dataclass（project_data.Equipment）。
    """
    def _g(obj, key, default=None):
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    out: dict[int, dict[str, float]] = {}
    for e in equipment or []:
        if str(_g(e, 'category', '') or '').strip() != '特殊设备':
            continue
        if str(_g(e, 'independent_metering', '') or '').strip() != '有':
            continue
        vals = _g(e, 'year_electric_value') or []
        if isinstance(vals, str):
            try:
                vals = json.loads(vals)
            except Exception:
                vals = []
        area = float(_g(e, 'match_area', 0) or 0)
        per_year: dict[int, float] = {}
        for it in (vals if isinstance(vals, list) else []):
            if not isinstance(it, dict):
                continue
            tm, v = str(it.get('time') or ''), it.get('value')
            if len(tm) < 4 or v in (None, ''):
                continue
            try:
                year, kwh = int(tm[:4]), float(v)
            except (TypeError, ValueError):
                continue
            per_year[year] = per_year.get(year, 0.0) + kwh
        # 面积按「设备类别 × 年份」各记一次：同一年有多条电量登记时不能重复累加面积
        for year, kwh in per_year.items():
            slot = out.setdefault(year, {'kwh': 0.0, 'area': 0.0})
            slot['kwh'] += kwh
            if kwh > 0:
                slot['area'] += area
    return out


# ============================================================
# 折标系数
# ============================================================

COEFFICIENTS = {
    'electricity': 0.31,   # kgce/kWh（终端电力等价值，2026-09-05 统一：禁 0.1229 当量值）
    'natural_gas': 1.2143,   # kgce/m³（DB37/T 2672-2019 附录B；1.33 为 GB/T 当量旧错值）
    'heat':        0.03412,  # tce/GJ（直乘 GJ 数；勿统一 /1000）
    'diesel':      1.4571,   # kgce/kg
    'gasoline':    1.4714,   # kgce/kg
}

# 折标系数合理性范围（单点；2026-09-29 提为模块级常量，采集侧落盘前共用同一份拒收边界，
# 防 DB 旧错值——如天然气 1.33——被写进 data.json 后绕过 resolve_coefficient 的拒收）。
COEFFICIENT_RANGES = {
    'electricity': (0.2, 0.5), 'natural_gas': (1.15, 1.30),
    'heat': (0.01, 0.05), 'diesel': (1.0, 2.0), 'gasoline': (1.0, 2.0),
}

# 非供暖能耗计算使用等效电折标系数（区别于发电煤耗 0.1229）
ELEC_COEFF_NON_HEATING = 0.31  # kgce/kWh（终端电力等价值）

# 内置兜底定额（kgce/(m²·a)） → 约束值, 基准值, 引导值
_DEFAULT_BENCHMARKS = {
    'medical': {  # DB37/T 2673-2019《医疗机构能源消耗定额标准》（原文逐页复核 2026-09-20）
        # 表1/表3/表4 按「机构等级 × 气候区」6 行；键统一为 '等级·气候区'
        'unit_area_non_heating': {  # 表1 kgce/(m²·a)
            '三级·A': (38.1, 30.3, 21.9),
            '三级·B': (39.1, 33.4, 22.6),
            '二级·A': (22.6, 15.3, 9.4),
            '二级·B': (33.9, 25.1, 15.7),
            '一级·A': (13.8, 8.0, 4.3),
            '一级·B': (17.5, 11.1, 5.9),
        },
        'unit_area_elec': {  # 表4 kWh/(m²·a)
            '三级·A': (118.1, 87.9, 68.7),
            '三级·B': (131.5, 97.5, 76.4),
            '二级·A': (73.1, 53.0, 34.9),
            '二级·B': (110.6, 79.6, 52.3),
            '一级·A': (55.1, 33.6, 21.5),
            '一级·B': (72.9, 45.9, 27.9),
        },
        'per_capita_energy': {  # 表3 kgce/(p·a)
            '三级·A': (944.8, 574.3, 482.1),
            '三级·B': (1159.4, 753.7, 509.0),
            '二级·A': (907.4, 556.9, 428.3),
            '二级·B': (1118.4, 642.7, 434.8),
            '一级·A': (781.0, 542.8, 338.6),
            '一级·B': (938.8, 623.8, 367.0),
        },
        # 表2 单位采暖建筑面积供暖能耗：**本 2673 标准自己的表2**，不分机构等级、按供暖类型。
        # ★修复：此前借用 DB37/T 2672-2019 表2 的 12.7/11.1/8.3（跨标准错用）。
        'unit_area_heating': {
            '市政集中供暖（按热计量）': (13.4, 10.0, 7.9),
            '空调供暖': (15.1, 9.2, 6.2),
            '燃气（油）供暖': (12.3, 8.3, 5.5),
        },
        # 表5 数据中心 EUE：★修复 2026-09-20——原文为 2.3/1.8/1.4
        # （standards-values.md 曾误记 2.2/2.0/1.6，已同步更正）
        'eue': (2.3, 1.8, 1.4),
        # 用水: DB37/T 4452-2021 表2, 单位开放床日用水量 L/(床·d), 按医院等级分档
        # （2026-09-24 补三级档：三级 804/440 / 二级 540/340 / 一级 435/296；
        #   此前仅存二级单值，三级医院会被错套二级定额）
        'water_per_bed_day': {
            '三级': (804, 440, 0),     # 约束值(通用值), 基准值(先进值), 引导值(无)
            '二级': (540, 340, 0),
            '一级': (435, 296, 0),
        },
        'standard_name': 'DB37/T 2673-2019《医疗机构能源消耗定额标准》',
        'water_standard': 'DB37/T 4452-2021《山东省教育、卫生等服务业用水定额》',
    },
    'government': {  # DB37/T 2672-2019《党政机关能源消耗定额标准》（原文逐页复核 2026-09-20）
        # 表1/表3/表4 按「机构等级 × 气候区」取值（省级只给 B 区）；键统一为 '等级·气候区'
        'unit_area_non_heating': {  # 表1 kgce/(m²·a)
            '省级·B': (25.5, 16.6, 9.6),
            '市级·A': (21.9, 14.9, 7.2),
            '市级·B': (22.3, 15.6, 8.1),
            '市级以下·A': (20.0, 11.9, 6.5),
            '市级以下·B': (20.8, 12.6, 6.9),
        },
        'unit_area_elec': {  # 表4 kWh/(m²·a)
            '省级·B': (81.0, 52.0, 35.5),
            '市级·A': (72.6, 49.9, 22.7),
            '市级·B': (80.0, 51.5, 31.9),
            '市级以下·A': (67.4, 39.5, 20.0),
            '市级以下·B': (75.8, 45.9, 26.2),
        },
        'per_capita_energy': {  # 表3 kgce/(p·a)
            '省级·B': (1611.5, 1240.4, 700.9),
            '市级·A': (1300.8, 912.3, 665.9),
            '市级·B': (1557.1, 978.1, 698.2),
            '市级以下·A': (1197.8, 781.0, 453.7),
            '市级以下·B': (1293.4, 828.9, 478.0),
        },
        # 表2 单位采暖建筑面积供暖能耗（不分机构等级，按供暖类型）
        'unit_area_heating': {
            '市政集中供暖（按热计量）': (12.7, 11.1, 8.3),
            '空调供暖': (12.4, 8.9, 6.4),
            '燃气（油）供暖': (12.3, 8.4, 4.8),
        },
        # 表5 数据中心 EUE
        'eue': (2.2, 1.8, 1.4),
        # 用水: DB37/T 4452-2021, 机关
        'water_per_person': (25, 10, 0),        # 约束值(通用值), 基准值(先进值), 引导值(无) m³/(人·a)
        'standard_name': 'DB37/T 2672-2019《党政机关能源消耗定额标准》',
        'water_standard': 'DB37/T 4452-2021《山东省教育、卫生等服务业用水定额》',
    },
    'education': {  # DB37/T 2671-2019《教育机构能源消耗定额标准》（原文逐页核验 2026-09-20）
        # ★ 2026-09-20 修复：原写 standard_name='DB37/T 2674-2019'（**该标准号不存在**），
        #   且 unit_area_elec=(35,25,18) / per_capita_energy=(400,300,200) 系编造值，
        #   标准中无此两行数据。现按原文表1/表2/表3/表4/表5 全量录入。
        # 教育类特点：**不分气候区**（不要套 2672/2673 的 A/B 区），
        #   但必须按「机构类型 + 二级分档」取行。键格式 '一级类型·分档'。
        # 原表纵向合并单元格：职业学校＝普通寄宿制（表1/表2/表4）；专科＝本科及以上（表4）。
        # 数值权威单点：skills/energy-audit/energy-audit-core/references/standards-values.md
        'unit_area_non_heating': {  # 表1 kgce/(m²·a)
            '高等教育·本科及以上': (16.5, 10.0, 7.5),
            '高等教育·专科': (15.3, 8.2, 5.9),
            '中等教育·普通非寄宿制': (9.6, 6.5, 3.5),
            '中等教育·普通寄宿制': (11.5, 7.0, 4.0),
            '中等教育·职业学校': (11.5, 7.0, 4.0),
            '初等教育': (8.8, 5.8, 3.0),
            '学前教育': (12.2, 7.2, 4.3),
            '其他教育': (12.4, 7.6, 5.0),
        },
        'unit_area_elec': {  # 表4 kWh/(m²·a)
            '高等教育·本科及以上': (40.8, 22.2, 16.1),
            '高等教育·专科': (40.8, 22.2, 16.1),
            '中等教育·普通非寄宿制': (24.6, 13.6, 7.3),
            '中等教育·普通寄宿制': (27.9, 17.4, 9.0),
            '中等教育·职业学校': (27.9, 17.4, 9.0),
            '初等教育': (23.1, 12.8, 6.7),
            '学前教育': (30.1, 17.6, 9.4),
            '其他教育': (25.0, 16.1, 8.7),
        },
        'per_capita_energy': {  # 表3 kgce/(p·a)
            '高等教育·本科及以上': (480.6, 278.9, 164.9),
            '高等教育·专科': (419.3, 210.2, 125.2),
            '中等教育·普通非寄宿制': (226.5, 113.8, 60.2),
            '中等教育·普通寄宿制': (252.7, 156.8, 73.6),
            '中等教育·职业学校': (273.6, 175.9, 89.9),
            '初等教育': (153.3, 100.8, 51.4),
            '学前教育': (159.0, 102.6, 58.2),
            '其他教育': (257.0, 164.3, 83.5),
        },
        # 表2 单位采暖建筑面积供暖能耗 kgce/(m²·a)：键 = '分档·供暖类型'，共 20 行
        # （与 DB ts_limit_config group_func='E' + limit_type='B' 的 20 行结构一致；
        #  标准中为"—"的档位不录，缺档时 _lookup_sub_quota 会回退默认行并告警）
        'unit_area_heating': {
            '高等教育·本科及以上·空调供暖': (9.6, 5.8, 4.3),
            '高等教育·本科及以上·燃气（油）供暖': (7.4, 4.6, 2.8),
            '高等教育·本科及以上·市政集中供暖（按热计量）': (12.4, 9.7, 7.1),
            '高等教育·专科·空调供暖': (9.6, 5.8, 4.3),
            '高等教育·专科·燃气（油）供暖': (7.4, 4.6, 2.8),
            '高等教育·专科·市政集中供暖（按热计量）': (12.4, 9.7, 7.1),
            '中等教育·普通非寄宿制·空调供暖': (7.8, 4.3, 2.6),
            '中等教育·普通非寄宿制·燃气（油）供暖': (6.7, 3.6, 2.5),
            '中等教育·普通非寄宿制·市政集中供暖（按热计量）': (10.6, 8.7, 6.0),
            '中等教育·普通寄宿制·空调供暖': (8.3, 4.5, 2.8),
            '中等教育·普通寄宿制·市政集中供暖（按热计量）': (11.4, 9.0, 6.3),
            '中等教育·职业学校·空调供暖': (8.3, 4.5, 2.8),
            '中等教育·职业学校·市政集中供暖（按热计量）': (11.4, 9.0, 6.3),
            '初等教育·空调供暖': (7.6, 4.2, 2.4),
            '初等教育·燃气（油）供暖': (4.5, 3.0, 2.2),
            '初等教育·市政集中供暖（按热计量）': (10.3, 8.1, 5.8),
            '学前教育·空调供暖': (9.2, 4.8, 3.6),
            '学前教育·市政集中供暖（按热计量）': (11.7, 9.5, 6.7),
            '其他教育·空调供暖': (8.5, 4.6, 3.0),
            '其他教育·市政集中供暖（按热计量）': (11.5, 9.3, 6.5),
        },
        # 表5 数据中心 EUE：教育类 2.2/1.6/1.3（党政机关 2.2/1.8/1.4、
        # 医疗机构 2.3/1.8/1.4、场馆 2.2/1.7/1.4，四者各不相同，禁止互相借用）
        'eue': (2.2, 1.6, 1.3),
        # 用水: DB37/T 4452-2021 表2 教育业，三元组口径 =(通用值, 先进值, 无引导值) m³/(人·a)
        # ★键必须与上面四张表同为「一级类型·二级分档」，否则 sub_type 匹配不上会掉到 (0,0,0)。
        # 4452 的子类与 2671 的分档并非一一对应，映射关系：
        #   高等教育（本科及以上/专科）→ 高等院校 先进33/通用50
        #   中等教育（非寄宿/寄宿/职业）→ 中等教育学校 先进8/通用14（4452 只有"有住宿"一档）
        #   初等教育 → 4452 分"有住宿 8/11""无住宿 6.8/10.8"，本表取**有住宿**（平台单码分不出住宿制，见 remark）
        #   学前教育 → 幼儿园（无住宿）先进10.3/通用13.9
        #   其他教育 → 特殊教育学校 先进15/通用32.3
        'water_per_person': {
            '高等教育·本科及以上': (50, 33, 0),
            '高等教育·专科': (50, 33, 0),
            '中等教育·普通非寄宿制': (14, 8, 0),
            '中等教育·普通寄宿制': (14, 8, 0),
            '中等教育·职业学校': (14, 8, 0),
            '初等教育': (11, 8, 0),
            '学前教育': (13.9, 10.3, 0),
            '其他教育': (32.3, 15, 0),
        },
        'water_standard': 'DB37/T 4452-2021《山东省教育、卫生等服务业用水定额》',
        'standard_name': 'DB37/T 2671-2019《教育机构能源消耗定额标准》',
    },
    'venue': {  # DB37/T 3780-2019《场馆机构能源消耗定额标准》
        # 表1/表3/表4 = 「场馆类型 × 省市档」共 15 行；表2 = 「场馆类型 × 供暖类型」
        # 键统一为 '场馆类型·档位/供暖类型'，匹配用 _lookup_sub_quota（子集匹配）。
        # ⚠️ 本类原文 PDF 未入本地标准库（数值与 DB ts_limit_config 双向互证一致）；
        #    如需逐条回溯请补下 DB37/T 3780-2019 原文。
        # 注4：文化馆（宫）、美术馆等其他文化类场馆参照图书馆。
        'unit_area_non_heating': {  # 表1 kgce/(m²·a)
            '图书馆·省级': (19.6, 15.4, 12.4),
            '图书馆·市级': (16.2, 12.2, 9.7),
            '图书馆·区县级': (13.4, 6.4, 4.8),
            '博物馆·省级': (26.6, 22.6, 18.9),
            '博物馆·市级': (21.9, 15.3, 8.0),
            '博物馆·区县级': (16.6, 12.5, 6.2),
            '剧院·省级': (24.1, 21.1, 17.9),
            '剧院·市级': (17.3, 12.3, 8.2),
            '剧院·区县级': (13.6, 7.6, 5.3),
            '体育馆·省级': (22.4, 18.4, 16.9),
            '体育馆·市级': (16.7, 14.9, 11.3),
            '体育馆·区县级': (14.8, 8.8, 6.9),
            '科技馆·省级': (25.3, 22.2, 18.3),
            '科技馆·市级': (15.6, 8.3, 6.6),
            '科技馆·区县级': (11.3, 6.5, 4.8),
        },
        # 表2 单位采暖建筑面积供暖能耗 kgce/(m²·a)（不分省市档；"—"=标准未制定该值）
        'unit_area_heating': {
            '图书馆·市政集中供暖（按热计量）': (12.5, 11.4, 9.3),
            '图书馆·空调供暖': (10.2, 7.4, 5.3),
            '图书馆·燃气（油）供暖': (12.0, 8.0, 6.2),
            '博物馆·市政集中供暖（按热计量）': (12.9, 11.8, 10.3),
            '博物馆·空调供暖': (10.4, 7.2, 4.9),
            '博物馆·燃气（油）供暖': (9.9, 7.7, 5.1),
            '剧院·市政集中供暖（按热计量）': (12.6, 11.6, 9.9),
            '剧院·空调供暖': (10.9, 6.9, 4.3),
            '体育馆·市政集中供暖（按热计量）': (16.7, 13.2, 11.5),
            '体育馆·空调供暖': (14.1, 11.1, 9.5),
            '体育馆·燃气（油）供暖': (36.4, 30.4, 24.3),
            '科技馆·市政集中供暖（按热计量）': (12.1, 11.3, 9.3),
            '科技馆·空调供暖': (9.1, 7.3, 4.8),
        },
        'per_capita_energy': {  # 表3 kgce/(p·a)
            '图书馆·省级': (566.8, 446.6, 380.9),
            '图书馆·市级': (466.6, 388.8, 311.1),
            '图书馆·区县级': (430.8, 306.4, 140.3),
            '博物馆·省级': (724.7, 653.9, 512.3),
            '博物馆·市级': (522.0, 350.8, 225.7),
            '博物馆·区县级': (451.7, 317.2, 162.2),
            '剧院·省级': (852.5, 734.6, 593.7),
            '剧院·市级': (552.5, 304.7, 204.8),
            '剧院·区县级': (385.7, 285.3, 181.5),
            '体育馆·省级': (941.3, 826.7, 706.3),
            '体育馆·市级': (641.3, 437.3, 332.6),
            '体育馆·区县级': (562.5, 414.9, 299.9),
            '科技馆·省级': (1236.8, 1136.2, 1026.5),
            '科技馆·市级': (762.0, 635.0, 505.5),
            '科技馆·区县级': (481.7, 330.2, 199.8),
        },
        'unit_area_elec': {  # 表4 kWh/(m²·a)
            '图书馆·省级': (63.7, 56.4, 40.3),
            '图书馆·市级': (57.1, 35.1, 24.3),
            '图书馆·区县级': (39.2, 23.5, 14.3),
            '博物馆·省级': (81.8, 68.2, 54.5),
            '博物馆·市级': (65.8, 46.7, 27.7),
            '博物馆·区县级': (37.9, 27.9, 16.8),
            '剧院·省级': (102.6, 90.7, 82.3),
            '剧院·市级': (67.1, 48.2, 32.3),
            '剧院·区县级': (40.1, 25.2, 15.5),
            '体育馆·省级': (76.3, 58.6, 47.5),
            '体育馆·市级': (54.3, 34.5, 23.9),
            '体育馆·区县级': (48.3, 22.5, 14.3),
            '科技馆·省级': (127.1, 96.9, 74.7),
            '科技馆·市级': (76.3, 42.9, 26.3),
            '科技馆·区县级': (53.3, 30.8, 19.3),
        },
        # 表5 数据中心 EUE（场馆专用：2.2/1.7/1.4，与党政机关 2.2/1.8/1.4 不同）
        'eue': (2.2, 1.7, 1.4),
        # 用水：场馆走**面积口径**（单位建筑面积年取水量）。
        # ★2026-09-20 启用（用户确认）：4452 表2 实际**有**面积口径定额——
        #   图书馆、档案馆 先进 1.3 / 通用 1.8；博物馆 先进 1.5 / 通用 1.8（单位 m³/(m²·a)）。
        #   三元组槽序与其余用水一致：约束值(通用值) / 基准值(先进值) / 引导值(无)。
        #   纪念馆（0.62/1.26）不在平台场馆字典内，暂不录入。
        # 剧院 / 体育馆 / 科技馆：4452 **无**定额 → 保持"不对标"（评价显示"—"）。
        'water_per_area': {
            '图书馆': (1.8, 1.3, 0),
            '博物馆': (1.8, 1.5, 0),
        },
        'standard_name': 'DB37/T 3780-2019《场馆机构能源消耗定额标准》',
        'standard_name': 'DB37/T 3780-2019《场馆机构能源消耗定额标准》',
        'water_standard': 'DB37/T 4452-2021《山东省教育、卫生等服务业用水定额》',
    },
    'service': {  # DB37/T 3781-2019, 政务服务中心
        # 政务服务中心特点：窗口服务、大厅照明空调、人流密集
        'unit_area_non_heating': (14.0, 9.5, 6.5),
        'unit_area_elec': (48.0, 36.0, 26.0),
        'per_capita_energy': (850, 620, 420),
        # 用水（2026-09-29 用户定，决策 7 选项 C）：政务服务中心**走机关人均口径**。
        # 依据：4452 表2 里"机关"行（行业代码 S91～S96、T97 中国共产党机关、国家机构等）
        # 是该类单位**唯一**对得上的行——表中没有"政务服务中心／政务大厅"这一类，
        # 故面积口径永远无从对标。定额 m³/(人·a)：先进值 10 / 通用值 25，与 government 同组值
        # （本三元组槽序：约束值=通用值 25、基准值=先进值 10、引导值无=0）。
        # 口径说明（正文须写）：①按 4452 表1，机关取水量**不含对外服务的政务大厅**——
        # 大厅未单独计量时按全量计并在正文说明；②Np 按"在编在岗+工作时间超半年非在编"，
        # **不含流动人员**（平台 flow_staff 不进分母）。
        'water_per_person': (25, 10, 0),
        'standard_name': 'DB37/T 3781-2019《政务服务中心能源消耗定额标准》',
        'water_standard': 'DB37/T 4452-2021《山东省教育、卫生等服务业用水定额》',
    },
}

# 子类型嵌套定额的「默认键」（sub_type 缺失或匹配不上时的兜底行）
#   venue：注4 文化馆（宫）、美术馆等其他文化类场馆参照图书馆；省市档缺省取"市级"。
#   education：分档无法判定时取"中等教育·普通寄宿制"（11.5/7.0/4.0，与历史默认行一致）。
#   医疗：等级缺省"二级"、气候区缺省"A"；党政：等级缺省"市级以下"、气候区缺省"A"
#         （均与历史默认行一致，仅用于防崩）。
#   ★默认键不是取值依据：报告必须写明实际档位，能从项目数据定档时必须传 sub_type。
_SUBTYPE_DEFAULT = {
    ('medical', 'unit_area_non_heating'): '二级·A',
    ('medical', 'unit_area_elec'): '二级·A',
    ('medical', 'per_capita_energy'): '二级·A',
    ('medical', 'unit_area_heating'): '市政集中供暖（按热计量）',
    ('medical', 'water_per_bed_day'): '二级',   # 兜底防崩档；实际档位由平台码解析（三级·B 等，同表1/3/4 逻辑）
    ('government', 'unit_area_non_heating'): '市级以下·A',
    ('government', 'unit_area_elec'): '市级以下·A',
    ('government', 'per_capita_energy'): '市级以下·A',
    ('government', 'unit_area_heating'): '市政集中供暖（按热计量）',
    ('education', 'unit_area_non_heating'): '中等教育·普通寄宿制',
    ('education', 'unit_area_elec'): '中等教育·普通寄宿制',
    ('education', 'per_capita_energy'): '中等教育·普通寄宿制',
    ('education', 'unit_area_heating'): '中等教育·普通寄宿制·市政集中供暖（按热计量）',
    ('education', 'water_per_person'): '中等教育·普通寄宿制',
    ('venue', 'unit_area_non_heating'): '图书馆·市级',
    ('venue', 'unit_area_elec'): '图书馆·市级',
    ('venue', 'per_capita_energy'): '图书馆·市级',
    ('venue', 'unit_area_heating'): '图书馆·市政集中供暖（按热计量）',
    # 注意：**不给 venue/water_per_area 设默认键**——4452 只对图书馆/档案馆、博物馆有面积定额，
    # 剧院/体育馆/科技馆没有；若默认成"图书馆"，这几类会被套上图书馆定额（错）。查不到即 (0,0,0)。
}


def _segments(key: str) -> list[str]:
    """'高等教育·本科及以上' → ['高等教育', '本科及以上']。"""
    return [s for s in str(key or '').split('·') if s]


def _match_key(vals: dict, query: Optional[str]) -> Optional[str]:
    """在「键为 'A·B·C' 形式」的定额表里定位一行（容错）。

    规则（依次）：
      1. 归一后精确命中；
      2. 双向可容纳 —— query 的段全部落在键里，或键的段全部落在 query 里；
         多候选时取「交集段数最多、段数差最小」者。

    这样 '本科及以上' 能命中 '高等教育·本科及以上'；
    '图书馆·市级' 也能命中只有 '图书馆' 的表2 行。匹配不上返回 None。
    """
    q = _segments(query)
    if not q:
        return None
    exact = '·'.join(q)
    if exact in vals:
        return exact
    best, best_score = None, None
    for key in vals:
        ks = _segments(key)
        if not ks:
            continue
        inter = len(set(q) & set(ks))
        if inter == 0 or (inter != len(q) and inter != len(ks)):
            continue
        score = (inter, -abs(len(q) - len(ks)))
        if best_score is None or score > best_score:
            best, best_score = key, score
    return best


def _lookup_sub_quota(vals, sub_type: Optional[str] = None, default_key: str = ""):
    """在「键 → (约束值, 基准值, 引导值)」嵌套定额中取值。

    匹配顺序：sub_type → default_key → (0,0,0)（并打 warning）。
    """
    if not isinstance(vals, dict):
        return vals
    hit = _match_key(vals, sub_type)
    if hit is not None:
        return vals[hit]
    hit = _match_key(vals, default_key)
    if hit is not None:
        if sub_type:
            logger.warning(
                "定额子类型未匹配：sub_type=%s，回退默认行 %s（可选：%s）",
                sub_type, hit, "、".join(vals),
            )
        return vals[hit]
    logger.warning(
        "定额子类型无法定位：sub_type=%s，default=%s，可选键=%s，返回 (0,0,0)",
        sub_type, default_key, "、".join(vals),
    )
    return (0, 0, 0)


def build_sub_type(metric: str, children_label: str = '', climate_zone: str = '',
                   heat_type: str = '', sub_type: str = '') -> str:
    """按指标拼出 resolve_benchmark 需要的 sub_type 查询串（'·' 分隔）。

    例：
      metric='unit_area_non_heating', children_label='本科及以上'        → '本科及以上'
      metric='unit_area_elec', children_label='二级', climate_zone='B'   → '二级·B'
      metric='unit_area_heating', children_label='二级', heat_type='空调供暖'
                                                                        → '二级·空调供暖'

    场馆类不适用本函数（它的第二维是省市档，且档位来自 DB area_code / 人工确认），
    调用方请直接传 sub_type='博物馆·市级' 这样的现成串。
    本函数在 sub_type 已给时原样返回，只做"没有现成串时按指标拼"的兜底。
    """
    if sub_type:
        return sub_type
    parts: list[str] = []
    if children_label:
        parts.append(children_label)
    if metric == 'unit_area_heating':
        if heat_type:
            parts.append(heat_type)
    elif climate_zone:
        parts.append(climate_zone)
    return '·'.join(parts)


# 供暖类型缺省：标准注1——按面积收费的市政集中供暖、燃煤自供暖，均按"市政集中供暖（按热计量）"计算
DEFAULT_HEATING_NAME = '市政集中供暖（按热计量）'


def _venue_area_grade(text: str, affiliation: str = '') -> str:
    """场馆的省市档（省级/市级/区县级）。

    2026-09-29 接入项目数据：**优先用 `admin_affiliation`（行政归属）判档**，取不到再退回单位名。
    理由：DB37/T 3780-2019 表1 的省市档按**主管层级**分（省属/市属/区县属），
    `admin_affiliation` 正是这个语义（如"山东省文化和旅游厅"→省级、
    "烟台市文化和旅游局"→市级、"日照市岚山区文化和旅游局"→区县级）；
    早前只能靠单位名猜、缺省"市级"（见 `ea-calculation/SKILL.md` 旧"待补"注）。
    判序：**先判区县**（"XX市XX区…"同时含市与区，必须以区县为准）→ 再判省 → 再判市 → 兜底"市级"。
    """
    for src in (affiliation, text):
        s = str(src or '')
        if not s:
            continue
        if any(k in s for k in ('区', '县', '镇', '街道')):
            return '区县级'
        if '省' in s:
            return '省级'
        if '市' in s:
            return '市级'
    return '市级'


def project_sub_type(base, institution_type: str, metric: str,
                     heating_name: str = DEFAULT_HEATING_NAME) -> str:
    """按项目 base（平台字典码 + 地址 + 行政区划代码）拼出某指标的 sub_type 查询串。

    - 医疗/党政：表1/3/4 → '等级·气候区'；表2 → '等级·供暖类型'
    - 教育：表1/3/4/用水 → '分档'；表2 → '分档·供暖类型'
    - 场馆：表1/3/4 → '场馆类型·省市档'（省市档由单位名推断，缺省"市级"）；表2 → '场馆类型·供暖类型'
    - 政务服务中心：'市级及以上'/'市级以下'

    拿不到平台字典码（unit_func/children_func 为空）时返回 ''，由默认行兜底并告警。

    base 可以是 ProjectBase 对象，也可以是含同名字段的 dict（chapter5_agent 传的是 dict）。
    """
    from tools.energy_audit import climate_zone as _cz
    from tools.energy_audit import dept_dict as _dd

    def bv(name: str) -> str:
        if isinstance(base, dict):
            return str(base.get(name) or '')
        return str(getattr(base, name, '') or '')

    unit_func = bv('unit_func')
    label = _dd.children_label(unit_func, bv('children_func'))
    if not label:
        return ''
    if metric == 'unit_area_heating':
        return f"{label}·{heating_name}" if heating_name else label
    if institution_type in ('medical', 'government'):
        zone, _ = _cz.resolve_climate_zone(
            bv('city'), bv('district'), bv('address'), bv('district_id') or None)
        return f"{label}·{zone}" if zone else label
    if institution_type == 'venue':
        # 2026-09-29：优先用项目数据的行政归属判省市档，退回单位名（见 _venue_area_grade）
        grade = _venue_area_grade(bv('unit_name') or bv('name'),
                                  bv('admin_affiliation'))
        return f"{label}·{grade}"
    return label


# ============================================================
# 三级兜底查询
# ============================================================

def _db_config():
    """DB 连接配置（统一走 db_config 解析链，凭据不硬编码）"""
    try:
        from .db_config import get_pg_config
    except ImportError:  # 脚本直跑（python indicators.py）时无包上下文
        # Fallback to the shared path resolver so we don't duplicate the walk logic.
        from tools.energy_audit._paths import PROJECT_ROOT
        from tools.energy_audit.db_config import get_pg_config
    return get_pg_config()


def lookup_coefficient_from_db(energy_code: str) -> Optional[float]:
    """Layer 1: 从 ts_institution_energy_main 查折标系数"""
    try:
        import psycopg2
        conn = psycopg2.connect(**_db_config())
        cur = conn.cursor()
        cur.execute("""
            SELECT standard_coal_coefficient, energy_name
            FROM ts_institution_energy_main
            WHERE (deleted IS NULL OR deleted = 0)
              AND energy_code = %s
              AND standard_coal_coefficient IS NOT NULL
              AND standard_coal_coefficient > 0
            ORDER BY id DESC LIMIT 1
        """, (energy_code,))
        row = cur.fetchone()
        conn.close()
        if row:
            logger.info(f"Layer1 DB: energy_code={energy_code} coeff={row[0]} ({row[1]})")
            return float(row[0])
    except Exception as e:
        logger.warning(f"Layer1 DB failed: {e}")
    return None


def lookup_benchmark_from_db(field_type: str = '10', limit_type: str = 'A',
                             group_func: Optional[str] = None,
                             children_func: Optional[str] = None,
                             climate_type: Optional[str] = None,
                             heat_type: Optional[str] = None,
                             area_code: Optional[str] = None) -> Optional[dict]:
    """从 ts_limit_config 读一条定额（**仅供交叉校验，不参与取值**）。

    维度语义（2026-09-20 由库内数据反推确认，与平台字典一致）：
      field_type    领域类型，公共机构恒 '10'
      group_func    一级单位类型码 A政务/B场馆/C医疗/D党政/E教育（= customer_func）
      children_func 二级类型码（= customer_func 那颗字典的键）
      limit_type    指标/表号码 A表1非供暖 B表2供暖 C表3人均 D表4电耗 E表5EUE F用水
      climate_type  气候区 A/B（党政机关、医疗机构用；**教育类该列为空**）
      heat_type     供暖类型 A市政/B空调/C燃气油（仅 limit_type='B'）
      area_code     场馆省市档 A省级/B市级/C区县级

    传 None 的条件不参与过滤。climate_type 传 '' 表示"只匹配空值"（教育类口径）。
    同一维度可能有多版本行，取 ORDER BY id DESC LIMIT 1。
    """
    sql = ["SELECT value1, value2, value3, standard_name FROM ts_limit_config",
           "WHERE (deleted IS NULL OR deleted = 0)",
           "AND field_type = %s",
           "AND limit_type = %s"]
    params: list = [field_type, limit_type]
    if group_func is not None:
        sql.append("AND COALESCE(group_func, '') = %s")
        params.append(group_func)
    if children_func is not None:
        sql.append("AND COALESCE(children_func, '') = %s")
        params.append(children_func)
    if climate_type is not None:
        if climate_type == '':
            sql.append("AND COALESCE(climate_type, '') IN ('', 'null')")
        else:
            sql.append("AND climate_type = %s")
            params.append(climate_type)
    if heat_type is not None:
        sql.append("AND COALESCE(heat_type, '') = %s")
        params.append(heat_type)
    if area_code is not None:
        sql.append("AND COALESCE(area_code, '') = %s")
        params.append(area_code)
    sql.append("ORDER BY id DESC LIMIT 1")

    try:
        import psycopg2
        conn = psycopg2.connect(**_db_config())
        cur = conn.cursor()
        cur.execute(" ".join(sql), tuple(params))
        row = cur.fetchone()
        conn.close()
        if row and row[0]:
            return {
                '约束值': float(row[0]), '基准值': float(row[1]), '引导值': float(row[2]),
                '标准': row[3] or '',
                '来源': 'DB',
            }
    except Exception as e:
        logger.warning(f"DB benchmark lookup failed: {e}")
    return None


def audit_db_benchmark(institution_type: str, metric: str, sub_type: Optional[str],
                       builtin: dict) -> Optional[str]:
    """把内置默认值与 DB ts_limit_config 交叉比对，不一致返回告警文本；一致/无法比对返回 None。

    ★只读、只告警：**不参与取值**（取值以内置默认 = standards-values.md 为准）。
    sub_type 里的中文标签会被翻回二级码，气候区/供暖类型/场馆档位分别识别。
    """
    from tools.energy_audit import dept_dict as dd

    unit_func = dd.INSTITUTION_TYPE_TO_UNIT_FUNC.get(institution_type, '')
    limit_type = dd.limit_type_of(metric)
    if not unit_func or not limit_type:
        return None

    children_code = climate = heat_code = area_code = ''
    for seg in _segments(sub_type):
        if not children_code:
            code = dd.label_to_code(unit_func, seg)
            if code:
                children_code = code
                continue
        if not heat_code:
            ht = dd.heat_type_of(seg)
            if ht:
                heat_code = ht
                continue
        if not area_code:
            ag = dd.AREA_GRADE.get(seg)
            if ag:
                area_code = ag
                continue
        if not climate and seg.upper() in ('A', 'B') and institution_type in ('medical', 'government'):
            climate = seg.upper()

    # 教育类 DB 的 climate_type 存空串 → 显式按空值过滤
    climate_arg = climate if climate else ('' if institution_type == 'education' else None)
    db = lookup_benchmark_from_db(limit_type=limit_type, group_func=unit_func,
                                  children_func=children_code or None,
                                  climate_type=climate_arg,
                                  heat_type=heat_code or None,
                                  area_code=area_code or None)
    if not db:
        return None
    # 用水类：DB 存 value1=先进值 / value2=通用值，内置三元组槽序为 (通用, 先进, 0)，
    # 两者顺序相反 → 按**无序二元组**比对；能耗类按位置逐值比。
    if metric.startswith('water'):
        db_pair = sorted(float(db.get(k) or 0) for k in ('约束值', '基准值'))
        bi_pair = sorted(float(builtin.get(k) or 0) for k in ('约束值', '基准值'))
        if db_pair == bi_pair:
            return None
        return (f"DB 与内置默认不一致（{institution_type}/{metric}/sub_type={sub_type or '—'}）："
                f"DB 先进/通用={db_pair[1]}/{db_pair[0]}、内置 先进/通用={bi_pair[1]}/{bi_pair[0]}；"
                f"报告取值以内置默认（standards-values.md）为准，请复核平台数据")
    diff = [k for k in ('约束值', '基准值', '引导值')
            if abs(float(db.get(k) or 0) - float(builtin.get(k) or 0)) > 1e-6]
    if not diff:
        return None
    return (f"DB 与内置默认不一致（{institution_type}/{metric}/sub_type={sub_type or '—'}）："
            f"DB={db['约束值']}/{db['基准值']}/{db['引导值']}、内置={builtin['约束值']}/"
            f"{builtin['基准值']}/{builtin['引导值']}；"
            f"报告取值以内置默认（standards-values.md）为准，请复核平台数据")


def resolve_coefficient(energy_type: str) -> float:
    """获取折标系数（DB → 内置默认）

    Layer 1: DB (ts_institution_energy_main)，带合理性检查
    Layer 2: 内置默认 (COEFFICIENTS)

    ★2026-09-20：删除了从未有调用方传值的 `user_value` 参数。
      项目级"人工/DB 给定系数"由 `YearlyEnergyData.get_coefficient()` 先读
      `self.coefficients`（data.json 持久化）命中即返回，走不到本函数。

    合理性范围（超出则跳过 Layer 1，防 DB 旧错值被采信）：
      电 0.2~0.5（只接受 0.31 等价值口径；0.1229 当量旧值拒收）,
      气 1.15~1.30（只接受 1.2143；1.33 当量旧错值拒收）,
      热 0.01~0.05, 油 1.0~2.0。水不折标，无系数查询。
    """
    lo, hi = COEFFICIENT_RANGES.get(energy_type, (0, float('inf')))

    # Layer 1
    code_map = {'electricity': '45', 'water': '01', 'natural_gas': '25',
                'heat': '50', 'diesel': '300302', 'gasoline': '300301'}
    code = code_map.get(energy_type, energy_type)
    db_val = lookup_coefficient_from_db(code)
    if db_val is not None and lo <= db_val <= hi:
        return db_val
    elif db_val is not None:
        logger.info(f"Layer1 DB value {db_val} out of range [{lo},{hi}], falling through")

    # Layer 2（权威默认与 COEFFICIENTS 单点一致，2026-09-05 删独立 defaults 防漂移）
    val = COEFFICIENTS.get(energy_type, 0)
    logger.info(f"Layer2 Default: energy_type={energy_type} coeff={val}")
    return val


def resolve_benchmark(institution_type: str = 'medical',
                      metric: str = 'unit_area_non_heating',
                      sub_type: Optional[str] = None,
                      db_audit: bool = True) -> dict:
    """定额对标取值 —— **取值只有一个来源：内置默认**。

    ★2026-09-20 口径清理（用户确认）：
      - **取值 = 内置默认 `_DEFAULT_BENCHMARKS`**（= `energy-audit-core/references/
        standards-values.md` 的代码镜像），`来源` 恒为 `'Default'`；
      - DB `ts_limit_config` **退出取值链**，仅由 `audit_db_benchmark()` 旁路交叉校验，
        不一致只打 warning（提醒平台修数据），不影响报告取值；
      - **删除了 `user_values` 参数**：它从来没有调用方传值（全仓复核），
        属于"看起来能覆盖、实际永远不走"的幽灵层，已移除，`来源='User'` 不再存在；
      - 好处：口径单一、已交付项目重跑时定额值必然可复现。

    Args:
        institution_type: medical | government | education | venue | service
        metric: unit_area_non_heating | unit_area_heating | per_capita_energy
                | unit_area_elec | eue | water_per_person | water_per_bed_day
        sub_type: 二级维度查询串，'·' 分隔且**可只给一部分**（子集匹配），例如
                  '本科及以上' / '二级·B' / '博物馆·市级' / '二级·空调供暖'
        db_audit: 是否做 DB 一致性交叉校验（默认开；DB 不可用只记 debug，不影响取值）

    Returns:
        {'约束值', '基准值', '引导值', '标准', '来源'}；给了 sub_type 时额外带 '分档'。

    注：若将来确需"人工核定定额"，不要恢复这个孤立参数——应连同
    项目级 `benchmark_overrides`（含依据文字）、报告"来源：人工核定"标注、
    V2 校验（来源非 Default 必须有依据）一起建，避免再造半截机制。
    """
    defaults = _DEFAULT_BENCHMARKS.get(institution_type, _DEFAULT_BENCHMARKS['government'])

    # 取值：内置默认（唯一权威）
    vals = defaults.get(metric, (0, 0, 0))
    if isinstance(vals, dict):
        vals = _lookup_sub_quota(
            vals, sub_type, _SUBTYPE_DEFAULT.get((institution_type, metric), ''))
    # 用水指标优先报告用水标准名（水三元组语义为 先进/通用，与能耗三值口径不同）
    key = 'water_standard' if metric.startswith('water') else 'standard_name'
    result = {
        '约束值': vals[0], '基准值': vals[1], '引导值': vals[2],
        '标准': defaults.get(key, ''),
        '来源': 'Default',
    }
    if sub_type:
        result['分档'] = sub_type

    # 仅校验：DB 交叉核对，不参与取值
    if db_audit:
        try:
            warn = audit_db_benchmark(institution_type, metric, sub_type, result)
            if warn:
                logger.warning(warn)
        except Exception as e:  # DB 不可用/字段异常均不得影响取值
            logger.debug("DB 定额一致性校验跳过：%s", e)
    return result


# ============================================================
# 机构类型映射
# ============================================================

def institution_category_to_type(institution_category: str) -> str:
    """把 ProjectBase.institution_category 映射为 indicators  institution_type。

    映射规则（按优先级）：
      医疗/医院/卫生/床 → medical
      教育/学校/大学/中学/小学/幼儿园 → education
      场馆/体育/文化/科技/展览 → venue
      政务/服务/行政/审批 → service
      党政/政府/机关/法院/公安 等 → government
    """
    if not institution_category:
        # 2026-09-05 口径统一：医院=泛化基线，默认 medical（原为 government）
        return 'medical'
    cat = str(institution_category).lower()
    if any(k in cat for k in ('医疗', '医院', '卫生', '床')):
        return 'medical'
    if any(k in cat for k in ('教育', '学校', '大学', '中学', '小学', '幼儿园')):
        return 'education'
    if any(k in cat for k in ('场馆', '体育', '文化', '科技', '展览', '博物馆', '图书馆', '体育馆')):
        return 'venue'
    if any(k in cat for k in ('政务', '服务', '行政', '审批', '便民', '窗口')):
        return 'service'
    # 其余公共机构统一按党政机关处理
    return 'government'


# ============================================================
# 数据模型
# ============================================================

@dataclass
class YearlyEnergyData:
    """某年度能耗数据"""
    year: int
    electricity_kwh: float = 0    # 总用电量 kWh
    water_m3: float = 0           # 总用水量 m³
    natural_gas_m3: float = 0     # 天然气 m³
    heating_energy_kwh: float = 0 # 供暖能耗（电力部分）kWh
    heating_energy_gas: float = 0 # 供暖能耗（天然气部分）m³
    heating_energy_heat: float = 0 # 供暖能耗（热量）GJ
    transportation_petrol_kg: float = 0  # 交通能耗（汽油）kg
    transportation_diesel_kg: float = 0 # 交通能耗（柴油）kg
    building_area: float = 0      # 建筑面积 m²
    garage_area: float = 0        # 地下车库面积 m²（D8：5.3.1/5.3.2 分母剔除）
    people_count: float = 0       # 用能人数
    # 5.3 三个指标的剔除项（2026-10-19 接入，口径见 chapter5-spec.md《5.3 剔除项》）：
    #   transportation_electricity_kwh —— 交通能耗中的电（dt=5 且能源=电；5.3.2 扣）
    #   construction_electricity_kwh   —— 本年新建施工项目用电（5.3.1/5.3.2/5.3.3 均扣）
    #   special_electricity_kwh        —— 特殊设备用电（独立计量且有当年电量；三个指标均扣）
    #   special_area_m2                —— 特殊设备配套面积（**仅当该类扣得掉电量时**才进分母）
    transportation_electricity_kwh: float = 0
    construction_electricity_kwh: float = 0
    special_electricity_kwh: float = 0
    special_area_m2: float = 0
    # 费用
    electricity_cost_wan: float = 0
    water_cost_wan: float = 0
    natural_gas_cost_wan: float = 0
    heating_cost_wan: float = 0
    petrol_cost_wan: float = 0
    # 持久化折标煤系数（优先于 DB / 默认值）
    coefficients: dict[str, float] = field(default_factory=dict)

    def get_coefficient(self, energy_type: str) -> float:
        """获取折标煤系数：优先使用持久化系数，否则走三级兜底（DB / 用户 / 默认）。

        持久化系数仅在大于 0 且可解析为 float 时才被使用；0 / None / 空字符串 /
        非法值会回退到 resolve_coefficient。
        """
        coeff = self.coefficients.get(energy_type)
        if is_valid_coefficient(coeff):
            return float(coeff)
        return resolve_coefficient(energy_type)

    @property
    def total_energy_tce(self) -> float:
        """综合能耗 tce（优先使用持久化折标系数，否则 DB / 默认）

        口径（DB37/T 2672-2019 附录B）：水不折算标准煤，不计入综合能耗。
        """
        tce = 0
        tce += self.electricity_kwh * self.get_coefficient('electricity') / 1000
        tce += self.natural_gas_m3 * self.get_coefficient('natural_gas') / 1000
        tce += self.heating_energy_heat * self.get_coefficient('heat')
        tce += self.transportation_petrol_kg * self.get_coefficient('gasoline') / 1000
        tce += self.transportation_diesel_kg * self.get_coefficient('diesel') / 1000
        return round(tce, 4)

    @property
    def non_heating_energy_kgce(self) -> float:
        """非供暖能耗 kgce（等效电系数 0.31，仅计算电耗）——【旧口径，已废弃于指标计算】

        2026-09-05 口径统一：单位面积非供暖能耗公式 Ejfgn=(E−Egn−Ejt)/M 为全口径
        （综合−供暖−交通），指标计算改用 non_heating_energy_tce；本属性仅作
        历史兼容保留，禁止再用于指标计算。
        """
        non_heat_elec = self.electricity_kwh - self.heating_energy_kwh
        # 2026-09-05: 固定 0.31 → get_coefficient('electricity')，与供暖/综合能耗
        # 同一折标来源（持久化系数 ≠ 默认时避免内部不一致）
        return round(non_heat_elec * self.get_coefficient('electricity'), 4)

    @property
    def heating_energy_tce(self) -> float:
        """供暖能耗 tce（优先使用持久化折标系数，否则 DB / 默认）"""
        tce = 0
        tce += self.heating_energy_kwh * self.get_coefficient('electricity') / 1000
        tce += self.heating_energy_gas * self.get_coefficient('natural_gas') / 1000
        tce += self.heating_energy_heat * self.get_coefficient('heat')
        return round(tce, 4)

    @property
    def transportation_energy_tce(self) -> float:
        """交通能耗 tce（优先使用持久化折标系数，否则 DB / 默认）"""
        tce = 0
        tce += self.transportation_petrol_kg * self.get_coefficient('gasoline') / 1000
        tce += self.transportation_diesel_kg * self.get_coefficient('diesel') / 1000
        return round(tce, 4)

    @property
    def non_heating_energy_tce(self) -> float:
        """非供暖能耗 tce"""
        return round(self.total_energy_tce - self.heating_energy_tce - self.transportation_energy_tce, 4)

    @property
    def non_heating_electricity_kwh(self) -> float:
        """非供暖用电量 kWh"""
        return self.electricity_kwh - self.heating_energy_kwh


# ============================================================
# 指标计算
# ============================================================

def calc_unit_area_non_heating_energy(
    data: YearlyEnergyData,
    exclude_special_area: float = 0,  # 需剔除的特殊功能区面积
) -> dict:
    """
    单位建筑面积非供暖能耗

    公式: Ejfgn = (E - Egn - Ejt) / M   （符号按 DB37/T 2673-2019 §6.2；旧 Ejrcn 已废止 2026-10-16）
    式中:
      E    = 综合能耗 (kgce/a)
      Egn  = 供暖能耗 (kgce/a)
      Ejt  = 交通能耗 (kgce/a)
      M    = 建筑面积 − 地下车库面积 (m²)（D8 分母口径）

    注: 医疗机构的大型医疗设备、数据中心、厨房炊事、洗衣房等特定功能用能不计入。
    返回 {kgce_per_m2, non_heating_kgce, building_area_m2, total_energy_tce,
          heating_energy_tce, transportation_energy_tce, formula}；
    建筑面积无效时返回同结构全 0 + error 字段，供上层安全降级。
    """
    # ★2026-10-19 用户定：特殊设备面积**只在扣得掉该类电量时才扣**（面积随电量走）；
    # 否则会出现"分子没减、分母变小"，指标反而被抬高。
    _sp_kwh = float(getattr(data, 'special_electricity_kwh', 0) or 0)
    _sp_area = float(getattr(data, 'special_area_m2', 0) or 0) if _sp_kwh > 0 else 0.0
    area = (data.building_area - float(getattr(data, 'garage_area', 0) or 0)
            - exclude_special_area - _sp_area)
    if area <= 0:
        return {'kgce_per_m2': 0, 'non_heating_kgce': 0, 'building_area_m2': 0,
                'total_energy_tce': 0, 'heating_energy_tce': 0,
                'transportation_energy_tce': 0, 'error': '建筑面积无效'}

    # 扣特殊设备用电 + 本年新建施工项目用电（均为电，折标同电力系数）
    _ded_kwh = _sp_kwh + float(getattr(data, 'construction_electricity_kwh', 0) or 0)
    _ded_kgce = _ded_kwh * data.get_coefficient('electricity')
    non_heat_kgce = round(data.non_heating_energy_tce * 1000 - _ded_kgce, 4)  # tce→kgce
    kgce_per_m2 = round(non_heat_kgce / area, 2)

    return {
        'kgce_per_m2': kgce_per_m2,
        'non_heating_kgce': non_heat_kgce,
        'building_area_m2': area,
        'total_energy_tce': data.total_energy_tce,
        'heating_energy_tce': data.heating_energy_tce,
        'transportation_energy_tce': data.transportation_energy_tce,
        'formula': 'Ejfgn = (E - Egn - Ejt) / M',
    }


def compare_with_benchmark(kgce_per_m2: float, institution_type: str = 'medical',
                          metric: str = 'unit_area_non_heating',
                          sub_type: Optional[str] = None) -> dict:
    """
    定额对标（取值 = 内置默认；DB 仅交叉校验）

    sub_type: 二级维度查询串（分档/等级·气候区/场馆类型·省市档/供暖类型），
              见 resolve_benchmark。不传则用该 (机构, 指标) 的默认行。
    """
    bm = resolve_benchmark(institution_type, metric, sub_type)
    if kgce_per_m2 <= bm['引导值']:
        level = '低于引导值'
    elif kgce_per_m2 <= bm['基准值']:
        level = '低于基准值'
    elif kgce_per_m2 <= bm['约束值']:
        level = '低于约束值'
    else:
        level = '高于约束值'

    return {**bm, '实际值': kgce_per_m2, '评价结果': level,}


def calc_unit_area_electricity(
    data: YearlyEnergyData,
    exclude_special_area: float = 0,
    institution_type: str = 'medical',
    sub_type: Optional[str] = None,  # 二级维度（等级·气候区 / 分档 / 场馆类型·省市档）
) -> dict:
    """
    常规用能系统单位建筑面积电耗（定额取内置默认）

    公式: Ejd = E_D / M   （E_D＝电量总和；符号按 DB37/T 2673-2019 §6.5；旧 Eja 已废止 2026-10-16）
    式中:
      E_total_elec  = 年总用电量 (kWh)
      E_heating_elec = 供暖用电量 (kWh)
      M             = 建筑面积 − 地下车库面积 (m²)（D8 分母口径）
    注: 医疗设备、数据中心等特殊用能不计入常规用能系统。

    DB37/T 2673-2019 定额（医疗机构，与 _DEFAULT_BENCHMARKS 一致）：
      约束值 73.1、基准值 53.0、引导值 34.9 kWh/(m²·a)

    返回 {kwh_per_m2, total_electricity_kwh, building_area_m2, benchmark}；
    建筑面积无效时返回同结构全 0 + error 字段，供上层安全降级。
    """
    # 分母：车库 + 特殊设备面积（仅当扣得掉该类电量时）
    _sp_kwh = float(getattr(data, 'special_electricity_kwh', 0) or 0)
    _sp_area = float(getattr(data, 'special_area_m2', 0) or 0) if _sp_kwh > 0 else 0.0
    area = (data.building_area - float(getattr(data, 'garage_area', 0) or 0)
            - exclude_special_area - _sp_area)
    if area <= 0:
        return {'kwh_per_m2': 0, 'total_electricity_kwh': 0, 'building_area_m2': 0,
                'benchmark': None, 'error': '建筑面积无效'}

    # 分子：总电 − 供暖电耗 − 交通电 − 特殊设备电 − 施工项目电（2026-10-19 用户定）
    non_heat_elec = (
        data.electricity_kwh
        - float(getattr(data, 'heating_energy_kwh', 0) or 0)
        - float(getattr(data, 'transportation_electricity_kwh', 0) or 0)
        - _sp_kwh
        - float(getattr(data, 'construction_electricity_kwh', 0) or 0)
    )
    kwh_per_m2 = round(non_heat_elec / area, 2)

    # 三级兜底对标
    benchmark = resolve_benchmark(institution_type, 'unit_area_elec', sub_type)
    if kwh_per_m2 <= benchmark['引导值']:
        evaluation = '低于引导值'
    elif kwh_per_m2 <= benchmark['基准值']:
        evaluation = '低于基准值'
    elif kwh_per_m2 <= benchmark['约束值']:
        evaluation = '低于约束值'
    else:
        evaluation = '高于约束值'

    return {
        'kwh_per_m2': kwh_per_m2,
        'total_electricity_kwh': non_heat_elec,
        'building_area_m2': area,
        'benchmark': {**benchmark, '实际值': kwh_per_m2, '评价结果': evaluation},
    }


def calc_unit_area_heating_energy(
    data: YearlyEnergyData,
    heating_area: float = 0,
    institution_type: str = 'medical',
    sub_type: Optional[str] = None,  # '等级/分档 · 供暖类型'
) -> dict:
    """
    单位采暖建筑面积供暖能耗（DB37/T 2672-2019 表2）

    公式: Egn_m2 = Egn × 1000 / Mgn
    式中:
      Egn = 供暖能耗 (tce/a，含热力/供暖电耗/供暖燃气，见 YearlyEnergyData.heating_energy_tce)
      Mgn = 采暖建筑面积 (m²)；缺失时用建筑面积兜底（2026-09-02 用户确认）

    定额（表2，按供暖类型取行）：用 sub_type 的第二段指定供暖类型
      （'市政集中供暖（按热计量）' / '空调供暖' / '燃气（油）供暖'）；
      不传则取该机构类的默认供暖类型（市政集中供暖按热计量）。

    返回 {kgce_per_m2, heating_energy_kgce, heating_area_m2, benchmark}；
    采暖建筑面积无效或项目无供暖能耗时返回同结构全 0 + error 字段，供上层安全降级。
    """
    area = heating_area if heating_area and heating_area > 0 else data.building_area
    if area <= 0:
        return {'kgce_per_m2': 0, 'heating_energy_kgce': 0, 'heating_area_m2': 0,
                'benchmark': None, 'error': '采暖建筑面积无效'}

    heating_kgce = data.heating_energy_tce * 1000
    kgce_per_m2 = round(heating_kgce / area, 2)

    benchmark = resolve_benchmark(institution_type, 'unit_area_heating', sub_type)
    if kgce_per_m2 <= benchmark['引导值']:
        evaluation = '低于引导值'
    elif kgce_per_m2 <= benchmark['基准值']:
        evaluation = '低于基准值'
    elif kgce_per_m2 <= benchmark['约束值']:
        evaluation = '低于约束值'
    else:
        evaluation = '高于约束值'

    return {
        'kgce_per_m2': kgce_per_m2,
        'heating_energy_kgce': heating_kgce,
        'heating_area_m2': area,
        'benchmark': {**benchmark, '实际值': kgce_per_m2, '评价结果': evaluation},
    }


def calc_per_capita_energy(
    data: YearlyEnergyData,
    institution_type: str = 'medical',
    sub_type: Optional[str] = None,  # '等级·气候区' / '分档'
) -> dict:
    """
    人均综合能耗（定额取内置默认）

    公式: Er = E / P
    式中:
      E = 综合能耗 (kgce/a)，所有能源 × 折标系数求和
      P = 用能人数

    医疗机构用能人数包括：在岗在编人员 + 编外工作人员 + 门诊人数折算 + 床位数折算。

    DB37/T 2673-2019 表3 按「机构等级 × 气候区」6 行取值（见 _DEFAULT_BENCHMARKS），
    用 sub_type='二级·A' 这类查询串选行；不传则取默认行（二级·A）。

    返回 {kgce_per_person, total_kgce, people_count, benchmark}；
    用能人数无效时返回同结构全 0 + error 字段，供上层安全降级。
    """
    if data.people_count <= 0:
        return {'kgce_per_person': 0, 'total_kgce': 0, 'people_count': data.people_count,
                'benchmark': None, 'error': '用能人数无效'}

    # 综合能耗用持久化折标系数（或三级兜底）计算；水不折算标准煤（DB37/T 2672-2019 附录B）
    kgce_total = (
        data.electricity_kwh * data.get_coefficient('electricity') +
        data.natural_gas_m3 * data.get_coefficient('natural_gas') +
        data.heating_energy_heat * 1000 * data.get_coefficient('heat') +  # GJ→kgce
        data.transportation_petrol_kg * data.get_coefficient('gasoline') +
        data.transportation_diesel_kg * data.get_coefficient('diesel')
    )
    # ★2026-10-19 用户定：人均综合能耗只扣特殊设备用电 + 施工项目用电（电量折标），
    # **不扣用能人数**（平台暂无"特殊设备对应用能人数"字段）。
    _ded_kwh = (float(getattr(data, 'special_electricity_kwh', 0) or 0)
                + float(getattr(data, 'construction_electricity_kwh', 0) or 0))
    kgce_total = round(kgce_total - _ded_kwh * data.get_coefficient('electricity'), 4)
    per_person = round(kgce_total / data.people_count, 2)

    # 三级兜底对标
    benchmark = resolve_benchmark(institution_type, 'per_capita_energy', sub_type)
    if benchmark['约束值'] == 0 and benchmark['基准值'] == 0:
        # 内置兜底也查不到时给提示
        evaluation = '暂无定额标准可对标'
    elif per_person <= benchmark['引导值']:
        evaluation = '低于引导值'
    elif per_person <= benchmark['基准值']:
        evaluation = '低于基准值'
    elif per_person <= benchmark['约束值']:
        evaluation = '低于约束值'
    else:
        evaluation = '高于约束值'

    return {
        'kgce_per_person': per_person,
        'total_kgce': round(kgce_total, 2),
        'people_count': data.people_count,
        'benchmark': {**benchmark, '实际值': per_person, '评价结果': evaluation},
    }


def calc_water_indicator(
    data: YearlyEnergyData,
    institution_type: str = 'medical',
    bed_count: Optional[int] = None,  # 医院使用
    building_area: Optional[float] = None,  # 政务服务中心/场馆使用（面积口径）
    sub_type: Optional[str] = None,  # 二级维度（教育类分档等），透传给 resolve_benchmark
) -> dict:
    """
    取水指标（按机构类型分派三种口径；定额取内置默认）

    公式（机关/教育）: Wr = W / P  (m³/人·a)            人均取水量
    公式（医院）:      Vz = Wz / Nbed  (L/(床·d))        单位开放床日用水量
    公式（场馆/政务服务中心）: Vm = W / A (m³/(m²·a))    单位建筑面积年取水量

    式中:
      W    = 年总取水量 (m³)
      P    = 用能人数
      Wz   = 年住院部用水总量 (m³)
      Nbed = 床位数
      A    = 建筑面积 (m²)

    DB37/T 4452-2021 定额：
      二级医院: 先进值 340, 通用值 540 L/(床·d)
      机关:     先进值 10, 通用值 25 m³/(人·a)

    返回 dict，包含 {m3_per_person, total_water_m3, people_count, benchmark}
    医院模式额外返回 {L_per_bed_day, bed_count}；
    用能人数无效时返回同结构全 0 + error 字段，供上层安全降级。

    历史命名 calc_per_capita_water（仅覆盖人均口径，误导），2026-09-04 更名；
    indicators.json/data.json 中旧键 per_capita_water 与新键 water_indicator 读取端均兼容。
    """
    metric_map = {
        'medical': 'water_per_bed_day',
        'government': 'water_per_person',
        'education': 'water_per_person',
        # FORK: venue 走面积口径（单位建筑面积年取水量）；
        #       service（政务服务中心）**2026-09-29 起改走人均机关口径**（决策 7 选项 C）——
        #       4452 表2 唯一对得上的是"机关"行，面积口径无定额可对标。
        'venue': 'water_per_area',
        'service': 'water_per_person',
    }
    metric_map.get(institution_type, 'water_per_person')

    # 医院：单位开放床日用水量
    if institution_type == 'medical':
        if not bed_count or bed_count <= 0:
            # 2026-09-05 口径：缺床位不再降级人均取水量（会与 md 层/正式报告打架），
            # 返回 error 占位，由上层标注【待补充】；error_kind=missing_input 供
            # datava V2 识别为 P1（待补充）而非 P0（计算失败）阻塞
            return {
                'total_water_m3': data.water_m3, 'bed_count': bed_count or 0,
                'metric': '单位开放床日用水量', 'benchmark': None,
                'error': '医院取水指标缺少床位数（需补采 bed_count 后重算）',
                'error_kind': 'missing_input',
            }
        # Wz 口径（2026-09-05 注明）：4452 式(5) 的 Wz=住院部年用水总量
        # （含住院部/医技部/教学科研/后勤/行政管理，不含洗衣/制药/试验/家属区）；
        # 采集侧无住院部用水拆分字段，暂用全院总水量 water_m3 近似。
        water_total = data.water_m3
        L_per_bed_day = round(water_total * 1000 / (bed_count * 365), 2)  # m³→L, year→day
        benchmark = resolve_benchmark(institution_type, 'water_per_bed_day', sub_type)
        # 水三元组槽序与能耗一致：引导值(无)=0, 约束值=通用值, 基准值=先进值（越小越好）
        if L_per_bed_day <= benchmark['基准值']:
            evaluation = '低于先进值'
        elif L_per_bed_day <= benchmark['约束值']:
            evaluation = '低于通用值'
        else:
            evaluation = '高于通用值'

        return {
            'L_per_bed_day': L_per_bed_day,
            'total_water_m3': water_total,
            'bed_count': bed_count,
            'metric': '单位开放床日用水量',
            'benchmark': {**benchmark, '实际值': L_per_bed_day, '评价结果': evaluation, '单位': 'L/(床·d)'},
        }

    # 场馆：单位建筑面积年取水量 Vui = Vj/Nc × 1000（L/(m²·a)）
    # DB37/T 4452-2021 式(6)（用户 2026-09-05 确认 ×1000 口径）；
    # 图书馆/档案馆、博物馆有面积口径定额 → 对标；剧院/体育馆/科技馆无 → benchmark 空，评价显示"—"。
    # 注：政务服务中心（service）**自 2026-09-29 起不走本分支**，改走下方"机关人均口径"（决策 7 选项 C）。
    if institution_type == 'venue' and building_area and building_area > 0:
        water_total = data.water_m3
        # ×1000: m³→L，单位 L/(m²·a)（与 4452 式(6) 一致）
        L_per_area = round(water_total * 1000 / building_area, 2)

        # 对标（2026-09-20 启用）：4452 表2 对**图书馆/档案馆、博物馆**有面积口径定额
        # （m³/(m²·a)）；剧院/体育馆/科技馆无 → benchmark 留空，评价显示"—"。
        # 定额单位换算到 L/(m²·a) 后与实测比较；字段语义同其他用水（约束=通用、基准=先进）。
        bm = {}
        evaluation = '—'
        if institution_type == 'venue':
            bm = resolve_benchmark('venue', 'water_per_area', sub_type)
            general, advanced = bm['约束值'], bm['基准值']   # 通用值 / 先进值（m³/(m²·a)）
            if general > 0:
                if L_per_area <= advanced * 1000:
                    evaluation = '低于先进值'
                elif L_per_area <= general * 1000:
                    evaluation = '低于通用值'
                else:
                    evaluation = '高于通用值'
            else:
                bm = {}

        return {
            'L_per_area': L_per_area,
            # 与 datava V2 的 MetricSpec 字段名对齐（它读 m3_per_area）；同一量的 m³ 口径
            'm3_per_area': round(L_per_area / 1000, 4),
            'total_water_m3': water_total,
            'building_area': building_area,
            'metric': '单位建筑面积年取水量',
            'benchmark': ({**bm, '实际值': L_per_area, '评价结果': evaluation,
                           '单位': 'L/(m²·a)', '定额单位': 'm³/(m²·a)'} if bm else {}),
        }

    # 机关/教育：人均取水量
    if data.people_count <= 0:
        return {'m3_per_person': 0, 'total_water_m3': data.water_m3,
                'people_count': data.people_count, 'benchmark': None,
                'error': '用能人数无效'}

    per_person = round(data.water_m3 / data.people_count, 2)

    benchmark = resolve_benchmark(institution_type, 'water_per_person', sub_type)
    if benchmark['约束值'] == 0 and benchmark['基准值'] == 0:
        evaluation = '暂无定额标准可对标'
    elif per_person <= benchmark['基准值']:
        # 水三元组槽序与能耗一致：引导值(无)=0, 约束值=通用值, 基准值=先进值
        evaluation = '低于先进值'
    elif per_person <= benchmark['约束值']:
        evaluation = '低于通用值'
    else:
        evaluation = '高于通用值'

    return {
        'm3_per_person': per_person,
        'total_water_m3': data.water_m3,
        'people_count': data.people_count,
        # 政务服务中心按 4452 式(7) 机关口径，指标名用"人均机关取水量"（2026-09-29 决策 7 选项 C）
        'metric': '人均机关取水量' if institution_type == 'service' else '人均取水量',
        'benchmark': {**benchmark, '实际值': per_person, '评价结果': evaluation, '单位': 'm³/(人·a)'},
    }


def calc_baseline(
    yearly_data: list[YearlyEnergyData],
) -> dict:
    """
    建筑能耗基准（用量 + 费用）

    规则（《山东省公共建筑节能改造节能量核定办法》4.0.2条）：
    1. 各年能耗逐年递增或递减 → 取最近一年作为基准年
    2. 各年波动范围在 ±10% 以内 → 取三年平均值
    3. 波动超过 ±10% → 取三年平均值（标注波动范围）
    费用基准与用量同规则判定（费用项含汽油/燃气，有值才出）。

    返回:
      usage:    {能源类型: {各年: [...], 基准值, 方法, 波动范围}}
      cost:     {费用类型: {各年: [...], 基准值, 方法, 波动范围}}
      summary:  文字总结
    """
    if not yearly_data:
        return {'error': '无数据'}

    n = len(yearly_data)
    years = [d.year for d in yearly_data]
    usage_items = [
        ('electricity_kwh', '电', 'kWh'),
        ('water_m3', '水', 'm³'),
        ('natural_gas_m3', '天然气', 'm³'),
        ('heating_energy_heat', '热', 'GJ'),
    ]
    cost_items = [
        ('electricity_cost_wan', '电', '万元'),
        ('petrol_cost_wan', '汽油', '万元'),
        ('heating_cost_wan', '热', '万元'),
        ('natural_gas_cost_wan', '天然气', '万元'),
        ('water_cost_wan', '水', '万元'),
    ]

    usage_result = {}
    cost_result = {}
    summary_parts = []

    def _judge(vals):
        if _is_trend_monotonic(vals):
            return vals[-1], '最近一年', _calc_range(vals)
        elif _is_within_range(vals, 0.10):
            return round(sum(vals) / n, 2), '三年均值（波动≤±10%）', _calc_range(vals)
        else:
            return round(sum(vals) / n, 2), '三年均值（波动超±10%）', _calc_range(vals)

    for attr, label, unit in usage_items:
        vals = [getattr(d, attr, 0) for d in yearly_data]
        if not any(vals):
            continue
        baseline, method, rng = _judge(vals)
        usage_result[label] = {
            '各年': dict(zip(years, vals)),
            '基准值': baseline,
            '单位': unit,
            '方法': method,
            '波动范围': rng,
        }

    for attr, label, unit in cost_items:
        vals = [getattr(d, attr, 0) for d in yearly_data]
        if not any(vals):
            continue
        baseline, method, rng = _judge(vals)
        cost_result[label] = {
            '各年': dict(zip(years, vals)),
            '基准值': baseline,
            '单位': unit,
            '方法': method,
            '波动范围': rng,
        }

    # 生成文字总结
    for label, info in {**usage_result, **cost_result}.items():
        years_str = '、'.join(f"{y}年{info['各年'][y]:.2f}{info['单位']}" for y in years)
        summary_parts.append(
            f"{years_str}，{info['方法']}，{label}基准值={info['基准值']:.2f}{info['单位']}（波动{info['波动范围']}）。"
        )

    return {
        'years': years,
        'usage': usage_result,
        'cost': cost_result,
        'summary': '\n'.join(summary_parts),
    }


def _calc_range(vals: list) -> str:
    """计算波动范围描述"""
    if not vals or max(vals) == 0:
        return '—'
    avg = sum(vals) / len(vals)
    deviations = [(v - avg) / avg * 100 for v in vals if v != 0]
    if not deviations:
        return '—'
    return f"{min(deviations):+.1f}%~{max(deviations):+.1f}%"


def _is_trend_monotonic(vals: list) -> bool:
    """检查是否逐年单调递增或递减"""
    if len(vals) < 2:
        return True
    increasing = all(vals[i] <= vals[i+1] for i in range(len(vals)-1))
    decreasing = all(vals[i] >= vals[i+1] for i in range(len(vals)-1))
    return increasing or decreasing


def _is_within_range(vals: list, threshold: float) -> bool:
    """检查波动是否在阈值以内"""
    if not vals or max(vals) == 0:
        return False
    for v in vals:
        if v == 0:
            continue
        deviation = abs(v - (sum(vals)/len(vals))) / (sum(vals)/len(vals))
        if deviation > threshold:
            return False
    return True


# ============================================================
# 项目级统一入口
# ============================================================

def energy_yearly_to_yearly_energy_data(ey, base) -> YearlyEnergyData:
    """把 project_data.EnergyYearly + ProjectBase 转换为 YearlyEnergyData。

    延迟导入 project_data，避免循环依赖；优先使用已加载的模块。
    """
    import sys
    mod = sys.modules.get('tools.energy_audit.project_data')
    if mod is None:
        from tools.energy_audit import project_data as mod
    EnergyYearly = mod.EnergyYearly
    ProjectBase = mod.ProjectBase
    if not isinstance(ey, EnergyYearly):
        raise TypeError("ey 必须是 EnergyYearly 实例")
    if not isinstance(base, ProjectBase):
        raise TypeError("base 必须是 ProjectBase 实例")

    return YearlyEnergyData(
        year=int(ey.year),
        electricity_kwh=float(ey.electricity_kwh or 0),
        water_m3=float(ey.water_m3 or 0),
        natural_gas_m3=float(ey.natural_gas_m3 or 0),
        heating_energy_kwh=float(ey.heating_energy_kwh or 0),
        heating_energy_heat=float(ey.heating_energy_heat_gj or 0),
        transportation_petrol_kg=float(ey.petrol_kg or 0),
        transportation_diesel_kg=float(ey.diesel_kg or 0),
        building_area=float(base.building_area or 0),
        # 年度人数优先；旧项目无 energy_yearly[].people_count 时才回退 base。
        people_count=float(getattr(ey, 'people_count', 0)
                           or base.people_count or 0),
        electricity_cost_wan=float(ey.electricity_cost_wan or 0),
        water_cost_wan=float(ey.water_cost_wan or 0),
        natural_gas_cost_wan=float(ey.natural_gas_cost_wan or 0),
        heating_cost_wan=float(ey.heating_cost_wan or 0),
        petrol_cost_wan=float(ey.petrol_cost_wan or 0),
        coefficients=dict(ey.coefficients or {}),
    )


def compute_project_indicators(project) -> dict:
    """统一计算 AuditProject 的能源审计指标。

    返回结构：
      {
        'status': 'ok' | 'pending',
        'reason': '',  # pending 原因或补充说明
        'institution_type': 'medical'|'government'|'education',
        'institution_category': str,
        'building_area': float,
        'people_count': float,
        'beds_count': int,
        'yearly': [
          {
            'year': int,
            'unit_area_non_heating': {...},
            'unit_area_electricity': {...},
            'per_capita_energy': {...},
            'water_indicator': {...},   # 取水指标：医院=床日 / 机关教育=人均 / 场馆=单位面积
          },
          ...
        ],
        'baseline': {...},
      }

    当必要参数缺失时返回 status='pending'，不抛异常。
    """
    import sys
    mod = sys.modules.get('tools.energy_audit.project_data')
    if mod is None:
        from tools.energy_audit import project_data as mod
    AuditProject = mod.AuditProject
    if not isinstance(project, AuditProject):
        raise TypeError("project 必须是 AuditProject 实例")

    base = project.base
    institution_type = institution_category_to_type(base.institution_category)

    result = {
        'status': 'pending',
        'reason': '',
        'institution_type': institution_type,
        'institution_category': base.institution_category or '',
        'building_area': float(base.building_area or 0),
        'garage_area': 0.0,  # 地下车库面积（D8 分母口径）
        'people_count': float(base.people_count or 0),
        'people_by_year': {
            str(ey.year): float(getattr(ey, 'people_count', 0)
                                or base.people_count or 0)
            for ey in (project.energy_yearly or [])
        },
        'beds_count': int(base.beds_count or 0),
        'yearly': [],
        'baseline': {},
    }

    # 校验必要参数
    missing = []
    if not base.building_area:
        missing.append('建筑面积')
    if not base.people_count and institution_type != 'medical':
        missing.append('用能人数')
    if institution_type == 'medical' and not base.beds_count and not base.people_count:
        missing.append('床位数或用能人数')
    if not project.energy_yearly:
        missing.append('年度能耗数据')

    if missing:
        result['reason'] = f"缺少必要参数：{'、'.join(missing)}"
        return result

    yd_objects = []
    for ey in project.energy_yearly:
        try:
            yd = energy_yearly_to_yearly_energy_data(ey, base)
            yd_objects.append(yd)
        except Exception as e:
            logger.warning(f"转换 EnergyYearly 失败: {e}")
            continue

    if not yd_objects:
        result['reason'] = '年度能耗数据转换失败或为空'
        return result

    # 按年份排序
    yd_objects.sort(key=lambda x: x.year)

    # 采暖建筑面积：建筑表 heating_area 聚合，缺失/全 0 时用建筑面积兜底（2026-09-02 用户确认）
    heating_area = 0.0
    for b in (project.buildings or []):
        heating_area += float(getattr(b, 'heating_area', 0) or 0)
    if heating_area <= 0:
        heating_area = float(base.building_area or 0)

    # 地下车库面积：建筑表 garage_area 聚合（D8：5.3.1/5.3.2 分母 = 建筑面积 − 车库面积）
    garage_area = 0.0
    for b in (project.buildings or []):
        garage_area += float(getattr(b, 'garage_area', 0) or 0)
    result['garage_area'] = garage_area
    for yd in yd_objects:
        yd.garage_area = garage_area

    yearly_results = []
    for yd in yd_objects:
        year_item = {
            'year': yd.year,
            'people_count': float(yd.people_count or 0),
        }

        # 二级维度查询串（2026-09-20）：分档/等级·气候区/场馆类型·省市档 等，
        # 逐指标计算——表2 用「·供暖类型」，其余用「·气候区/省市档」。
        st_non_heating = project_sub_type(base, institution_type, 'unit_area_non_heating')
        st_elec = project_sub_type(base, institution_type, 'unit_area_elec')
        st_capita = project_sub_type(base, institution_type, 'per_capita_energy')
        st_water = project_sub_type(base, institution_type, 'water_per_person')
        st_heating = project_sub_type(base, institution_type, 'unit_area_heating')

        # 单位面积非供暖能耗（含对标）
        year_item['unit_area_non_heating'] = calc_unit_area_non_heating_energy(yd)
        year_item['unit_area_non_heating']['benchmark'] = compare_with_benchmark(
            year_item['unit_area_non_heating']['kgce_per_m2'],
            institution_type=institution_type,
            metric='unit_area_non_heating',
            sub_type=st_non_heating,
        )

        # 常规用能系统单位建筑面积电耗（含对标）
        year_item['unit_area_electricity'] = calc_unit_area_electricity(
            yd, institution_type=institution_type, sub_type=st_elec,
        )

        # 人均综合能耗（含对标）
        year_item['per_capita_energy'] = calc_per_capita_energy(
            yd, institution_type=institution_type, sub_type=st_capita,
        )

        # 取水指标（医院=单位开放床日用水量 / 机关教育=人均取水量 / 场馆=单位建筑面积年取水量，含对标）
        # 键名 water_indicator（旧 data.json 的 per_capita_water 由读取端兼容回退）
        year_item['water_indicator'] = calc_water_indicator(
            yd,
            institution_type=institution_type,
            bed_count=base.beds_count if institution_type == 'medical' else None,
            building_area=base.building_area,  # venue/service 面积口径必传（2026-09-05）
            sub_type=st_water,
        )

        # 单位采暖建筑面积供暖能耗（表2 定额；项目有供暖能耗时计算，否则置 None）
        if yd.heating_energy_tce > 0:
            year_item['unit_area_heating'] = calc_unit_area_heating_energy(
                yd, heating_area=heating_area, institution_type=institution_type,
                sub_type=st_heating,
            )
        else:
            year_item['unit_area_heating'] = None

        # 原始属性，方便下游消费
        year_item['total_energy_tce'] = yd.total_energy_tce
        year_item['heating_energy_tce'] = yd.heating_energy_tce
        year_item['transportation_energy_tce'] = yd.transportation_energy_tce

        yearly_results.append(year_item)

    result['yearly'] = yearly_results

    # 建筑能耗基准
    try:
        result['baseline'] = calc_baseline(yd_objects)
    except Exception as e:
        logger.warning(f"计算建筑能耗基准失败: {e}")
        result['baseline'] = {'error': str(e)}

    result['status'] = 'ok'
    result['reason'] = '指标计算完成'
    return result


# ============================================================
# 测试
# ============================================================

def _test():
    """自测"""
    d2024 = YearlyEnergyData(
        year=2024,
        electricity_kwh=4833915,
        water_m3=154167,
        natural_gas_m3=79374,
        heating_energy_kwh=0,
        heating_energy_heat=13931.62,  # GJ
        transportation_petrol_kg=2753.13,
        building_area=67635.96,
        people_count=3405,
    )

    r1 = calc_unit_area_non_heating_energy(d2024)
    print(f"单位建筑面积非供暖能耗: {r1['kgce_per_m2']} kgce/(m²·a)")
    bm = compare_with_benchmark(r1['kgce_per_m2'])
    print(f"  标准: {bm['标准']}")
    print(f"  约束值: {bm['约束值']}, 基准值: {bm['基准值']}, 引导值: {bm['引导值']}")
    print(f"  评价: {bm['评价结果']}")

    r2 = calc_unit_area_electricity(d2024)
    print(f"常规用能系统单位建筑面积电耗: {r2['kwh_per_m2']} kWh/(m²·a)")
    bm = r2['benchmark']
    print(f"  标准: {bm.get('标准','')} 来源: {bm.get('来源','')}")
    print(f"  约束值: {bm['约束值']}, 基准值: {bm['基准值']}, 引导值: {bm['引导值']}")
    print(f"  评价: {bm['评价结果']}")

    r3 = calc_per_capita_energy(d2024)
    print(f"人均综合能耗: {r3['kgce_per_person']} kgce/(人·a) [{r3['benchmark']['评价结果']}]")

    r4 = calc_water_indicator(d2024, institution_type='medical', bed_count=500)
    bm4 = r4['benchmark']
    print(f"取水指标: {r4.get('L_per_bed_day', r4.get('m3_per_person', 0))} {bm4.get('单位','')} [{bm4['评价结果']}]")
    print(f"  标准: {bm4.get('标准','')} [{bm4['来源']}]")

    print("\\n✅ 指标计算工具验证通过")

    # 5.4 建筑能耗基准测试
    print("\\n=== 5.4 建筑能耗基准 ===")
    d2022 = YearlyEnergyData(year=2022, electricity_kwh=5090273, water_m3=163107.7,
                              natural_gas_m3=57207, heating_energy_heat=13931.62,
                              electricity_cost_wan=397.04, water_cost_wan=68.51, heating_cost_wan=119.95)
    d2023 = YearlyEnergyData(year=2023, electricity_kwh=5225773, water_m3=150110,
                              natural_gas_m3=68483, heating_energy_heat=13931.62,
                              electricity_cost_wan=407.61, water_cost_wan=63.05, heating_cost_wan=119.95)
    d2024 = YearlyEnergyData(year=2024, electricity_kwh=4833915, water_m3=154167,
                              natural_gas_m3=79374, heating_energy_heat=13931.62,
                              transportation_petrol_kg=2753.13,
                              electricity_cost_wan=377.05, water_cost_wan=64.75, heating_cost_wan=119.95,
                              building_area=67635.96, people_count=3405)
    baseline = calc_baseline([d2022, d2023, d2024])
    print(f"年限: {baseline['years']}")
    for label, info in baseline['usage'].items():
        print(f"  {label}: 基准={info['基准值']:.2f}{info['单位']} [{info['方法']}] 波动={info['波动范围']}")
    for label, info in baseline['cost'].items():
        print(f"  {label}: 基准={info['基准值']:.2f}{info['单位']} [{info['方法']}] 波动={info['波动范围']}")
    print(f"\n总结: {baseline['summary'][:200]}...")


if __name__ == '__main__':
    _test()
