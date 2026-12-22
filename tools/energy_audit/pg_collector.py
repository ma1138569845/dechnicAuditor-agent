"""
PG数据采集器 —— datacollection agent v2 tool
先查PG数据库中已有的项目数据，再报告缺失项供用户补充。

作者: 马天远 | 版本: 2.1.0 | 日期: 2026-08-03
prod - serial number - 3
"""

from datetime import datetime
import calendar
import re
import sys

from dataclasses import fields
from typing import Any, Dict, List, Tuple

from tools.energy_audit import PgDataQuery
from tools.energy_audit._paths import PROJECT_ROOT

from tools.energy_audit.project_data import (
    AuditProject, ProjectBase, BuildingInfo, EnergyYearly, EnergyMonthly,
    EnergyAnomaly,
    Equipment, MeteringInfo, ManagementInfo, EnergySaving, SharedOfficeUnit,
    TeamMember, CoopMember, ImageItem,
    save_project, SourceResolver, first_non_empty_source,
    is_valid_coefficient, total_building_area,
    normalize_photo_category, photo_category_for_equipment,
    dedupe_image_items, extract_equipment_image_fields,
    chapter6_route_for_equipment,
)
from tools.energy_audit.indicators import compute_project_indicators, COEFFICIENT_RANGES
from tools.energy_audit.institution_classifier import classify_institution
from tools.energy_audit.dept_dict import (
    DictionaryCodeError,
    resolve_unit_codes,
)
from tools.energy_audit.file_resolver import (
    enrich_energy_saving_images,
    enrich_management_info,
    enrich_meter_ledger,
    parse_file_ids,
    resolve_attachment_urls,
    download_attachment_images,
)

# ts_customer_info.field_type → ProjectBase.unit_type（审计类型）
_FIELD_TYPE_UNIT = {
    '10': '公共机构',
    '20': '公共建筑',
    '30': '工业企业',
}


def province_default_for_unit_type(unit_type: str) -> str:
    """公共建筑不能继承旧项目的山东默认值。"""
    return '' if str(unit_type or '').strip() == '公共建筑' else '山东'


def _add_dictionary_collection_gaps(result: dict[str, Any]) -> None:
    """把地区字典路由必需、但数据库未提供的字段列入补采清单。"""
    customer = (
        (result or {}).get('found', {}).get('customer_info', {}) or {}
    )
    field_type = str(customer.get('field_type') or '').strip()
    unit_type = _FIELD_TYPE_UNIT.get(field_type, '')
    province = str(customer.get('province') or '').strip()
    if unit_type != '公共建筑' or province:
        return

    missing = result.setdefault('missing', [])
    label = '所属省份（公共建筑类型路由必需）'
    if label not in missing:
        missing.append(label)


def resolve_customer_codes(
    customer: dict[str, Any],
) -> tuple[str, dict[str, str]]:
    """按 ``field_type + province`` 解释平台单位类型码。

    失败时仍返回原始码，并附带 ``error``，供采集链提示补采；公共建筑不得
    回退到单位名分类器。
    """
    field_type = str((customer or {}).get('field_type') or '').strip()
    unit_type = _FIELD_TYPE_UNIT.get(field_type, '')
    province = str((customer or {}).get('province') or '').strip()
    unit_func = str((customer or {}).get('customer_func') or '').strip().upper()
    children_func = str(
        (customer or {}).get('children_func') or ''
    ).strip().upper()
    try:
        resolved = resolve_unit_codes(
            unit_func,
            children_func,
            unit_type=unit_type,
            province=province,
        )
        return resolved['category_label'], resolved
    except DictionaryCodeError as exc:
        print(
            "[datacollection v2] ⚠️ 平台单位类型码未解析："
            f"field_type={field_type or '空'!r}, unit_type={unit_type or '空'!r}, "
            f"province={province or '空'!r}, customer_func={unit_func or '空'!r}, "
            f"children_func={children_func or '空'!r}；{exc}"
        )
        return '', {
            'unit_type': unit_type,
            'region': province,
            'customer_func': unit_func,
            'children_func': children_func,
            'category_label': '',
            'children_label': '',
            'family': 'public_building' if unit_type == '公共建筑' else 'public_institution',
            'public_building_subtype': '',
            'star': '',
            'agency_level': '',
            'venue_type': '',
            'hospital_level': '',
            'hospital_specialty': '',
            'dictionary_type': '',
            'dictionary_label': '',
            'error': str(exc),
        }


def chapter6_code_context(resolved: dict[str, str]) -> tuple[str, str]:
    """第6章只接收无命名空间歧义的旧公共机构码。"""
    if str(resolved.get('unit_type') or '') == '公共建筑':
        return '', ''
    return (
        str(resolved.get('customer_func') or ''),
        str(resolved.get('children_func') or ''),
    )


# ============================================================
# collect_from_pg — 从 PG 数据库采集项目数据
# ============================================================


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


def collect_from_pg(project_name: str, version_code: str | None = None) -> dict[str, Any]:
    """从PG数据库采集指定项目的全部数据。

    version_code 为空则草稿优先（最新数据）；有值则锁定该正式快照。

    返回: {found: {...}, missing: [...], project_id: ..., version_code: ...}
    连接生命周期由本函数统一管理：try/finally 保证任意分支/异常下均释放连接。
    """
    pg = PgDataQuery(version_code=version_code)
    pg.connect()
    try:
        result = _collect_from_pg_impl(pg, project_name)
        found = result.get('found', {})
        customer = found.get('customer_info', {}) or {}
        project = found.get('project', {}) or {}
        unit_name = project.get('unit_name') or project_name
        classified_cat, _ = classify_institution(unit_name)
        _add_dictionary_collection_gaps(result)
        dict_cat, resolved_codes = resolve_customer_codes(customer)
        is_public_building = resolved_codes.get('unit_type') == '公共建筑'
        institution_category = dict_cat or (
            '' if is_public_building
            else (classified_cat if classified_cat != '未分类' else '')
        )
        unit_func, children_func = chapter6_code_context(resolved_codes)
        found['equipment'] = _with_chapter6_routes(
            found.get('equipment', []),
            unit_func=unit_func,
            children_func=children_func,
            institution_category=institution_category,
            unit_name=unit_name,
            unit_type=str(resolved_codes.get('unit_type') or ''),
        )
        result["version_code"] = pg.version_code
        return result
    finally:
        pg.disconnect()


def _looks_like_test(*values) -> bool:
    """测试数据闸：任一文本字段含"测试/test"即判为测试数据。

    背景（2026-09-28）：`ts_institution_solar` 实测存在测试行——山东省立医院东院区
    4 行里 3 行 roof_utilization_form='测试测试'，另有 1 行 roof_utilization_form='测试'
    且 has_solar_utilization=1。版本归一（草稿优先）后取到的正是那行测试数据，
    若不过闸就会把"已建光伏"写进报告——**测试行不得落盘、不得进报告结论**。
    """
    for v in values:
        s = str(v or '')
        if '测试' in s or 'test' in s.lower():
            return True
    return False


_WATER_PLACEHOLDERS = {'无', '暂无', '没有', '未知', '不涉及', '无此项', '/', '-', '—', '0'}


def _water_field_ok(value) -> bool:
    """附属用水登记字段是否有信息量（2026-10-15 新增）。

    背景：绿化/其他/道路冲洗三张表实测大量占位行——`water_system='无'`、
    `irrigation_source='暂无'`、`water_type='1'`（纯数字码）、`other_desc='测试'`。
    照单全收会让 5.2.2 段1 写出"道路冲洗用水"这类**单位并不存在**的用水项。

    判据：去掉首尾空白后，非空、不在占位词表内、且不是纯数字/纯标点。
    """
    s = str(value or '').strip()
    if not s or s in _WATER_PLACEHOLDERS:
        return False
    if s.isdigit():
        return False
    return any(ch.isalnum() or '\u4e00' <= ch <= '\u9fff' for ch in s)


def collect_water_aux(pg, customer_id, result: dict[str, Any]) -> None:
    """附属用水登记（绿化 / 其他 / 道路冲洗）→ result['found']['water_aux']。

    2026-10-15 接入：这是 5.2.2 段1「用水构成句」的唯一依据。此前这三张表在这条链上
    **没有任何读取方**（全仓 grep 零命中），于是"绿化灌溉用水"只能由写作层自由发挥——
    实测岚山医院在 ts_institution_water_greening 确有登记（全部浇灌 / 市政自来水），
    但 data.json 里没有字段，报告里那句话既无据可查、也无法核对。

    ⚠️ 落盘前过一道"有无意义"闸：这三张表存在大量占位行（`water_system='无'`、
    `irrigation_source='暂无'`、`water_type='1'` 纯数字码、`other_desc='测试'`），
    照单全收会让 5.2.2 写出"道路冲洗用水"这类**单位并不存在**的用水项。
    判据见 `_water_field_ok`；测试行与 solar 同口径，不落盘。

    就地修改 result（found/missing），不抛异常——表缺失/权限问题不得阻塞采集链。
    """
    water_aux: dict[str, Any] = {}
    for key, label, fn in (
        ('greening', '绿化用水', pg.get_water_greening),
        ('other', '其他用水', pg.get_water_other),
        ('road', '道路冲洗用水', pg.get_water_road),
    ):
        try:
            rows = fn(customer_id=customer_id) or []
        except Exception as exc:
            rows = []
            result['missing'].append(f'附属用水登记·{label}读取失败（{exc}）')
        kept = []
        for r in rows:
            img_ids, img_fields = extract_equipment_image_fields(r, '用水设施')
            item = {
                'irrigation_type': (str(r.get('irrigation_type') or '')).strip(),
                'irrigation_source': (str(r.get('irrigation_source') or '')).strip(),
                'water_system': (str(r.get('water_system') or '')).strip(),
                'water_type': (str(r.get('water_type') or '')).strip(),
                'year_water': _num(r.get('year_water'), None),
                'year_water_value': r.get('year_water_value'),
                # 单独计量（0/1；None=未登记）——7.1.1 厨房/空调供暖/灌溉分项判定
                'is_metering': r.get('is_metering'),
                'desc': (str(r.get('other_desc') or '')).strip(),
                'img_ids': img_ids,
                'img_fields': img_fields,
            }
            if not any(_water_field_ok(item[k]) for k in
                       ('irrigation_type', 'irrigation_source', 'water_system', 'water_type')):
                continue                       # 全字段都是占位值 → 该行没有信息量
            if _looks_like_test(item['desc'], item['irrigation_source'],
                                item['water_system'], item['water_type']):
                continue                       # 测试行不落（与 solar 同口径）
            kept.append(item)
        if kept:
            water_aux[key] = kept
        elif rows:
            result['missing'].append(f'附属用水登记·{label}只有占位/测试行（需在平台重新填报）')
    if water_aux:
        result['found']['water_aux'] = water_aux
    else:
        result['missing'].append('附属用水登记（绿化/其他/道路冲洗：三表均无有效记录）')


def _yn(v, yes='有', no='无'):
    if v is None:
        return ''
    try:
        return yes if int(v) == 1 else no
    except (TypeError, ValueError):
        return ''


def _resolve_auditor(sr, pg_project: dict, excel_data: dict) -> str:
    """审计机构名称解析：PG 中疑似测试数据（含'测试'）时回退默认正式机构名。"""
    val = sr.resolve('auditor',
                     ('PG', pg_project),
                     ('Excel', excel_data),
                     ('default', '同方德诚（山东）科技股份公司'))
    if val and '测试' in str(val):
        return '同方德诚（山东）科技股份公司'
    return val


def _official_auditor_org(pg, brand: str = '德诚') -> dict:
    """从 ts_register_dept 取最新一条不含"测试"的正式机构记录（2026-09-18 新增）。

    事故背景：某项目 ts_project_dept 里存的是测试记录（名称"同方德诚测试公司-1"、
    地址"<被审计单位名>-<地址>"这种拼接串），① 分支直接采用后未过滤，
    导致 ② 分支的"测试"过滤永远不生效 → 报告/盖章出现测试机构名。
    """
    try:
        regs = pg.get_register_info(dept_name=brand) or []
    except Exception:
        regs = []
    for reg in regs:
        name = str(reg.get('dept_name') or '')
        if not name or '测试' in name:
            continue
        return {
            'name': name,
            'address': reg.get('address') or '',
            'contact': reg.get('contact') or '',
            'mobile': reg.get('mobile') or '',
        }
    return {}


_MEDICAL_SPECIFIC_HINTS = ('医院', '卫生院', '妇幼', '保健', '疗养', '诊所', '卫生服务')


def _build_public_building_block(found: dict[str, Any]) -> dict[str, Any]:
    """浙江公共建筑（DB33/T 760）5.3 取数块。

    只将**平台已登记**的客房床位数 `hotel_bed_num` 与年出租床位数
    `annual_rented_bed_num` 落入项目数据，并按（年出租床位 ÷（客房床位 × 365））
    计算床位出租率。平台未登记的补充床位数、加床、日租房等不反推，保持原值。
    """
    beds = _int(found.get('hotel_bed_num'), 0)
    rented = _int(found.get('annual_rented_bed_num'), 0)
    block: dict[str, Any] = {}
    if beds:
        block['hotel_bed_num'] = beds
    if rented:
        block['annual_rented_bed_num'] = rented
    if beds and rented:
        block['occupancy'] = round(rented / (beds * 365), 4)
        block['occupancy_basis'] = '平台登记年出租床位数 ÷（客房床位数×365）'
    return block


def _people_parts_warnings(staff_parts: dict) -> list:
    """用能人数四要素的合理性告警（**只告警、不改值**，交人核）。

    缘起（2026-09-22 实测）：山东省立医院东院区的 scene 四要素是 11/11/11/11
    （明显是占位/演示数据），照口径求和会得出"用能人数 44 人"——大型医院写 44 人，
    人均综合能耗会荒谬爆表。按"可疑就显式告警、不静默降级"的原则：
    值照实落盘（可审计），同时把疑点写进 `missing` 提醒核实。
    """
    keys = ('work_staff', 'logistics_staff', 'clinic_num', 'bed_num')
    vals = [int((staff_parts or {}).get(k) or 0) for k in keys]
    nz = [v for v in vals if v > 0]
    warns = []
    if len(nz) >= 3 and len(set(nz)) == 1:
        warns.append(f"用能人数要素取值完全相同（各 {nz[0]}），疑似占位/演示数据，"
                     f"请核实 ts_institution_scene 的 work_staff/logistics_staff/clinic_num/bed_num")
    if vals[3] and sum(vals) < vals[3]:
        warns.append("用能人数合计小于床位数，口径异常，请核实")
    return warns


def _pg_people_count(pg_result: dict, institution_category: str = '',
                     specific_type: str = ''):
    """PG 侧的「用能人数」口径（2026-09-22 用户确认）。

    医疗机构 = 在岗在编（work_staff）+ 各类编外（logistics_staff）
             + 门诊人数（clinic_num）+ 床位数（bed_num）；
    其他机构类型 = 在岗员工（work_staff）+ 各类编外（logistics_staff）。

    - 四个分项来自 `ts_institution_scene`，由 collect_from_pg 落在
      `found['staff_parts']`（有值时）。
    - 严格按标准式还应含"床位占用比例""年门诊人次/365"，但 DB 无对应列；
      采集侧用等价要素求和（门诊取人数、床位按满床），报告按此口径表述。
    - 返回 None 表示 PG 无可用值 → 交给 SourceResolver 走 Excel / default 兜底。
    """
    found = (pg_result or {}).get('found') or {}
    parts = found.get('staff_parts') or {}
    cat, spec = str(institution_category or ''), str(specific_type or '')
    is_medical = ('医疗' in cat) or any(k in spec for k in _MEDICAL_SPECIFIC_HINTS)
    total = _people_count_from_parts(parts, is_medical)
    if total > 0:
        return total
    return found.get('people_count')


def _people_count_from_parts(parts: dict, is_medical: bool) -> int:
    """按机构类型汇总同一年的用能人数要素。"""
    parts = parts or {}
    total = sum(int(parts.get(k) or 0)
                for k in ('work_staff', 'logistics_staff'))
    if is_medical:
        total += sum(int(parts.get(k) or 0)
                     for k in ('clinic_num', 'bed_num'))
    return total


def _pg_people_by_year(scenes: list, institution_category: str = '',
                       specific_type: str = '') -> dict[int, int]:
    """从全部年度场景记录生成 {year: 当年用能人数}。

    `ts_institution_scene` 按年保存 work_staff / logistics_staff /
    clinic_num / bed_num。此前只选一年写入 base.people_count，导致
    最新年人数覆盖全部报告年度；这里保留每个有场景记录年份的独立值。
    """
    cat, spec = str(institution_category or ''), str(specific_type or '')
    is_medical = ('医疗' in cat) or any(k in spec for k in _MEDICAL_SPECIFIC_HINTS)
    by_year: dict[int, int] = {}
    for scene in scenes or []:
        scene = scene or {}
        year = _int(scene.get('year'), 0)
        if year <= 0:
            continue
        parts = {
            'work_staff': _int(scene.get('work_staff'), 0),
            'logistics_staff': _int(scene.get('logistics_staff'), 0),
            'clinic_num': _int(scene.get('clinic_num'), 0),
            'bed_num': _int(scene.get('bed_num'), 0),
        }
        total = _people_count_from_parts(parts, is_medical)
        if total > 0:
            by_year[year] = total
    return by_year


def _expand_energy_monthly(energy_yearly) -> list:
    """从 EnergyYearly 的 monthly_* 列表展开为 EnergyMonthly 行（第5章图表用）。"""
    rows = []
    for ey in energy_yearly:
        me = getattr(ey, 'monthly_electricity_kwh', None) or []
        mw = getattr(ey, 'monthly_water_m3', None) or []
        mg = getattr(ey, 'monthly_natural_gas_m3', None) or []
        for m in range(12):
            rows.append(EnergyMonthly(
                year=ey.year, month=m + 1,
                electricity_kwh=float(me[m]) if m < len(me) else 0,
                water_m3=float(mw[m]) if m < len(mw) else 0,
                natural_gas_m3=float(mg[m]) if m < len(mg) else 0,
            ))
    return rows


def _bool_cn(v, yes='是', no='否'):
    return _yn(v, yes, no)


def _num(v, default=0.0):
    if v is None:
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _int(v, default=0):
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _date(v):
    if v is None:
        return ''
    try:
        return v.isoformat()
    except AttributeError:
        return str(v) if v else ''


def parse_audit_year_range(audit_year) -> tuple[str, str]:
    """把 ts_institution_project.audit_year 解析为 (audit_start, audit_end)。

    示例：
      2022-5~2022-10  → ('2022年5月', '2022年10月')
      2023~2024       → ('2023年', '2024年')
      2025            → ('2025年', '2025年')
    """
    if audit_year is None:
        return '', ''
    text = str(audit_year).strip()
    if not text:
        return '', ''
    parts = [p.strip() for p in re.split(r'[~～至—–]+', text) if p.strip()]
    if not parts:
        return '', ''
    start = _format_audit_year_part(parts[0])
    end = _format_audit_year_part(parts[1] if len(parts) > 1 else parts[0])
    return start, end


def _format_audit_year_part(part: str) -> str:
    matched = re.match(r'^(\d{4})(?:[-./年](\d{1,2}))?月?$', part.strip())
    if not matched:
        return part
    year, month = matched.group(1), matched.group(2)
    if month:
        return f"{year}年{int(month)}月"
    return f"{year}年"


def parse_data_year_range(data_year) -> tuple[str, str]:
    """把单个年度字段解析为 (data_start, data_end) ISO 日期。

    示例：
      2023~2024       → ('2023-01-01', '2024-12-31')
      2022-5~2022-10  → ('2022-05-01', '2022-10-31')
      2025            → ('2025-01-01', '2025-12-31')
    """
    if data_year is None:
        return '', ''
    text = str(data_year).strip()
    if not text:
        return '', ''
    parts = [p.strip() for p in re.split(r'[~～至—–]+', text) if p.strip()]
    if not parts:
        return '', ''
    start = _format_data_year_part(parts[0], is_end=False)
    end = _format_data_year_part(parts[1] if len(parts) > 1 else parts[0], is_end=True)
    return start, end


def parse_data_period(reference_year, audit_year) -> tuple[str, str]:
    """合并 reference_year + audit_year：起点取最早，终点取最晚。

    示例：reference_year=2023~2024, audit_year=2025
      → ('2023-01-01', '2025-12-31')
    """
    starts, ends = [], []
    for raw in (reference_year, audit_year):
        start, end = parse_data_year_range(raw)
        if start:
            starts.append(start)
        if end:
            ends.append(end)
    if not starts or not ends:
        return '', ''
    return min(starts), max(ends)


def _format_data_year_part(part: str, is_end: bool) -> str:
    matched = re.match(r'^(\d{4})(?:[-./年](\d{1,2}))?月?$', part.strip())
    if not matched:
        return ''
    year = int(matched.group(1))
    month = int(matched.group(2)) if matched.group(2) else None
    if month:
        if is_end:
            last = calendar.monthrange(year, month)[1]
            return f"{year:04d}-{month:02d}-{last:02d}"
        return f"{year:04d}-{month:02d}-01"
    if is_end:
        return f"{year:04d}-12-31"
    return f"{year:04d}-01-01"


def _sunshade(v):
    if v is None or v == '':
        return ''
    s = str(v).strip()
    mapping = {'1': '外遮阳', '2': '中遮阳', '3': '内遮阳',
               '外': '外遮阳', '中': '中遮阳', '内': '内遮阳'}
    return mapping.get(s, s)


def _collect_from_pg_impl(pg: PgDataQuery, project_name: str) -> dict[str, Any]:
    """collect_from_pg 的实现体。统一通过 PgDataQuery 查询，避免硬编码字段与实际表结构不一致。"""
    result = {
        'found': {},
        'missing': [],
        'project_id': None,
    }

    # ---- 1. 查找项目 ----
    proj = pg.find_project_by_name(project_name)
    if not proj:
        # 兜底（2026-09-23）：平台可能把"规范全称"那条项目记录**软删**（deleted=1），
        # 只留简称行——实测：报告用「莘县中医医院」，而存活行 audited_name 是「中医医院」。
        # 上面那次查询是 `audited_name ILIKE '%请求名%'`，简称装不下全称 → 反向匹配不到 →
        # **静默什么都不采**（全字段回退 default），当日事故就是这么被卡住的。
        # 这里补"反向包含匹配"：请求名里包含某个存活 audited_name；取最长者（更具体），
        # 同长取最新（get_institution_project 已按 create_time DESC），并显式告警。
        try:
            live_projects = pg.get_institution_project() or []
        except Exception as e:
            live_projects = []
            result['missing'].append(f'项目反查失败（项目表查询异常：{e}）')
        needle = str(project_name or '').strip()
        cands = [r for r in live_projects
                 if needle and str(r.get('audited_name') or '').strip()
                 and needle.find(str(r['audited_name']).strip()) >= 0]
        if cands:
            cands.sort(key=lambda r: len(str(r.get('audited_name') or '')), reverse=True)
            proj = cands[0]
            result['missing'].append(
                f"项目名不精确：按「{project_name}」未直接命中，已按存活记录"
                f"「{proj.get('audited_name')}」继续采集（平台可能已把规范全称那条软删）——请核对")
    if not proj:
        result['missing'].append('项目基本信息（未在PG中找到该项目；已试 audited_name 正向模糊 与 反向包含）')
        return result

    result['project_id'] = proj['id']
    customer_id = proj.get('customer_id')

    result['found']['project'] = {
        'unit_name': proj.get('audited_name', ''),
        'contact_person': proj.get('audited_person', ''),
        'contact_phone': proj.get('audited_tel', ''),
        'auditor': proj.get('audit_dept_name', ''),
    }
    # ---- 委托单位（2026-09-29 接线）----
    # ts_institution_project.commission_id → ts_commission_unit(unit_name, area_name)。
    # 口径（用户 2026-09-29 定）：**直接用平台数据，不做测试数据闸/质量过滤**——平台填什么落什么。
    # 此前"委托单位"整条链没有字段，报告 1.1 的委托句只能凭记忆写（烟台曾写出"烟台黄渤海新区
    # 大数据中心"这种无源专名，被变量闸门判 P0）。现改为数据驱动：有值写单位名，无值不写。
    commission_id = proj.get('commission_id')
    commission = pg.get_commission_unit(commission_id) if commission_id else None
    if commission:
        result['found']['project']['entrust_unit'] = (commission.get('unit_name') or '').strip()
        result['found']['project']['entrust_unit_area'] = (commission.get('area_name') or '').strip()
    elif commission_id:
        result['missing'].append(
            f'委托单位（commission_id={commission_id} 在 ts_commission_unit 无对应记录）')
    if proj.get('commission_person'):
        result['found']['project']['entrust_person'] = str(proj['commission_person']).strip()
    # 审计时间：DB 创建项目时间 ~ 报告生成时间（2026-09-03 用户确认）
    # 审计期/基准期：项目表 audit_year / reference_year，格式 YYYY年M月—YYYY年M月（全角破折号，2026-09-05 用户确认）
    def _fmt_ym(dt):
        try:
            return f"{dt.year}年{dt.month}月"
        except AttributeError:
            return str(dt) if dt else ''
    ct = proj.get('create_time')
    if ct:
        result['found']['project']['audit_start'] = _fmt_ym(ct)
    result['found']['project']['audit_end'] = _fmt_ym(datetime.now())
    if proj.get('audit_year'):
        result['found']['project']['audit_year'] = proj['audit_year']
        a_start, a_end = parse_audit_year_range(proj['audit_year'])
        # create_time 为空时审计开始时间回退审计期起点
        if not ct and a_start:
            result['found']['project']['audit_start'] = a_start
        if a_start and a_end:
            result['found']['project']['audit_period'] = f"{a_start}—{a_end}"
    if proj.get('reference_year'):
        result['found']['project']['data_year'] = proj['reference_year']
        r_start, r_end = parse_audit_year_range(proj['reference_year'])
        if r_start and r_end:
            result['found']['project']['base_period'] = f"{r_start}—{r_end}"
    data_start, data_end = parse_data_period(
        proj.get('reference_year'), proj.get('audit_year')
    )
    if data_start:
        result['found']['project']['data_start'] = data_start
    if data_end:
        result['found']['project']['data_end'] = data_end
    result['found']['project'].update({
        'commission_person': proj.get('commission_person', ''),
        'commission_tel': proj.get('commission_tel', ''),
        'status': proj.get('status', ''),
        'remark': proj.get('remark', ''),
        'energy_codes': proj.get('energy_codes', ''),
        'audit_template': proj.get('audit_template', ''),
    })

    # ---- 1.3 审计机构信息（能源审计机构信息表数据源，2026-09-03 用户确认新链路）----
    # ① 优先：按项目 id 查 ts_project_dept（机构名称/地址/负责人/联系方式），有值逐字段采用；
    # ② 名称/地址兜底：按 project 的 audit_dept_name 查 ts_register_dept（含"测试"过滤，
    #    取同品牌"德诚"不含"测试"的最新记录）；
    # ③ 负责人/联系方式：仅 ts_project_dept 一个来源，无值则空，不查其他表。
    audit_org = {}
    # ① 项目级审计机构信息表
    try:
        pd_rows = pg.get_project_dept(project_id=result['project_id']) or []
        if pd_rows:
            pd = pd_rows[0]
            if pd.get('dept_name'):
                audit_org['audit_org_name'] = pd['dept_name']
            if pd.get('address'):
                audit_org['audit_org_address'] = pd['address']
            audit_org['audit_org_contact'] = pd.get('contact') or ''
            audit_org['audit_org_phone'] = pd.get('mobile') or ''
    except Exception:
        pass
    # ② 名称/地址兜底：ts_register_dept
    if not audit_org.get('audit_org_name') or not audit_org.get('audit_org_address'):
        try:
            regs = pg.get_register_info(dept_name=proj.get('audit_dept_name', '')) or []
            if regs:
                reg = regs[0]
                if not audit_org.get('audit_org_name') and '测试' not in str(reg.get('dept_name', '')):
                    audit_org['audit_org_name'] = reg.get('dept_name', '')
                if not audit_org.get('audit_org_address') and reg.get('address'):
                    audit_org['audit_org_address'] = reg.get('address')
            if not audit_org.get('audit_org_name'):
                # 名称含"测试"或未查到：取 register_dept 中同品牌（德诚）不含"测试"的最新记录
                try:
                    regs_all = pg.get_register_info(dept_name='德诚') or []
                    for r in regs_all:
                        if r.get('dept_name') and '测试' not in str(r.get('dept_name')):
                            audit_org['audit_org_name'] = r.get('dept_name')
                            if not audit_org.get('audit_org_address') and r.get('address'):
                                audit_org['audit_org_address'] = r.get('address')
                            break
                except Exception:
                    pass
        except Exception:
            pass
    # 兜底：仍无机构名时取项目表 audit_dept_name
    if not audit_org.get('audit_org_name'):
        audit_org['audit_org_name'] = proj.get('audit_dept_name', '')
    # ③ 负责人/联系方式：仅 ts_project_dept，无值保持空（不查别的表）
    audit_org.setdefault('audit_org_contact', '')
    audit_org.setdefault('audit_org_phone', '')

    # ④ 测试值过滤 + 权威回退（2026-09-18 新增，源于真实事故）
    #    ① 分支取到的 ts_project_dept 常是测试记录（名称含"测试"、地址是"<被审计单位>-<地址>"拼接串），
    #    必须在 ① 之后统一过滤，否则只会走 ② 的过滤形同虚设。
    _unit = str(proj.get('audited_name') or proj.get('unit_name') or '')
    _name = str(audit_org.get('audit_org_name') or '')
    _addr = str(audit_org.get('audit_org_address') or '')
    if ('测试' in _name) or (_unit and _unit in _addr):
        _official = _official_auditor_org(pg)
        if _official.get('name'):
            audit_org['audit_org_name'] = _official['name']
        if _official.get('address'):
            audit_org['audit_org_address'] = _official['address']
    # 负责人/联系方式：按 2026-09-02 用户确认口径以项目表 audit_dept_person/tel 为准
    _person = str(proj.get('audit_dept_person') or '').strip()
    _tel = str(proj.get('audit_dept_tel') or '').strip()
    _contact = str(audit_org.get('audit_org_contact') or '')
    if _person and (not _contact or '测试' in _contact or _contact in ('联系人姓名', '演示用户')):
        audit_org['audit_org_contact'] = _person
    if _tel:
        audit_org['audit_org_phone'] = _tel
    result['found']['project'].update(audit_org)

    # ---- 1.5 客户信息 ----
    if customer_id:
        cust = pg.get_customer_info(customer_id=customer_id)
        if cust:
            customer = dict(cust[0])
            district_id = customer.get('district_id')
            # 行政区划代码保留到 customer 上（ProjectBase.district_id）：
            # 气候区判定首选依据——地址常不含城市名、city 常为空（2026-09-20）
            customer['district_id'] = str(district_id or '').strip()
            division = {}
            getter = getattr(pg, 'get_admin_division_by_district_id', None)
            if callable(getter):
                try:
                    raw = getter(district_id)
                except Exception:
                    raw = None
                if isinstance(raw, dict):
                    division = raw
            province_full = str(division.get('province_full') or '').strip()
            if not province_full:
                try:
                    province_full = str(pg.get_province_name_by_district_id(district_id) or '').strip()
                except Exception:
                    province_full = ''
            if province_full:
                customer['admin_affiliation'] = province_full
                customer['province'] = (
                    str(division.get('province') or '').strip()
                    or PgDataQuery.short_province_name(province_full)
                )
            if str(division.get('city') or '').strip():
                customer['city'] = str(division.get('city')).strip()
            if str(division.get('district') or '').strip():
                customer['district'] = str(division.get('district')).strip()
            result['found']['customer_info'] = customer
        else:
            result['missing'].append('客户信息（ts_customer_info 无记录）')
    else:
        result['missing'].append('客户信息（项目未关联 customer_id）')

    # ---- 2. 建筑信息 ----
    buildings = []
    for b in pg.get_institution_build(customer_id=customer_id):
        up_floor = _num(b.get('up_floor'), 0)
        down_floor = _num(b.get('down_floor'), 0)
        floors = (f"地上{_int(up_floor)}层" if up_floor else '') + (
            f"地下{_int(down_floor)}层" if down_floor else ''
        )

        buildings.append({
            'name': b.get('build_name') or '',
            'address': b.get('address') or '',
            'year': _int(b.get('build_year')),
            'function': b.get('build_func') or '',
            'function_zoning': b.get('build_func_region') or '',
            'other_function_zoning': b.get('other_build_func_region') or '',
            'up_floor': _int(up_floor),
            'down_floor': _int(down_floor),
            'floors': floors,
            'height': str(b.get('build_height')) if b.get('build_height') is not None else '',
            'orientation': b.get('build_face') or '',
            'area': _num(b.get('build_area'), 0.0),
            'use_area': _num(b.get('use_area'), 0.0),
            'cooling_area': _num(b.get('cold_area'), 0.0),
            'heating_area': _num(b.get('heat_area'), 0.0),
            'cold_terminal_area': _num(b.get('cold_terminal_area'), 0.0),
            'heat_terminal_area': _num(b.get('heat_terminal_area'), 0.0),
            'structure': b.get('stru_type') or '',
            'other_structure': b.get('other_stru_type') or '',
            'wall_body_material': b.get('wallbody_thickness') or '',
            'other_wall_body_material': b.get('other_wallbody_thickness') or '',
            'window_type': b.get('wallwin_type') or '',
            'other_window_type': b.get('other_wallwin_type') or '',
            'insulation': b.get('wallwarm_type') or '',
            'other_insulation': b.get('other_wallwarm_type') or '',
            'wall_material': b.get('warm_material') or '',
            'other_warm': b.get('other_warm') or '',
            'warm_thickness': str(b.get('warm_thickness')) if b.get('warm_thickness') is not None else '',
            'warm_state': b.get('warm_state') or '',
            'wall_insulation_change': _int(b.get('wallwarm_change')),
            'roof_insulation': _yn(b.get('is_roomwarm')),
            'roof_insulation_material': b.get('roomwarm_material') or '',
            'roof_insulation_thickness': str(b.get('roomwarm_thickness')) if b.get('roomwarm_thickness') is not None else '',
            'roof_insulation_state': b.get('roomwarm_state') or '',
            'roof_insulation_change': _int(b.get('roomwarm_change')),
            'sunshade_type': _sunshade(b.get('build_sunshade')),
            'sunshade_material': b.get('sunshade_thickness') or '',
            'sunshade_install': b.get('sunshade_install') or '',
            'cooling_source': b.get('cold_source') or '',
            'cold_time': b.get('cold_time') or '',
            'cold_date': b.get('cold_date') or '',
            'heating_source': b.get('heat_source') or '',
            'heat_time': b.get('heat_time') or '',
            'heat_date': b.get('heart_date') or '',
            'cooling_terminal': b.get('air_type') or '',
            'heating_terminal': b.get('heat_type') or '',
            'water_system': b.get('water_supply') or '',
            'fire_system': b.get('fire_water_supply') or '',
            'hot_water': b.get('hot_water_supply') or '',
            'monitoring': _yn(b.get('energy_system')),
            'storey_metrology': _bool_cn(b.get('storey_metrology')),
            'run_time': b.get('build_run_time') or '',
            'begin_date': _date(b.get('use_begin_date')),
            'end_date': _date(b.get('use_end_date')),
            'garage': _yn(b.get('garage')),
            'garage_area': _num(b.get('garage_area'), 0.0),
        })
        # build_img 不属于 BuildingInfo 数据模型，单独存放供图片采集段使用
        if b.get('build_img'):
            result.setdefault('found', {}).setdefault('building_images', []).append(
                {'build_name': b.get('build_name') or '', 'build_img': b.get('build_img')})

    if buildings:
        result['found']['buildings'] = buildings

    # ---- 3. 能耗数据 ----
    main_records = pg.get_institution_energy(customer_id=customer_id)

    # 审计期年份过滤（2026-09-29）：get_institution_energy 按版本归一返回该客户**全部年份**，
    # 平台可能残留审计期外孤例（实测岚山医院 2020 年单条电量 148 万 kWh，仅电、无水气热），
    # 混入会污染年际对比与能耗基准（V2 曾判 2020→2022 指标 +240~260% 假 P0）。
    # 按项目表解析的 data_start/data_end 截断年份，超界年份整年剔除。
    _proj_found = (result.get('found') or {}).get('project') or {}
    _ds_raw, _de_raw = str(_proj_found.get('data_start') or ''), str(_proj_found.get('data_end') or '')
    _y_lo = int(_ds_raw[:4]) if len(_ds_raw) >= 4 and _ds_raw[:4].isdigit() else 0
    _y_hi = int(_de_raw[:4]) if len(_de_raw) >= 4 and _de_raw[:4].isdigit() else 0

    yearly_map = {}
    for rec in main_records:
        year_str = rec['year']
        year = _int(year_str) if year_str and str(year_str).isdigit() else 0
        if year == 0:
            continue
        if (_y_lo and year < _y_lo) or (_y_hi and year > _y_hi):
            continue  # 审计期外年份剔除（不入 EnergyYearly）
        dt = _int(rec.get('data_type'))
        total = float(rec['unit_total_value'] or 0)
        monthly = [rec.get(f'value{i}', 0.0) for i in range(1, 13)]

        if year not in yearly_map:
            yearly_map[year] = {}

        code_map = {
            # energy_name/code_id: (quantity_field, monthly_field, coeff_type)
            '电能': ('electricity_kwh', 'monthly_electricity_kwh', 'electricity'),
            '45': ('electricity_kwh', 'monthly_electricity_kwh', 'electricity'),
            '水': ('water_m3', 'monthly_water_m3', 'water'),
            '01': ('water_m3', 'monthly_water_m3', 'water'),
            '天然气': ('natural_gas_m3', 'monthly_natural_gas_m3', 'natural_gas'),
            '25': ('natural_gas_m3', 'monthly_natural_gas_m3', 'natural_gas'),
            '热能': ('heating_energy_heat_gj', None, 'heat'),
            '50': ('heating_energy_heat_gj', None, 'heat'),
            '汽油': ('petrol_kg', None, 'gasoline'),
            '300301': ('petrol_kg', None, 'gasoline'),
            '柴油': ('diesel_kg', None, 'diesel'),
            '300302': ('diesel_kg', None, 'diesel'),
        }

        code_name = rec.get('energy_name') or ''
        code_id = rec.get('energy_code') or ''

        matched = code_map.get(code_name) or code_map.get(code_id)
        if matched:
            field, monthly_field, coeff_type = matched
            building_total = float(rec.get('building_total_value') or 0)
            unit_total = total
            building_value = building_total if building_total > unit_total else 0
            # 折标煤系数（实物量记录 dt=1/4/5 统一记录；heat 单位归一 kgce/GJ → tce/GJ）
            # ★2026-09-29：落盘前按 COEFFICIENT_RANGES 合理性拒收（与 resolve_coefficient 同一份边界），
            # 防 DB 旧错值（如天然气 1.33）持久化进 data.json 后绕过指标计算侧拒收。
            if dt in (1, 4, 5):
                coeff = rec.get('standard_coal_coefficient')
                if is_valid_coefficient(coeff):
                    cval = float(coeff)
                    if coeff_type == 'heat' and cval > 1:
                        cval = cval / 1000  # DB 存 kgce/GJ（如 34.12），指标计算用 tce/GJ（0.03412）
                    lo, hi = COEFFICIENT_RANGES.get(coeff_type, (0, float('inf')))
                    if lo <= cval <= hi:
                        yearly_map[year].setdefault('coefficients', {})[coeff_type] = cval
                        yearly_map[year].setdefault('coefficient_sources', {})[coeff_type] = 'PG'
            if dt == 1:
                yearly_map[year][field] = total
                if building_value:
                    yearly_map[year][f'building_{field}'] = building_value
                if monthly_field and any(v > 0 for v in monthly):
                    yearly_map[year][monthly_field] = monthly
            elif dt == 2:
                cost_map = {
                    '电能': 'electricity_cost_wan', '45': 'electricity_cost_wan', '电': 'electricity_cost_wan',
                    '水': 'water_cost_wan', '01': 'water_cost_wan',
                    '热能': 'heating_cost_wan', '50': 'heating_cost_wan', '热力': 'heating_cost_wan',
                    '天然气': 'natural_gas_cost_wan', '25': 'natural_gas_cost_wan',
                    '柴油': 'diesel_cost_wan', '300302': 'diesel_cost_wan',
                    '汽油': 'petrol_cost_wan', '300301': 'petrol_cost_wan',
                }
                cost_field = cost_map.get(code_name) or cost_map.get(code_id)
                if cost_field:
                    # 费用取 real_value（单位实际费用值，unit_total_value）；版本归一带最新正式版本
                    yearly_map[year][cost_field] = round(
                        float(rec.get('unit_total_value') or 0) / 10000, 4)
                    # 逐月费用（2026-09-28 新增）：dt=2 的水/电记录**自带 12 条 period 明细**
                    # （实测逐月合计与年度登记值分毫不差），此前只取年度值、逐月被丢，
                    # 导致附录2 的"逐月水费/电费/单价"三个项目各写各的（有的只给实物量、
                    # 有的只给年度汇总）。这里按品种落 monthly_*_cost（单位=元，不折万元）。
                    monthly_cost_field = {
                        'electricity_cost_wan': 'monthly_electricity_cost',
                        'water_cost_wan': 'monthly_water_cost',
                        'natural_gas_cost_wan': 'monthly_natural_gas_cost',
                        'heating_cost_wan': 'monthly_heating_cost',
                    }.get(cost_field)
                    if monthly_cost_field and any(float(v or 0) > 0 for v in monthly):
                        yearly_map[year][monthly_cost_field] = [
                            round(float(v or 0), 2) for v in monthly]
            elif dt == 7 and field == 'heating_energy_heat_gj':
                # 供热费用（dt=7 单独记录）：取 real_value
                yearly_map[year]['heating_cost_wan'] = round(
                    float(rec.get('unit_total_value') or 0) / 10000, 4)
            elif dt == 8 and field == 'petrol_kg':
                # 交通费用（dt=8 单独记录）：取 real_value
                yearly_map[year]['petrol_cost_wan'] = round(
                    float(rec.get('unit_total_value') or 0) / 10000, 4)
            elif dt == 4 and field in ('heating_energy_heat_gj',):
                # 供热能耗（GJ）：real_value 与 total_value 一致
                yearly_map[year][field] = total
            elif dt == 4 and field == 'electricity_kwh':
                # 供热能耗的电部分：供暖电耗 kWh（供暖循环泵/风机），
                # 计算非供暖能耗/常规电耗时须从总电量中剔除
                yearly_map[year]['heating_energy_kwh'] = total
            elif dt == 5 and field == 'petrol_kg':
                # 交通能耗：DB 存吨（t），统一换算为 kg
                yearly_map[year][field] = round(total * 1000, 2)
            elif dt == 5 and field == 'diesel_kg':
                yearly_map[year][field] = round(total * 1000, 2)
            elif dt == 5 and field == 'electricity_kwh':
                # ★2026-10-19：交通能耗中的「电」（data_type=5 且能源=电）。
                # 用户口径：5.3.2 常规用能系统单位建筑面积电耗须扣除这部分（如充电桩用电）。
                # 实测全库暂无此类记录（交通只有汽油），字段建好、将来登记即生效。
                yearly_map[year]['transport_electricity_kwh'] = total

    energy_yearly = []
    for year in sorted(yearly_map.keys()):
        d = yearly_map[year]
        d['year'] = year
        energy_yearly.append(d)

    if energy_yearly:
        result['found']['energy_yearly'] = energy_yearly

    # ---- 3b. 平台登记的数据异常（2026-10-13 接入；供第5章 5.2 写"异常说明"）----
    # 口径：只看 is_special=1 且 exception_desc 非空（**不按 anomaly_status 过滤**——
    # 实测命中记录基本是 2=异常已修改，全库 =1 仅 18 条）；表缺失/权限问题不阻塞采集。
    _anomalies = pg.get_energy_exceptions(customer_id=customer_id)
    if _anomalies:
        result['found']['energy_anomalies'] = _anomalies

    # ---- 4. 设备数据 ----
    equipment = pg.get_formatted_equipment(customer_id=customer_id)
    if equipment:
        result['found']['equipment'] = equipment

    # ---- 5. 人员 ----
    # 字段映射（对齐 author 写作取值键 role/name/education/certification/major）：
    # ts_project_audit_user: position(组内职务)→role, degree→education, qualifications→certification
    audit_users = [{'role': r.get('position'), 'name': r.get('name'),
                    'education': r.get('degree'), 'certification': r.get('qualifications'),
                    'major': r.get('major')}
                   for r in pg.get_project_audit_users(project_id=result['project_id'])]
    if audit_users:
        result['found']['team_members'] = audit_users

    # ts_project_audited_user: group_position(组内职务)→role, department→dept,
    #                          sex→gender, position(职务)→position
    audited_users = [{'role': r.get('group_position'), 'dept': r.get('department'),
                      'name': r.get('name'), 'gender': r.get('sex'),
                      'position': r.get('position')}
                     for r in pg.get_project_audited_users(project_id=result['project_id'])]
    if audited_users:
        result['found']['audited_users'] = audited_users

    # ---- 6. 用能场景（计量/供暖） ----
    scenes = pg.get_institution_scene(customer_id=customer_id)
    result['found']['scenes'] = scenes or []  # 含 scene_img_id（单位整体外观，图2.1）
    if scenes:
        # 场景年份选择（2026-09-29）：get_institution_scene 返回 ORDER BY year DESC，
        # scenes[0] 是最新年度场景——医院常先录「最新年」试数据（实测岚山医院 2026 年
        # 旧口径 1450 人/750 床/热价 34.5），真正反映审计基准期（reference_year 末年）
        # 用能人数与供暖口径的记录在基准年（2024 年 578/302/2000/570/热价 22）。
        # 取错年份会把用能人数、heat_price/heat_area/heat_day 整串带偏。
        # 规则：data_end 所在年有场景则取之，否则退回最新年（scenes[0]）。
        _de_raw = str(_proj_found.get('data_end') or '')
        _y_ref = int(_de_raw[:4]) if len(_de_raw) >= 4 and _de_raw[:4].isdigit() else 0
        scene = None
        if _y_ref:
            scene = next((s for s in scenes if _int(s.get('year')) == _y_ref), None)
        if scene is None:
            scene = scenes[0]
        metering = {
            'has_monitoring_system': scene.get('energy_metering') == 1 if scene.get('energy_metering') is not None else False,
            'has_separate_metering': scene.get('separate_meter') == 1 if scene.get('separate_meter') is not None else False,
            'has_household_metering': scene.get('split_measure') == 1 if scene.get('split_measure') is not None else False,
            'has_household_payment': scene.get('split_payment') == 1 if scene.get('split_payment') is not None else False,
            'has_shared_office': scene.get('mode') == 1 if scene.get('mode') is not None else False,
            'independent_light_socket': scene.get('light_socket_meter') == 1,
            'independent_power': scene.get('power_meter') == 1,
            'independent_aircon': scene.get('aircon_meter') == 1,
            'independent_special': scene.get('special_meter') == 1,
            'independent_other_special': (scene.get('other_special_meter') or '').strip()
            if scene.get('other_special_meter') else '',
            'independent_construction_elec': scene.get('construction_elec_meter') == 1,
            'independent_construction_water': scene.get('construction_water_meter') == 1,
            'install_position': _int(scene.get('install_position')),
            'position_reasonable': _int(scene.get('position_reasonable')),
            'metering_standard': _int(scene.get('metering_standard')),
            'partition_payment': scene.get('partition_payment') == 1 if scene.get('partition_payment') is not None else False,
            'electric_pay_type': scene.get('electric_pay_type') or '',
            # 空调控制方式（2026-09-28 接入）：ts_institution_scene.cold_control_type。
            # 此前**整条链没读这一列**（pg_query 的 SELECT 取 71 列中的 38 列，不含它；
            # 全仓 grep `cold_control_type` 零命中）。它正是第7章 7.1「C 类机会问题」中
            # "空调与供暖控制方式落后（人工调节/无集中控制）"的唯一字段依据
            # ——淄博一四八医院样板 7.1.2 就是这类问题，我们没有字段就写不了。
            'cold_control_type': (scene.get('cold_control_type') or '').strip(),
            'service_staff': '' if str(scene.get('service_staff') or '') in ('', '0', 'None', '无') else str(scene.get('service_staff')),
            'scene_desc': '' if str(scene.get('scene_desc') or '') in ('', '未知', 'None') else str(scene.get('scene_desc')),
            'record_attach_id': _int(scene.get('record_attach_id')),
            'aircon_staff_num': _int(scene.get('aircon_staff_num')),
            'light_staff_num': _int(scene.get('light_staff_num')),
            'power_room_staff_num': _int(scene.get('power_room_staff_num')),
            # 供暖口径（2026-09-21 新增）：现场情况表 ts_institution_scene 的供暖字段
            # 此前**只被用来拼 missing 提示、没有落进 data.json**，于是报告 2.2 表2.1 /
            # 5.2.3 / 6.1.1 里的"热价"只能凭蓝本记忆写（89.61 元/GJ 就是这么来的）。
            # 现按"有值才落"带出到 MeteringInfo → data.json，写作侧只认 data.json。
            'heat_pay_type': (scene.get('heat_pay_type') or '').strip(),
            'heat_price': _num(scene.get('heat_price'), None),
            'heat_measurement_price': _num(scene.get('measurement_price'), None),
            'heat_area': _num(scene.get('heat_area'), None),
            'heat_day': _int(scene.get('heat_day'), 0) or None,
        }
        result['found']['metering'] = metering
        # ---- 4a. 本年新建施工项目用电（2026-10-19 接入；5.3 三个指标均需剔除）----
        # 口径（用户定）：scene 按年多版本，has_construction=1 时取 construction_elec_qty；
        # 某年未登记 → 该年 0。落盘到 energy_yearly[].construction_electricity_kwh。
        _cons_map: dict[int, float] = {}
        for _s in (scenes or []):
            _y = _int(_s.get('year'))
            if not _y or _int(_s.get('has_construction')) != 1:
                continue
            _q = _num(_s.get('construction_elec_qty'), None)
            if _q is not None:
                _cons_map[_y] = float(_q)
        for _yd in (result['found'].get('energy_yearly') or []):
            _yd['construction_electricity_kwh'] = _cons_map.get(_int(_yd.get('year')), 0.0)
        if _cons_map:
            print("[datacollection v2] 本年新建施工项目用电（按年）：{}".format("、".join(f"{y}:{v:g}kWh" for y, v in sorted(_cons_map.items()))))
        # 用能人数分项（2026-09-22 新增）：平台已把「用能人数」的口径要素拆成列——
        #   在岗员工数量 work_staff / 编外人员数量 logistics_staff /
        #   门诊人数 clinic_num / 床位数 bed_num（另有流动人员数量 flow_staff，本口径不计入）
        # 此前只取 work_staff（=只算在编），医疗机构的编外/门诊/床位折算全丢，
        # 会让人均综合能耗（分母）虚高数倍、评价结论从"达标"翻成"超标"。
        # 这里把四个分项如实落盘（供 report 概述与口径审计），合计口径在
        # build_and_save_project 里按机构类型计算（医疗加门诊/床位，其他加编外）。
        staff_parts = {
            'work_staff': _int(scene.get('work_staff'), 0),
            'logistics_staff': _int(scene.get('logistics_staff'), 0),
            'clinic_num': _int(scene.get('clinic_num'), 0),
            'bed_num': _int(scene.get('bed_num'), 0),
            'flow_staff': _int(scene.get('flow_staff'), 0),
        }
        if any(staff_parts.values()):
            result['found']['staff_parts'] = staff_parts
        # 合理性告警（只告警不改值）：四要素全等 / 合计小于床位数 → 写 missing 提醒核实
        result['missing'].extend(_people_parts_warnings(staff_parts))
        if scene.get('work_staff'):
            result['found']['people_count'] = scene.get('work_staff')
        # 床位（2026-09-22 新增）：ts_institution_scene.bed_num 此前**整条链没人读**——
        # pg_query 的 SELECT 没有它、collector 不落它、全仓 .py 搜 `bed_num` 零命中，
        # 于是医院项目的 base.beds_count 只能靠人工/公开资料补写（data_sources 还会
        # 自相矛盾地标成 'default'）。现在按"有值才落"带出，供 5.3.4 单位开放床日
        # 用水量与 2.1 概况的床位数使用。
        if _int(scene.get('bed_num'), 0):
            result['found']['bed_num'] = _int(scene.get('bed_num'), 0)
        # 酒店/公寓床位数按浙江公共建筑 DB33/T 760 使用平台客房床位数和年出租床位数；
        # 两者落到 hotel_bed_num / annual_rented_bed_num，通用 bed_num 通常为空，
        # 防止后续把公共建筑床位混入公共机构的用能人数求和。
        _hotel_beds = _int(scene.get('hotel_bed_num'), 0)
        _rented_beds = _int(scene.get('annual_rented_bed_num'), 0)
        if _hotel_beds:
            result['found']['hotel_bed_num'] = _hotel_beds
            if _rented_beds:
                result['found']['annual_rented_bed_num'] = _rented_beds
            if not result['found'].get('bed_num'):
                result['found']['bed_num'] = _hotel_beds
        mode_rows = pg.get_institution_scene_mode(
            customer_id=customer_id, scene_id=scene.get('id'),
        ) or []
        shared_offices = [PgDataQuery._fmt_scene_mode(r) for r in mode_rows]
        if shared_offices:
            result['found']['shared_offices'] = shared_offices
        elif metering['has_shared_office']:
            result['missing'].append('合署办公明细（ts_institution_scene_mode 无记录）')
        heat_missing = []
        if not scene.get('heat_area'):
            heat_missing.append('供热面积')
        if not scene.get('heat_day'):
            heat_missing.append('供热天数')
        if not scene.get('heat_price'):
            heat_missing.append('热价')
        if heat_missing:
            result['missing'].append(f"供暖信息（{'/'.join(heat_missing)}未记录）")

    # ---- 6.5 表具计量信息 ----
    meters = pg.get_energy_meter(customer_id=customer_id)
    if meters:
        result['found']['energy_meter'] = meters
        # 台账附件文件 id（电/水表记录拼接）→ 供 enrich_meter_ledger 下载提炼
        _ledger_ids = []
        for _m in meters:
            _lids = [x.strip() for x in str(_m.get('ledger_files') or '').split(',') if x.strip()]
            _ledger_ids.extend(_lids)
        result['found'].setdefault('metering', {})['ledger_files'] = ','.join(dict.fromkeys(_ledger_ids))

    # ---- 6.5b 缴费发票（主表 + 图片明细双表）----
    invoices = pg.get_institution_energy_invoice(customer_id=customer_id)
    if invoices:
        _inv_ids = [r['id'] for r in invoices]
        _img_rows = pg.get_institution_energy_invoice_images(_inv_ids)
        _img_by_record: dict = {}
        for _ir in _img_rows:
            _img_by_record.setdefault(_ir['record_id'], []).append(_ir)
        for _inv in invoices:
            _inv['images'] = _img_by_record.get(_inv['id'], [])
        result['found']['energy_invoices'] = invoices

    # ---- 6.6b 能源流向树（图5.1）----
    # 平台在客户维度登记"能源流向树"（ts_energy_flow 树清单 + ts_energy_flow_level 节点）。
    # 2026-09-24 接入：此前图5.1 由能源类型+设备类别**推断**（终端设备还会退到硬编码默认值，
    # 于是烟台法院图上写"分体式空调"而现场实为冷水机组+多联机+冷却塔+冷冻/冷却泵）。
    # 现在把库树如实落进 data.json（energy_flow_trees），画图时优先用它；未登记才降级。
    try:
        flow_trees = pg.get_energy_flow_trees(customer_id=customer_id)
    except Exception as exc:
        flow_trees = []
        result['missing'].append(f'能源流向树读取失败（{exc}）')
    if flow_trees:
        result['found']['energy_flow_trees'] = flow_trees
    else:
        result['missing'].append('能源流向树（ts_energy_flow 未登记 → 图5.1 走简化版）')

    # ---- 6.6c 光伏/太阳能利用（第7章 7.1 C 类「可再生能源利用率低」的唯一依据）----
    # 2026-09-28 接入：平台有专表 ts_institution_solar（是否有太阳能利用 / 已建装机与年发电量 /
    # 屋面利用形式 / 是否具备-接受安装条件 / 能否装车棚光伏），此前全仓零命中——
    # 与 cold_control_type 同批修复（表在库里、数据也填了，只是没人读）。
    # ⚠️ 落盘前过测试数据闸：测试行不落 found，改记 missing（见 _looks_like_test）。
    try:
        solar_rows = pg.get_institution_solar(customer_id=customer_id)
    except Exception as exc:
        solar_rows = []
        result['missing'].append(f'光伏利用登记读取失败（{exc}）')
    solar = solar_rows[0] if solar_rows else None
    _solar_is_test = bool(solar) and _looks_like_test(
            solar.get('roof_utilization_form'), solar.get('other_desc'),
            solar.get('cooperation_mode'), solar.get('system_equipment_params'),
            solar.get('solar_utilization_detail'))
    if _solar_is_test:
        solar = None
        result['missing'].append('光伏利用登记为测试数据（含"测试"字样），需在平台重新填报')
    if solar:
        result['found']['solar'] = {
            'has_solar_utilization': _int(solar.get('has_solar_utilization'), 0),
            'pv_capacity': _num(solar.get('pv_capacity'), None),
            'annual_generation': _num(solar.get('annual_generation'), None),
            'pv_install_time': (solar.get('pv_install_time') or '').strip(),
            'accept_pv_install': _int(solar.get('accept_pv_install'), 0),
            'can_install_pv_carport': _int(solar.get('can_install_pv_carport'), 0),
            'cooperation_mode': (solar.get('cooperation_mode') or '').strip(),
            'roof_utilization_form': (solar.get('roof_utilization_form') or '').strip(),
            'system_type': (solar.get('system_type') or '').strip(),
            'other_desc': (solar.get('other_desc') or '').strip(),
        }
    elif not _solar_is_test:
        result['missing'].append('光伏/太阳能利用登记（ts_institution_solar 无有效记录）')

    # ---- 6.6d 附属用水登记（绿化 / 其他 / 道路冲洗）----
    collect_water_aux(pg, customer_id, result)

    # ---- 6.6 折标系数 ----
    standards = pg.get_energy_standards()
    if standards:
        result['found']['energy_standards'] = standards
    else:
        result['missing'].append('能源折标系数（ts_energy_standard）')

    # ---- 6.7 节能管理信息 ----
    energy_saving = pg.get_institution_energy_saving(customer_id=customer_id)
    if energy_saving:
        result['found']['energy_saving'] = [
            {
                'statistical_year': _int(r.get('statistical_year')),
                'energy_management': r.get('energy_management'),
                'energy_pain_points': r.get('energy_pain_points') or '',
                'management_files': r.get('management_files') or '',
                'has_awards': _int(r.get('has_awards')),
                'award_name': r.get('award_name') or '',
                'award_certificate': r.get('award_certificate') or '',
                'other_measures': r.get('other_measures') or '',
                'third_party_system': r.get('third_party_system') or '',
                'charging_pile': _int(r.get('charging_pile')),
                'charging_settlement': r.get('charging_settlement') or '',
                'charging_installation': r.get('charging_installation') or '',
                'third_party_outsource': _int(r.get('third_party_outsource')),
                'outsource_content': r.get('outsource_content') or '',
                'outsource_settlement': r.get('outsource_settlement') or '',
                'lighting_replacement': _int(r.get('lighting_replacement')),
                'ac_replacement': _int(r.get('ac_replacement')),
                'water_saving_fixture_replacement': _int(r.get('water_saving_fixture_replacement')),
                'central_ac_control': _int(r.get('central_ac_control')),
            }
            for r in energy_saving
        ]

    # ---- 7. 整理缺失清单 ----
    req = [
        ('buildings', '建筑信息（ts_institution_build）'),
        ('energy_yearly', '能耗数据（ts_institution_energy_main）'),
        ('equipment', '设备数据（ts_institution_device_*）'),
        ('metering', '计量信息'),
        ('energy_meter', '表具计量信息（ts_institution_energy_meter）'),
        ('energy_flow_trees', '能源流向树（ts_energy_flow / ts_energy_flow_level）'),
        ('solar', '光伏/太阳能利用登记（ts_institution_solar）'),
        ('energy_saving', '节能管理信息（ts_institution_energy_saving）'),
    ]
    for key, label in req:
        if key not in result['found']:
            result['missing'].append(label)

    return result


def build_and_save_project(
    project_name: str,
    excel_data: dict | None = None,
    pg_result: dict | None = None,
    version_code: str | None = None,
) -> AuditProject:
    """
    datacollection Agent v2：先查PG，缺失的用Excel补充。

    注意：本函数带持久化副作用 —— 内部会 save_project(proj) 落盘，
    并触发附件图片下载 / LLM 提炼（网络副作用），不纯是内存构建。

    Args:
        pg_result: 可选的已采集结果（collect_from_pg 返回值）。
            传入时跳过内部二次查询，供调用方复用采集结果。
        version_code: 未传 pg_result 时交给 collect_from_pg；空则最新数据。
    """
    print(f"[datacollection v2] 正在从PG查询项目: {project_name}")
    if pg_result is None:
        pg_result = collect_from_pg(project_name, version_code=version_code)
    _add_dictionary_collection_gaps(pg_result)

    found_count = len(pg_result['found'])
    missing_count = len(pg_result['missing'])
    print(f"[datacollection v2] PG查询完成: 找到{found_count}类数据, 缺失{missing_count}项")

    if pg_result['missing']:
        print("\n⚠️ 以下数据未在PG中找到，需手动补充：")
        for m in pg_result['missing']:
            print(f"  · {m}")
        print()

    excel_data = excel_data or {}
    sr = SourceResolver()

    pg_project = pg_result['found'].get('project', {})
    pg_customer = pg_result['found'].get('customer_info', {}) or {}
    pg_buildings = pg_result['found'].get('buildings', [])
    pg_energy = pg_result['found'].get('energy_yearly', [])
    pg_equipment = pg_result['found'].get('equipment', [])
    pg_metering = pg_result['found'].get('metering', {})
    pg_energy_saving = pg_result['found'].get('energy_saving', [])
    pg_shared_offices = pg_result['found'].get('shared_offices', [])
    pg_building_area = total_building_area(pg_buildings)

    # unit_type：来自 ts_customer_info.field_type（10/20/30）
    # institution_category / specific_type：优先平台字典码（customer_func / children_func），
    # 字典缺值时才回退单位名分类器
    unit_for_class = pg_project.get('unit_name') or project_name
    classified_cat, classified_spec = classify_institution(unit_for_class)
    ft = str(pg_customer.get('field_type') or '').strip()
    pg_unit_type = _FIELD_TYPE_UNIT.get(ft, '')
    # 一级单位类型码 / 二级分档码（2026-09-20 新增）：平台字典是权威来源，
    # 教育类靠它区分 本科及以上/专科/普通非寄宿制/普通寄宿制/职业学校/初等教育/
    # 学前教育/其他教育——单位名分类器做不到这一步。
    pg_unit_func = str(pg_customer.get('customer_func') or '').strip().upper()
    pg_children_func = str(pg_customer.get('children_func') or '').strip().upper()
    dict_cat, resolved_codes = resolve_customer_codes(pg_customer)
    is_public_building = resolved_codes.get('unit_type') == '公共建筑'
    pg_unit_type = resolved_codes.get('unit_type') or pg_unit_type
    pg_institution_category = dict_cat or (
        '' if is_public_building
        else (classified_cat if classified_cat != '未分类' else '')
    )
    # specific_type 保持"具体类型"语义（医院/大学/法院/机关），**不要**用字典二级码覆盖——
    # 二级码是"等级/分档"（一/二/三级、省/市/市级以下、教育 8 档），与"具体类型"不是一回事；
    # 报告与蓝本/同类报告匹配都按 specific_type 取。分档信息一律走 children_func（码）
    # + dept_dict.children_label() 现算，见 2026-09-20 修正。
    if is_public_building:
        pg_specific_type = dict_cat
    else:
        pg_specific_type = classified_spec if classified_spec != '其他' else ''
    routing_unit_func, routing_children_func = chapter6_code_context(resolved_codes)
    pg_equipment = _with_chapter6_routes(
        pg_equipment,
        unit_func=routing_unit_func,
        children_func=routing_children_func,
        institution_category=pg_institution_category,
        unit_name=unit_for_class,
        unit_type=pg_unit_type,
    )

    # ---- 图片采集：单位整体外观（scene_img_id）/ 建筑外观（build_img）/ 计量器具照片（device_img）----
    # file id → ts_attachment.attach_url → base_url 拼接 → 下载到 reports/attachments/
    # base_url 未配置时返回空列表，不阻塞采集（照片缺失由 photo_manager 检查提示）。
    photo_items: list[ImageItem] = []
    # 每项 = (group_id, category, caption, building_name)（2026-10-13 改为四元组）
    #   caption       ：缴费发票等"图注类"分类用（报告内展示）
    #   building_name ：**行归属**，建筑外观照填所属建筑名（来源 ts_institution_build.build_name），
    #                   供 2.2 逐栋配图自动归属；其余分类留空。归属不复用 caption——
    #                   仿写链路 report_generator._add_image_with_caption 会把 caption 逐字当图注写进 docx。
    _photo_id_map = []
    # 单位整体外观（ts_institution_scene.scene_img_id → 图2.1，2026-09-05 用户确认）
    # scene_img_id 即 ts_attachment.group_id（bigint 单值）；scenes 按 year DESC，
    # 取最新年份第一个非空值，避免多年份同图重复
    _scene_img = next((sc.get('scene_img_id') for sc in pg_result['found'].get('scenes', []) if sc.get('scene_img_id')), None)
    if _scene_img:
        _photo_id_map.append((int(_scene_img), '单位整体外观', '', ''))
    # 建筑外观（ts_institution_build.build_img → 2.2 图区/逐栋照）：
    # 2026-10-13 实测一栋一行、各带 build_name、无共用图组（中医 5/5、岚山 7/7、法院 1/1）
    for bi in pg_result['found'].get('building_images', []) or []:
        _bname = (bi.get('build_name') or '').strip()
        for fid in parse_file_ids(bi.get('build_img') or ''):
            _photo_id_map.append((fid, '建筑外观', '', _bname))
    for mr in pg_result['found'].get('energy_meter', []) or []:
        for fid in parse_file_ids(mr.get('device_img') or ''):
            _photo_id_map.append((fid, '计量器具', '', ''))
    # 发票照片（ts_institution_energy_invoice + invoice_image 双表）→ 分类'缴费发票'，
    # caption 带能源类型与期间（如"电费 1月~2月"），附录按 caption 前缀分组排列。
    _INVOICE_TYPE_CN = {
        '01': '水费', '10': '煤炭费', '25': '燃气费', '45': '电费',
        '50': '供暖费', '300301': '油费', '300302': '油费',
    }
    _invoice_records = pg_result['found'].get('energy_invoices', []) or []
    for inv in _invoice_records:
        _type_cn = _INVOICE_TYPE_CN.get(str(inv.get('energy_type') or '').strip(), '能源费')
        for _img in inv.get('images', []) or []:
            _fid = _img.get('file_id')
            if not _fid:
                continue
            for fid in parse_file_ids(_fid):
                _period = _img.get('period_name') or _img.get('period_code') or ''
                _photo_id_map.append((fid, '缴费发票', f"{_type_cn} {_period}".strip(), ''))
    for eq in pg_result['found'].get('equipment', []) or []:
        _cat = (
            eq.get('photo_category')
            or photo_category_for_equipment(
                eq.get('category') or '',
                name=eq.get('name') or '',
                spec=eq.get('spec') or '',
                use_type=eq.get('use_type') or '',
                location=eq.get('location') or '',
                remark=eq.get('remark') or '',
            )
        )
        if not _cat:
            continue
        for fid in (eq.get('img_ids') or []):
            _photo_id_map.append((fid, _cat, '', ''))
    # 6.2 用水设施照片：绿化/其他/道路冲洗三表现已保留 device_img 等字段。
    for _items in (pg_result['found'].get('water_aux', {}) or {}).values():
        for _item in _items or []:
            for fid in (_item.get('img_ids') or []):
                _photo_id_map.append((fid, '用水设施', '', ''))
    if _photo_id_map:
        _atts = resolve_attachment_urls([fid for fid, *_ in _photo_id_map])
        _path_by_id = {}
        for att in _atts:
            for pth in download_attachment_images([att]):
                _path_by_id[att['group_id']] = pth
        for fid, cat, cap, bname in _photo_id_map:
            try:
                cat = normalize_photo_category(cat, strict=True)
            except ValueError as exc:
                print(f"[datacollection v2] ⚠️ 跳过照片 {fid}: {exc}")
                continue
            pth = _path_by_id.get(fid)
            if pth:
                try:
                    file_id = int(fid)
                except (TypeError, ValueError):
                    file_id = None
                photo_items.append(ImageItem(path=pth, category=cat,
                                             caption=cap, building_name=bname,
                                             file_id=file_id))
    if photo_items:
        _cats = sorted({im.category for im in photo_items})
        print(f"[datacollection v2] 已采集照片 {len(photo_items)} 张（{'/'.join(_cats)}）")
    elif _photo_id_map:
        print("[datacollection v2] 照片未采集：file base_url 未配置或附件下载失败，缺失项由 photo_manager 检查提示")

    # 年度能耗 + 平台登记异常（2026-10-13：异常挂到 EnergyYearly.anomalies，供 5.2 写异常说明）
    _yearly = _merge_energy(pg_energy, excel_data.get('energy_yearly', []))
    # 用能人数按年落盘：data.json → energy_yearly[].people_count。
    # base.people_count 仍保留所选年份的单值，供第2章概况使用；报告各年的
    # 人均指标必须分别读对应年度，不能再共用最新年的值。
    _people_by_year = _pg_people_by_year(
        pg_result.get('found', {}).get('scenes') or [],
        pg_institution_category,
        pg_specific_type,
    )
    for _ey in _yearly:
        _year_people = _people_by_year.get(_int(getattr(_ey, 'year', 0), 0), 0)
        if _year_people > 0:
            _ey.people_count = _year_people
    # 注意：本函数里的采集结果变量名是 pg_result（不是 result）——2026-10-13 修 NameError
    _attach_energy_anomalies(_yearly, pg_result.get('found', {}).get('energy_anomalies', []) or [])

    # 数据库按设备/建筑/场景多次引用同一附件。实测岚山区人民医院 219 条
    # 照片登记只对应 41 个物理文件；去重只合并物理身份，设备 img_ids 绑定不删除。
    photo_items = dedupe_image_items(photo_items)

    proj = AuditProject(
        base=ProjectBase(
            name=f"{project_name}能源审计",
            unit_name=sr.resolve('unit_name',
                                 ('PG', pg_project),
                                 ('Excel', excel_data),
                                 ('default', project_name)),
            unit_short=sr.resolve('unit_short',
                                  ('Excel', excel_data),
                                  ('default', project_name)),
            address=sr.resolve('address',
                               ('PG', pg_customer),
                               ('Excel', excel_data),
                               ('default', '')),
            unit_type=sr.resolve('unit_type',
                                 ('PG', pg_unit_type),
                                 ('Excel', excel_data),
                                 ('default', '公共机构')),
            institution_category=sr.resolve('institution_category',
                                            ('PG', pg_institution_category),
                                            ('Excel', excel_data),
                                            ('default', '')),
            specific_type=sr.resolve('specific_type',
                                     ('PG', pg_specific_type),
                                     ('Excel', excel_data),
                                     ('default', '')),
            # 平台单位类型字典码（定额对标按「一级类型 + 二级分档」选行）
            unit_func=sr.resolve('unit_func',
                                 ('PG', pg_unit_func),
                                 ('Excel', excel_data),
                                 ('default', '')),
            children_func=sr.resolve('children_func',
                                     ('PG', pg_children_func),
                                     ('Excel', excel_data),
                                     ('default', '')),
            basic_situation=sr.resolve('basic_situation',
                                       ('PG', pg_customer),
                                       ('Excel', excel_data),
                                       ('default', '')),
            contact_person=sr.resolve('contact_person',
                                      ('PG', pg_project),
                                      ('Excel', excel_data),
                                      ('default', '')),
            contact_phone=sr.resolve('contact_phone',
                                     ('PG', pg_project),
                                     ('Excel', excel_data),
                                     ('default', '')),
            # 委托单位（2026-09-29 接线）：PG 取自 ts_commission_unit；平台无值则留空 →
            # 报告 1.1 写"委托……对该单位"而**不写单位名**（禁止凭记忆补专名）。
            entrust_unit=sr.resolve('entrust_unit',
                                    ('PG', pg_project),
                                    ('Excel', excel_data),
                                    ('default', '')),
            entrust_unit_area=sr.resolve('entrust_unit_area',
                                         ('PG', pg_project),
                                         ('Excel', excel_data),
                                         ('default', '')),
            entrust_person=sr.resolve('entrust_person',
                                      ('PG', pg_project),
                                      ('Excel', excel_data),
                                      ('default', '')),
            auditor=_resolve_auditor(sr, pg_project, excel_data),
            # 审计机构信息（能源审计机构信息表）：name/address 来自 ts_register_info（PG），
            # 负责人/联系方式由用户提问提供（Excel 中可预填），表内 contact/mobile 作预填参考。
            audit_org_name=sr.resolve('audit_org_name',
                                      ('PG', pg_project),
                                      ('Excel', excel_data),
                                      ('default', '')),
            audit_org_address=sr.resolve('audit_org_address',
                                         ('PG', pg_project),
                                         ('Excel', excel_data),
                                         ('default', '')),
            audit_org_contact=sr.resolve('audit_org_contact',
                                         ('PG', pg_project),
                                         ('Excel', excel_data),
                                         ('default', '')),
            audit_org_phone=sr.resolve('audit_org_phone',
                                       ('PG', pg_project),
                                       ('Excel', excel_data),
                                       ('default', '')),
            audit_org_contact_hint=sr.resolve('audit_org_contact_hint',
                                              ('PG', pg_project),
                                              ('default', '')),
            audit_org_phone_hint=sr.resolve('audit_org_phone_hint',
                                            ('PG', pg_project),
                                            ('default', '')),
            building_area=sr.resolve('building_area',
                                     ('PG', pg_building_area),
                                     ('Excel', excel_data),
                                     ('default', 0)),
            # 用能人数口径（2026-09-22 用户确认）：
            #   医疗机构 = 在岗在编 + 各类编外 + 门诊人数 + 床位数（四项均取自
            #   ts_institution_scene 的 work_staff / logistics_staff / clinic_num / bed_num）；
            #   其他机构类型 = 在岗员工 work_staff + 各类编外 logistics_staff。
            # 说明：标准（standards-values.md）的严格式还含"床位占用比例""年门诊人次/365"，
            # 但 DB 无对应列，故采集侧采用等价要素求和（门诊取人数、床位按满床），
            # 报告 2.1/5.3 按"用能人数=在岗+编外+门诊+床位"口径表述。
            people_count=sr.resolve('people_count',
                                    ('PG', _pg_people_count(pg_result, pg_institution_category,
                                                            pg_specific_type)),
                                    ('Excel', excel_data),
                                    ('default', 300)),
            work_staff=sr.resolve('work_staff',
                                  ('PG', (pg_result['found'].get('staff_parts') or {}).get('work_staff')),
                                  ('Excel', excel_data),
                                  ('default', 0)),
            logistics_staff=sr.resolve('logistics_staff',
                                       ('PG', (pg_result['found'].get('staff_parts') or {}).get('logistics_staff')),
                                       ('Excel', excel_data),
                                       ('default', 0)),
            clinic_num=sr.resolve('clinic_num',
                                  ('PG', (pg_result['found'].get('staff_parts') or {}).get('clinic_num')),
                                  ('Excel', excel_data),
                                  ('default', 0)),
            flow_staff=sr.resolve('flow_staff',
                                  ('PG', (pg_result['found'].get('staff_parts') or {}).get('flow_staff')),
                                  ('Excel', excel_data),
                                  ('default', 0)),
            beds_count=sr.resolve('beds_count',
                                  ('PG', pg_result['found'].get('bed_num')),
                                  ('Excel', excel_data),
                                  ('default', 0)),
            admin_affiliation=sr.resolve('admin_affiliation',
                                         ('PG', pg_customer),
                                         ('Excel', excel_data),
                                         ('default', '')),
            province=sr.resolve('province',
                                ('PG', pg_customer),
                                ('Excel', excel_data),
                                ('default',
                                 province_default_for_unit_type(pg_unit_type))),
            city=sr.resolve('city',
                            ('PG', pg_customer),
                            ('Excel', excel_data),
                            ('default', '')),
            district=sr.resolve('district',
                                ('PG', pg_customer),
                                ('Excel', excel_data),
                                ('default', '')),
            district_id=sr.resolve('district_id',
                                   ('PG', pg_customer),
                                   ('Excel', excel_data),
                                   ('default', '')),
            audit_start=sr.resolve('audit_start',
                                   ('PG', pg_project),
                                   ('Excel', excel_data),
                                   ('default', '')),
            audit_end=sr.resolve('audit_end',
                                 ('PG', pg_project),
                                 ('Excel', excel_data),
                                 ('default', '')),
            audit_period=sr.resolve('audit_period',
                                    ('PG', pg_project),
                                    ('Excel', excel_data),
                                    ('default', '')),
            base_period=sr.resolve('base_period',
                                   ('PG', pg_project),
                                   ('Excel', excel_data),
                                   ('default', '')),
            data_start=sr.resolve('data_start',
                                  ('PG', pg_project),
                                  ('Excel', excel_data),
                                  ('default', '')),
            data_end=sr.resolve('data_end',
                                ('PG', pg_project),
                                ('Excel', excel_data),
                                ('default', '')),
            # 报告日期不是所有项目台账都有；上游来源为空时依次落到审计结束月、
            # 当前月，避免数据补采重写 data.json 后把封面正式日期清空。
            report_date=(sr.resolve('report_date',
                                    ('PG', pg_project),
                                    ('Excel', excel_data),
                                    ('default', ''))
                         or sr.resolve('audit_end',
                                       ('PG', pg_project),
                                       ('Excel', excel_data),
                                       ('default', ''))
                         or datetime.now().strftime('%Y年%m月')),
        ),
        buildings=_merge_buildings(pg_buildings, excel_data.get('buildings', [])),
        energy_yearly=_yearly,
        energy_monthly=_expand_energy_monthly(_yearly),
        equipment=_merge_equipment(
            pg_equipment,
            _with_chapter6_routes(
                excel_data.get('equipment', []),
                unit_func=pg_unit_func,
                children_func=pg_children_func,
                institution_category=pg_institution_category,
                unit_name=unit_for_class,
                unit_type=pg_unit_type,
            ),
            unit_func=pg_unit_func,
            children_func=pg_children_func,
            institution_category=pg_institution_category,
            unit_name=unit_for_class,
            unit_type=pg_unit_type,
        ),
        shared_offices=_merge_shared_offices(pg_shared_offices, excel_data.get('shared_offices', [])),
        management=ManagementInfo(),
        energy_saving=_merge_energy_saving(pg_energy_saving, excel_data.get('energy_saving', [])),
        energy_meter=pg_result['found'].get('energy_meter', []) or [],
        # 能源流向树（图5.1）：库登记树优先；空列表 → 画图侧降级为两层简化图
        energy_flow_trees=pg_result['found'].get('energy_flow_trees', []) or [],
        # 光伏/太阳能利用（第7章 7.1 C 类）：测试数据闸已在采集侧过掉，落到这里是有效登记
        solar=pg_result['found'].get('solar', {}) or {},
        # 附属用水登记（5.2.2 段1 用水构成句；2026-10-15 接入）
        water_aux=pg_result['found'].get('water_aux', {}) or {},
        # meter 表数据按 data_type 回填表数（4.2 表数来源；Excel 同名键可覆盖）
        metering=_merge_metering(_fill_meter_counts(pg_metering, pg_result['found'].get('energy_meter', [])),
                                 excel_data.get('metering', {})),
        audit_team=[_dataclass_from_dict(TeamMember, m)
                    for m in pg_result['found'].get('team_members', [])],
        cooperation=[_dataclass_from_dict(CoopMember, c)
                     for c in pg_result['found'].get('audited_users', [])],
        images=photo_items,
        # 浙江 DB33/T 760 的客房床位、年出租床位与出租率，5.3 指标计算使用。
        public_building=_build_public_building_block(pg_result['found']),
    )

    # 解析节能管理信息中的附件文件 ID（management_files / award_certificate）
    # → 下载图片到 reports/attachments/，回填 EnergySaving 的 *_images 字段。
    # file.base_url 未配置时自动跳过，不阻塞采集。
    enrich_energy_saving_images(proj)
    # 有能源管理制度（energy_management==1）且制度文件存在时：
    # 下载制度文档 → 提取文字/必要时 OCR → 保存原文节选并尝试 LLM 提炼。
    # 处理失败不中断采集，但会把来源 ID、处理状态与错误落进 proj.management，
    # 防止写作阶段把“附件没解析出来”误写成“制度不存在”。
    enrich_management_info(proj)
    # 计量器具台账附件：下载台账文档 → 提取文字 → 回填 proj.metering.ledger_text（4.2 表4.1 取数）
    enrich_meter_ledger(proj)

    # 记录集合/对象级数据来源
    proj.data_sources = sr.sources
    proj.data_sources['name'] = 'derived'
    if proj.public_building:
        proj.data_sources['public_building'] = 'PG'
    proj.data_sources['buildings'] = first_non_empty_source(
        ('PG', pg_buildings),
        ('Excel', excel_data.get('buildings', [])),
    )
    proj.data_sources['energy_yearly'] = first_non_empty_source(
        ('PG', pg_energy),
        ('Excel', excel_data.get('energy_yearly', [])),
    )
    proj.data_sources['equipment'] = first_non_empty_source(
        ('PG', pg_equipment),
        ('Excel', excel_data.get('equipment', [])),
    )
    proj.data_sources['metering'] = first_non_empty_source(
        ('PG', pg_metering),
        ('Excel', excel_data.get('metering', {})),
    )
    proj.data_sources['shared_offices'] = first_non_empty_source(
        ('PG', pg_shared_offices),
        ('Excel', excel_data.get('shared_offices', [])),
    )
    proj.data_sources['energy_saving'] = first_non_empty_source(
        ('PG', pg_energy_saving),
        ('Excel', excel_data.get('energy_saving', [])),
    )
    proj.data_sources['management'] = 'default'

    try:
        proj.indicators = compute_project_indicators(proj)
        proj.data_sources['indicators'] = 'computed'
        if proj.indicators.get('status') == 'ok':
            print(f"[datacollection v2] 项目指标已预计算完成：{len(proj.indicators.get('yearly', []))} 个年度")
        else:
            print(f"[datacollection v2] 项目指标待补充：{proj.indicators.get('reason', '')}")
    except Exception as e:
        print(f"[datacollection v2] 指标计算阶段异常（不影响数据保存）: {e}")
        proj.indicators = {'status': 'pending', 'reason': str(e)}
        proj.data_sources['indicators'] = 'failed'

    # ---- 建筑面积合计 vs 声明面积（2026-09-29 接入）----
    # 背景：`detect_area_mismatch` 早已实现，但**从未被调用**（旧注见 ea-datacollection/SKILL.md），
    # 导致"建筑表各栋合计"与"声明总面积"不一致时无人告警（偏差 >5% 应提示核实）。
    # 平台侧**没有**声明面积字段（PG 的 building_area 就是建筑表合计），
    # 故只有 **Excel 通道**提供声明值时才可比；无声明值 → 静默跳过（不是漏检，是无从比对）。
    _declared_area = 0.0
    if excel_data:
        try:
            _declared_area = float(excel_data.get('building_area') or 0)
        except (TypeError, ValueError):
            _declared_area = 0.0
    if _declared_area > 0:
        try:
            # 函数级导入：data_collection_cli 在模块级导入本模块，模块级互相导入会成环
            from tools.energy_audit.data_collection_cli import detect_area_mismatch
            _area_warn = detect_area_mismatch(
                pg_result.get('found', {}).get('buildings') or [], _declared_area)
        except Exception as _area_exc:
            _area_warn = None
            print(f"[datacollection v2] 建筑面积校验未执行（不影响采集）：{_area_exc}")
        if _area_warn:
            print(f"[datacollection v2] ⚠️ {_area_warn}"
                  "（按建筑表合计为准；若应以声明面积为准，请在 Excel 中修正各栋面积）")

    save_project(proj)
    return proj


# ============================================================
# 多源合并辅助（PG > Excel）
# ============================================================

def _merge_buildings(*sources: list[dict]) -> list[BuildingInfo]:
    """多源建筑信息合并（去重：同名保留第一个来源的）"""
    seen = set()
    result = []
    for src in sources:
        for b in src:
            name = b.get('name', '')
            if name and name not in seen:
                seen.add(name)
                result.append(BuildingInfo(**b))
    return result


def _merge_energy(pg: list[dict], excel: list[dict]) -> list[EnergyYearly]:
    """多源能耗数据合并（同一年保留第一个来源的整对象；coefficients 按能源类型跨来源合并）。

    优先级 PG > Excel：同一年份以 PG 的整对象为准，但折标煤系数按能源类型
    跨来源合并（PG 缺失某类系数时用 Excel 补）。
    """
    seen = {}
    coeff_merges = {}  # year -> {energy_type: (value, source_name)}
    for source_name, src in [('PG', pg), ('Excel', excel)]:
        for e in src:
            year = e.get('year', 0)
            if year and year not in seen:
                seen[year] = e
            # 按能源类型合并系数，优先级 PG > Excel
            for k, v in e.get('coefficients', {}).items():
                if is_valid_coefficient(v) and k not in coeff_merges.get(year, {}):
                    coeff_merges.setdefault(year, {})[k] = (
                        float(v),
                        e.get('coefficient_sources', {}).get(k, source_name),
                    )

    result = []
    for year, e in seen.items():
        merged = dict(e)
        if 'people_count' in merged:
            merged['people_count'] = _int(merged.get('people_count'), 0)
        coeffs = coeff_merges.get(year, {})
        if coeffs:
            merged['coefficients'] = {k: v for k, (v, _) in coeffs.items()}
            merged['coefficient_sources'] = {k: src for k, (_, src) in coeffs.items()}
        result.append(EnergyYearly(**merged))
    return result


def _dataclass_from_dict(cls, data: dict):
    """只取 dataclass 已声明字段，忽略 PG/Excel 多出来的列。"""
    allowed = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in allowed})


def _build_energy_anomaly(row: dict) -> EnergyAnomaly:
    """平台异常记录 → EnergyAnomaly（含"去掉句首年份"的备用描述）。"""
    period = str(row.get('exception_time') or '').strip()
    desc = str(row.get('exception_desc') or '').strip()
    title = str(row.get('tittle') or '')
    # tittle 实测两种形态："同比增长率36.74%,是否存在特殊原因导致" / "同比下降率39.00%,…"
    # （2026-10-13 修正：原先只判"上升率"，漏了"增长率" → 方向全空）
    direction = 'down' if '下降' in title else ('up' if '增长' in title or '上升' in title else '')
    try:
        rate = float(row.get('value')) if row.get('value') is not None else None
    except (TypeError, ValueError):
        rate = None
    return EnergyAnomaly(
        period=period,
        period_type='month' if '月' in period else ('year' if '年' in period else ''),
        energy_name=str(row.get('energy_name') or '').strip(),
        rate_value=rate,
        direction=direction,
        title=title,
        desc=desc,
        # 边界①（2026-10-13 用户定 B 方案）：去掉句首"YYYY年"前缀，报告侧前句已有年份时取用
        desc_no_year=re.sub(r'^\d{4}\s*年\s*', '', desc),
        anomaly_status=int(row.get('anomaly_status') or 0),
    )


def _attach_energy_anomalies(yearly_list: list[EnergyYearly], rows: list[dict]) -> int:
    """把平台登记的异常挂到对应年份的 `EnergyYearly.anomalies`（就地修改），返回落盘条数。

    去重键 = (year, period, energy_name)：实测存在**仅差标点**的重复记录，
    保留描述**较长**的那条（通常带句号、更完整）。
    打印清单便于人工核对（不做断言）。
    """
    if not rows:
        return 0
    best: dict[tuple, EnergyAnomaly] = {}
    for r in rows:
        a = _build_energy_anomaly(r)
        year = int(r.get('year') or 0)
        if not year or not a.desc:
            continue
        key = (year, a.period, a.energy_name)
        cur = best.get(key)
        if cur is None or len(a.desc) > len(cur.desc):
            best[key] = a
    dropped = len([r for r in rows if r.get('exception_desc')]) - len(best)
    by_year: dict[int, list[EnergyAnomaly]] = {}
    for (year, _p, _e), a in best.items():
        by_year.setdefault(year, []).append(a)
    total = 0
    for ey in yearly_list:
        items = by_year.get(int(ey.year or 0)) or []
        if items:
            # 年异常在前、月异常在后；同类型按期间排序
            ey.anomalies = sorted(items, key=lambda x: (x.period_type != 'year', x.period))
            total += len(items)
    if total:
        n_year = sum(1 for a in best.values() if a.period_type == 'year')
        print(f"[datacollection v2] 平台登记异常 {total} 条（年际 {n_year} / 逐月 {total - n_year}）"
              + (f"，去重掉 {dropped} 条" if dropped > 0 else ""))
        for (year, period, energy), a in sorted(best.items()):
            arrow = '下降' if a.direction == 'down' else ('上升' if a.direction == 'up' else '变化')
            rate = f"{a.rate_value:.2f}%" if a.rate_value is not None else ""
            # 年粒度时 period 本身已是"2023年"，不再重复年份
            when = period if a.period_type == 'year' else f"{year}年{period}"
            print(f"      · {when} {energy} 同比{arrow}{rate} → {a.desc_no_year}")
    return total


def _with_chapter6_routes(
    equipment: list[dict],
    *,
    unit_func: str = '',
    children_func: str = '',
    institution_category: str = '',
    unit_name: str = '',
    unit_type: str = '',
) -> list[dict]:
    """给每条设备写入唯一的设备事实小节和照片目标小节。"""
    routed: list[dict] = []
    for item in equipment or []:
        record = dict(item)
        record.update(chapter6_route_for_equipment(
            record,
            unit_func=unit_func,
            children_func=children_func,
            institution_category=institution_category,
            unit_name=unit_name,
            unit_type=unit_type,
        ))
        routed.append(record)
    return routed


def _merge_equipment_media(target: dict, incoming: dict) -> None:
    """把后来源的附件并入前来源，不覆盖前来源已有事实。"""
    def _file_ids(value: Any) -> list[str]:
        if isinstance(value, (list, tuple, set)):
            return [
                str(item).strip()
                for item in value
                if str(item).strip()
            ]
        return [
            item
            for item in re.split(r'[,，;；\s]+', str(value or '').strip('[]'))
            if item.strip()
        ]

    target_ids = _file_ids(target.get('img_ids'))
    for file_id in _file_ids(incoming.get('img_ids')):
        if file_id not in target_ids:
            target_ids.append(file_id)
    if target_ids:
        target['img_ids'] = target_ids

    target_fields = [
        dict(item)
        for item in (target.get('img_fields') or [])
        if isinstance(item, dict)
    ]
    for raw_field in incoming.get('img_fields') or []:
        if not isinstance(raw_field, dict):
            continue
        field = str(raw_field.get('field') or 'img_ids').strip()
        label = str(raw_field.get('label') or '').strip()
        ids = _file_ids(raw_field.get('ids'))
        existing = next((
            item for item in target_fields
            if str(item.get('field') or '') == field
        ), None)
        if existing is None:
            target_fields.append({
                'field': field,
                'label': label,
                'ids': ids,
            })
            continue
        existing_ids = _file_ids(existing.get('ids'))
        for file_id in ids:
            if file_id not in existing_ids:
                existing_ids.append(file_id)
        existing['ids'] = existing_ids
    if target_fields:
        target['img_fields'] = target_fields

    for key, value in incoming.items():
        if key in ('img_ids', 'img_fields'):
            continue
        if key not in target or target.get(key) in (None, '', [], {}):
            target[key] = value


def _equipment_merge_key(record: dict) -> tuple[str, str]:
    return (
        re.sub(r"\s+", "", str(record.get("category") or "")).casefold(),
        re.sub(r"\s+", "", str(record.get("name") or "")).casefold(),
    )


def _merge_equipment(
    *sources: list[dict],
    unit_func: str = '',
    children_func: str = '',
    institution_category: str = '',
    unit_name: str = '',
    unit_type: str = '',
) -> list[Equipment]:
    """同源重复行全部保留；跨源同名同类按出现顺序 nth-to-nth 合并附件。"""
    merged: list[dict] = []
    created_source: list[int] = []
    for source_index, source in enumerate(sources):
        prior_by_key: dict[tuple[str, str], list[int]] = {}
        for index, record in enumerate(merged):
            if created_source[index] < source_index:
                prior_by_key.setdefault(
                    _equipment_merge_key(record),
                    [],
                ).append(index)

        occurrences: dict[tuple[str, str], int] = {}
        for raw in source or []:
            incoming = dict(raw)
            key = _equipment_merge_key(incoming)
            occurrence = occurrences.get(key, 0)
            occurrences[key] = occurrence + 1
            candidates = prior_by_key.get(key, [])
            if occurrence < len(candidates):
                _merge_equipment_media(merged[candidates[occurrence]], incoming)
                continue
            merged.append(incoming)
            created_source.append(source_index)
    routed: list[Equipment] = []
    for item in merged:
        record = dict(item)
        record.update(chapter6_route_for_equipment(
            record,
            unit_func=unit_func,
            children_func=children_func,
            institution_category=institution_category,
            unit_name=unit_name,
            unit_type=unit_type,
        ))
        routed.append(_dataclass_from_dict(Equipment, record))
    return routed


def _fill_meter_counts(metering: dict, energy_meter: list[dict]) -> dict:
    """meter 表（ts_institution_energy_meter）数据回填计量信息：

    data_type 1=电表 2=水表；表数取版本归一后记录的 meter_count。
    """
    m = dict(metering or {})
    for rec in energy_meter or []:
        dt = rec.get('data_type')
        mc = _int(rec.get('meter_count'))
        if dt == 1 and mc:
            m.setdefault('electric_meters', mc)
        elif dt == 2 and mc:
            m.setdefault('water_meters', mc)
        if dt == 2:
            # 7.1.1 用水分支：计量深度 + 厨房用水单独计量
            if rec.get('measured_depth'):
                m['water_measured_depth'] = str(rec.get('measured_depth')).strip()
            if rec.get('kitchen_water') is not None:
                m['water_kitchen_metering'] = bool(_int(rec.get('kitchen_water')))
        elif dt == 1:
            # 电表分项计量按年份留档（审计期最后一年 != 最新年份时必须显式选择）
            y = str(rec.get('statistical_year') or '')
            by_year = m.setdefault('electric_metering_by_year', {})
            by_year[y] = {
                'meter_count': mc,
                'sub_metering': str(rec.get('sub_metering') or '').strip(),
                'scenario': str(rec.get('other_metering_scenario') or '').strip(),
            }
    return m


def _merge_metering(*sources: dict) -> MeteringInfo:
    """多源计量信息合并（优先采用第一个非空源，保留 False/0 等有效值）"""
    for src in sources:
        if src:
            return _dataclass_from_dict(MeteringInfo, src)
    return MeteringInfo()


def _merge_shared_offices(*sources: list[dict]) -> list[SharedOfficeUnit]:
    """多源合署办公明细合并。同单位同楼层保留先出现的来源（PG 优先于 Excel）。"""
    seen = set()
    result = []
    for src in sources:
        for row in src:
            key = (row.get('dept_name') or '', row.get('building') or '')
            if key in seen:
                continue
            seen.add(key)
            result.append(_dataclass_from_dict(SharedOfficeUnit, row))
    return result


def _merge_energy_saving(*sources: list[dict]) -> list[EnergySaving]:
    """多源节能管理信息合并。

    去重：统计年有效时按年去重；统计年为空的记录不再丢弃（DB 该列允许 NULL，
    法院等项目的节能管理记录即无年份），按整条内容指纹去重。
    版本归一已在上游 get_institution_energy_saving 完成，此处仅合并多源。
    """
    seen = set()
    result = []
    for src in sources:
        for es in src:
            year = es.get('statistical_year')
            if year:
                key = ('year', year)
            else:
                try:
                    key = ('noyear', frozenset((k, str(v)) for k, v in es.items()))
                except Exception:
                    key = ('noyear', len(result))  # 兜底：不可哈希时不去重
            if key not in seen:
                seen.add(key)
                result.append(EnergySaving(**es))
    return result


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "莘县县政府"
    result = collect_from_pg(name)
    print(f"\n=== PG查询结果: {name} ===")
    for k, v in result['found'].items():
        if isinstance(v, list):
            print(f"  {k}: {len(v)} 条记录")
        elif isinstance(v, dict):
            print(f"  {k}: {list(v.keys())[:5]}...")
    if result['missing']:
        print(f"\n  缺失: {len(result['missing'])} 项")
        for m in result['missing']:
            print(f"    - {m}")
