from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from catalog import (
    COST_RE,
    CONSUMPTION_RE,
    Catalog,
    EnergyType,
    ExplicitDataType,
    LabelAnalysis,
    ValueHeaderHint,
    normalize_text,
    parse_decimal,
    parse_year,
)
from periods import PeriodSpec, parse_period_label, parse_period_prefix, period_order


MAX_SHEETS = 50
MAX_ROWS = 5000
MAX_COLS = 80
MAX_EVIDENCE = 200
MAX_QUOTE_CHARS = 200


@dataclass
class RawEnergyRecord:
    values: dict[str, Any]
    evidence: list[dict[str, Any]]
    confidence: float
    assumptions: list[str]
    issues: list[str]
    layout: str
    source_path: str
    sheet: str


@dataclass
class FileParseResult:
    relative_path: str
    file_name: str
    status: str
    layouts: list[str]
    records: list[RawEnergyRecord]
    issues: list[str]
    reason: str | None = None


@dataclass
class SheetGrid:
    name: str
    rows: list[list[Any]]


@dataclass
class SheetHints:
    year: int | None = None
    year_evidence: dict[str, Any] | None = None
    unit_text: str | None = None
    unit_evidence: dict[str, Any] | None = None
    energy_type: EnergyType | None = None
    energy_data_type: int | None = None
    energy_evidence: dict[str, Any] | None = None


@dataclass
class ColumnSpec:
    col: int
    raw: str
    kind: str
    period: PeriodSpec | None = None
    label: LabelAnalysis | None = None
    is_real_period: bool = False
    unit_hint: str | None = None
    value_hint: ValueHeaderHint | None = None


@dataclass
class EnergyContext:
    energy_code: str | None
    energy_name: str | None
    data_type: int | None
    energy_unit: str | None
    unit_factor: Decimal
    standard_coal_coefficient: Decimal | None
    assumptions: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    used_energy_hint: bool = False


@dataclass
class GroupProfile:
    labeled: bool
    energy_code: str | None = None
    data_type: int | None = None
    unit: str | None = None
    unit_factor: Decimal = Decimal(1)
    coefficient: Decimal | None = None
    value_category: str | None = None
    value_raw_unit: str | None = None
    unit_hint: str | None = None


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _quote(value: Any) -> str:
    text = _cell_text(value)
    return text[:MAX_QUOTE_CHARS]


def _column_letter(col_idx: int) -> str:
    number = col_idx + 1
    letters = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _evidence(
    relative_path: str,
    file_name: str,
    sheet: str,
    row_idx: int | None,
    col_idx: int | None,
    quote: str,
    method: str,
) -> dict[str, Any]:
    excel_row = row_idx + 1 if row_idx is not None else None
    cell = f"{_column_letter(col_idx)}{excel_row}" if col_idx is not None and excel_row is not None else None
    return {
        "path": relative_path,
        "file": file_name,
        "sheet": sheet,
        "row": excel_row,
        "cell": cell,
        "quote": quote[:MAX_QUOTE_CHARS],
        "method": method,
    }


def _trim_row(row: Iterable[Any]) -> list[Any]:
    values = list(row)
    while values and (values[-1] is None or str(values[-1]).strip() == ""):
        values.pop()
    return values


def _read_xlsx(path: Path) -> tuple[list[SheetGrid], list[str]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("缺少 openpyxl，无法解析 .xlsx 文件") from exc

    issues: list[str] = []
    sheets: list[SheetGrid] = []
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for worksheet in workbook.worksheets[:MAX_SHEETS]:
            if worksheet.max_column and worksheet.max_column > MAX_COLS:
                issues.append(f"工作表 {worksheet.title} 列数超过上限 {MAX_COLS}，已跳过")
                continue
            rows: list[list[Any]] = []
            truncated = False
            for raw_row in worksheet.iter_rows(values_only=True):
                row = _trim_row(raw_row[:MAX_COLS])
                rows.append(row)
                if len(rows) > MAX_ROWS:
                    truncated = True
                    break
            if truncated:
                issues.append(f"工作表 {worksheet.title} 数据行数超过上限 {MAX_ROWS}，已跳过")
                continue
            if rows:
                sheets.append(SheetGrid(worksheet.title, rows))
        if len(workbook.worksheets) > MAX_SHEETS:
            issues.append(f"工作簿工作表数量超过上限 {MAX_SHEETS}，仅处理前 {MAX_SHEETS} 个")
    finally:
        workbook.close()
    return sheets, issues


def _decode_csv_bytes(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _read_csv(path: Path) -> tuple[list[SheetGrid], list[str]]:
    issues: list[str] = []
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"无法读取 CSV: {exc}") from exc
    text = _decode_csv_bytes(data)
    sample = text[:4096]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = "\t" if "\t" in sample and "," not in sample else ","

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: list[list[Any]] = []
    truncated = False
    for raw_row in reader:
        if len(raw_row) > MAX_COLS:
            issues.append(f"CSV 列数超过上限 {MAX_COLS}，已跳过")
            return [], issues
        row = _trim_row(raw_row)
        rows.append(row)
        if len(rows) > MAX_ROWS:
            truncated = True
            break
    if truncated:
        issues.append(f"CSV 数据行数超过上限 {MAX_ROWS}，已跳过")
        return [], issues
    return ([SheetGrid("CSV", rows)] if rows else []), issues


def _looks_like_month_title(text: str) -> bool:
    return bool(re.search(r"(?<!\d)(?:[1-9]|1[0-2])月", text))


def _detect_hints(
    grid: SheetGrid,
    header_idx: int,
    catalog: Catalog,
    relative_path: str,
    file_name: str,
) -> SheetHints:
    hints = SheetHints()
    unit_candidates: list[tuple[str, dict[str, Any]]] = []
    year_candidates: list[tuple[int, dict[str, Any]]] = []
    energy_candidates: list[tuple[EnergyType, int | None, dict[str, Any]]] = []

    for row_idx in range(min(header_idx, 10)):
        row = grid.rows[row_idx]
        for col_idx, value in enumerate(row):
            text = _cell_text(value)
            if not text:
                continue
            if "单位" in text:
                unit = catalog.extract_unit_hint(text)
                if unit:
                    unit_candidates.append(
                        (
                            unit,
                            _evidence(
                                relative_path,
                                file_name,
                                grid.name,
                                row_idx,
                                col_idx,
                                text,
                                "sheet_unit_hint",
                            ),
                        )
                    )
            if not _looks_like_month_title(text):
                year = parse_year(text)
                if year is not None and "年" in text:
                    year_candidates.append(
                        (
                            year,
                            _evidence(
                                relative_path,
                                file_name,
                                grid.name,
                                row_idx,
                                col_idx,
                                text,
                                "sheet_year_hint",
                            ),
                        )
                    )
            energy_type, data_type = catalog.analyze_energy_hint(text)
            if energy_type is not None:
                energy_candidates.append(
                    (
                        energy_type,
                        data_type,
                        _evidence(
                            relative_path,
                            file_name,
                            grid.name,
                            row_idx,
                            col_idx,
                            text,
                            "sheet_energy_hint",
                        ),
                    )
                )

    if "单位" in grid.name:
        unit = catalog.extract_unit_hint(grid.name)
        if unit:
            unit_candidates.append(
                (
                    unit,
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        None,
                        None,
                        grid.name,
                        "sheet_name_unit_hint",
                    ),
                )
            )

    if unit_candidates:
        canonical_units = {catalog.canonical_unit_token(item[0]) or item[0] for item in unit_candidates}
        if len(canonical_units) == 1:
            hints.unit_text, hints.unit_evidence = unit_candidates[0]

    if year_candidates:
        distinct_years = {item[0] for item in year_candidates}
        if len(distinct_years) == 1:
            hints.year, hints.year_evidence = year_candidates[0]
    elif not _looks_like_month_title(grid.name):
        sheet_year = parse_year(grid.name)
        if sheet_year is not None and "年" in grid.name:
            hints.year = sheet_year
            hints.year_evidence = _evidence(
                relative_path,
                file_name,
                grid.name,
                None,
                None,
                grid.name,
                "sheet_name_year_hint",
            )

    if not _looks_like_month_title(grid.name):
        energy_type, data_type = catalog.analyze_energy_hint(grid.name)
        if energy_type is not None:
            energy_candidates.insert(
                0,
                (
                    energy_type,
                    data_type,
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        None,
                        None,
                        grid.name,
                        "sheet_name_energy_hint",
                    ),
                ),
            )

    if energy_candidates:
        codes = {item[0].energy_code for item in energy_candidates}
        if len(codes) == 1:
            hints.energy_type = energy_candidates[0][0]
            hints.energy_evidence = energy_candidates[0][2]
            data_types = {item[1] for item in energy_candidates if item[1] is not None}
            hints.energy_data_type = next(iter(data_types)) if len(data_types) == 1 else None
    return hints


def _classify_header_cell(
    raw_value: Any,
    catalog: Catalog,
    hints: SheetHints,
    *,
    extra_unit: str | None = None,
) -> ColumnSpec:
    raw = _cell_text(raw_value)
    if not raw:
        return ColumnSpec(0, "", "unknown")
    if catalog.is_year_header(raw):
        return ColumnSpec(0, raw, "year")
    if catalog.is_period_key_header(raw):
        return ColumnSpec(0, raw, "period_key")
    if catalog.is_energy_key_header(raw):
        return ColumnSpec(0, raw, "energy")
    if catalog.is_data_type_header(raw):
        return ColumnSpec(0, raw, "data_type")
    if catalog.is_unit_header(raw):
        return ColumnSpec(0, raw, "unit")
    if catalog.is_granularity_header(raw):
        return ColumnSpec(0, raw, "granularity")
    if catalog.is_alone_header(raw):
        return ColumnSpec(0, raw, "is_alone")
    explicit_unit = extra_unit or catalog.extract_unit_text(raw)
    if catalog.is_real_value_header(raw):
        return ColumnSpec(0, raw, "real_value", unit_hint=explicit_unit)
    if catalog.is_value_header(raw):
        return ColumnSpec(0, raw, "value", unit_hint=explicit_unit)

    period, residual = parse_period_prefix(raw)
    if period is not None:
        label: LabelAnalysis | None = None
        value_hint: ValueHeaderHint | None = None
        is_real_period = False
        if residual:
            if catalog.is_real_value_header(residual):
                is_real_period = True
            elif catalog.detect_energy_codes(residual):
                label = catalog.analyze_label(
                    residual,
                    unit_hint=extra_unit or hints.unit_text,
                    allow_default_unit=True,
                )
                if label.ignored_reason:
                    label = None
            else:
                value_hint = catalog.analyze_value_header(residual)
                if extra_unit:
                    value_hint = ValueHeaderHint(value_hint.category, extra_unit)
                elif hints.unit_text and not value_hint.raw_unit:
                    value_hint = ValueHeaderHint(value_hint.category, hints.unit_text)
        else:
            unit_for_hint = extra_unit or hints.unit_text
            if unit_for_hint:
                value_hint = ValueHeaderHint(None, unit_for_hint)
        return ColumnSpec(
            0,
            raw,
            "period_value",
            period=period,
            label=label,
            is_real_period=is_real_period,
            unit_hint=explicit_unit,
            value_hint=value_hint,
        )

    if catalog.detect_energy_codes(raw):
        label = catalog.analyze_label(
            raw,
            unit_hint=extra_unit or hints.unit_text,
            allow_default_unit=True,
        )
        if label.ignored_reason:
            return ColumnSpec(0, raw, "ignored")
        return ColumnSpec(0, raw, "metric", label=label, unit_hint=explicit_unit)
    if catalog.is_pure_unit(raw):
        return ColumnSpec(0, raw, "unit_only")
    return ColumnSpec(0, raw, "unknown")


def _header_score(row: list[Any], catalog: Catalog) -> tuple[int, int]:
    hints = SheetHints()
    specs = [_classify_header_cell(value, catalog, hints) for value in row]
    key_count = sum(
        1
        for spec in specs
        if spec.kind in {"year", "period_key", "energy", "data_type", "unit", "granularity", "is_alone"}
    )
    period_count = sum(1 for spec in specs if spec.kind == "period_value")
    metric_count = sum(1 for spec in specs if spec.kind == "metric")
    value_count = sum(1 for spec in specs if spec.kind in {"value", "real_value"})
    if key_count == 0 and metric_count < 2:
        return 0, 0
    if key_count + period_count + metric_count + value_count < 2:
        return 0, 0
    score = key_count * 4 + period_count * 3 + metric_count * 2 + value_count * 2
    return score, key_count


def _find_header_row(grid: SheetGrid, catalog: Catalog) -> int | None:
    best_idx: int | None = None
    best_score = (0, 0)
    for row_idx in range(min(15, len(grid.rows))):
        score = _header_score(grid.rows[row_idx], catalog)
        if score[0] > best_score[0] or (score[0] == best_score[0] and score[1] > best_score[1] and score[0] > 0):
            best_idx = row_idx
            best_score = score
    return best_idx


def _looks_like_unit_row(row: list[Any], catalog: Catalog) -> bool:
    nonempty = [text for text in (_cell_text(value) for value in row) if text]
    return bool(nonempty) and all(catalog.is_pure_unit(text) for text in nonempty)


def _build_columns(
    grid: SheetGrid,
    header_idx: int,
    catalog: Catalog,
    hints: SheetHints,
) -> tuple[list[ColumnSpec], int]:
    header_row = grid.rows[header_idx]
    unit_row: list[Any] | None = None
    data_start = header_idx + 1
    if header_idx + 1 < len(grid.rows) and _looks_like_unit_row(grid.rows[header_idx + 1], catalog):
        unit_row = grid.rows[header_idx + 1]
        data_start = header_idx + 2

    specs: list[ColumnSpec] = []
    width = max(len(header_row), len(unit_row) if unit_row is not None else 0)
    for col_idx in range(width):
        raw_value = header_row[col_idx] if col_idx < len(header_row) else None
        extra_unit = (
            _cell_text(unit_row[col_idx])
            if unit_row is not None and col_idx < len(unit_row) and _cell_text(unit_row[col_idx])
            else None
        )
        spec = _classify_header_cell(raw_value, catalog, hints, extra_unit=extra_unit)
        spec.col = col_idx
        specs.append(spec)
    return specs, data_start


def _first_spec(specs: list[ColumnSpec], kind: str) -> ColumnSpec | None:
    return next((spec for spec in specs if spec.kind == kind), None)


def _row_is_empty(row: list[Any]) -> bool:
    return not any(_cell_text(value) for value in row)


def _cell_at(row: list[Any], col_idx: int | None) -> Any:
    if col_idx is None or col_idx >= len(row):
        return None
    return row[col_idx]


def _resolve_row_year(
    row: list[Any],
    year_spec: ColumnSpec | None,
    hints: SheetHints,
) -> tuple[int | None, list[str], list[str], list[dict[str, Any]]]:
    issues: list[str] = []
    assumptions: list[str] = []
    evidence: list[dict[str, Any]] = []
    year: int | None = None
    if year_spec is not None:
        raw = _cell_at(row, year_spec.col)
        if _cell_text(raw):
            year = parse_year(raw)
            if year is None:
                issues.append(f"无法识别年份: {_cell_text(raw)}")
        elif hints.year is not None:
            year = hints.year
            assumptions.append("年份取自工作表名称或标题")
            if hints.year_evidence:
                evidence.append(hints.year_evidence)
    elif hints.year is not None:
        year = hints.year
        assumptions.append("年份取自工作表名称或标题")
        if hints.year_evidence:
            evidence.append(hints.year_evidence)
    if year is None and not issues:
        issues.append("缺少年份")
    return year, issues, assumptions, evidence


def _context_from_analysis(
    catalog: Catalog,
    analysis: LabelAnalysis,
    *,
    explicit_dt: ExplicitDataType | None,
    row_unit: str | None,
    label_text: str,
) -> EnergyContext:
    issues = list(analysis.issues)
    assumptions = list(analysis.assumptions)
    if analysis.energy_code is None:
        return EnergyContext(
            None,
            None,
            analysis.data_type,
            analysis.energy_unit,
            analysis.unit_factor,
            analysis.standard_coal_coefficient,
            assumptions,
            issues,
            False,
        )
    energy_type = catalog.get_energy(analysis.energy_code)
    assert energy_type is not None
    data_type = analysis.data_type
    if explicit_dt is not None:
        resolved_dt, dt_issues = catalog.resolve_data_type(
            energy_type,
            explicit=explicit_dt,
            label_text=label_text,
        )
        if dt_issues:
            issues.extend(dt_issues)
        elif data_type is not None and resolved_dt != data_type:
            issues.append("行数据类型与列头识别的数据类型不一致")
        else:
            data_type = resolved_dt

    energy_unit = analysis.energy_unit
    unit_factor = analysis.unit_factor
    if row_unit:
        unit_res = catalog.resolve_unit(row_unit, energy_type, data_type or 0, explicit=True)
        if unit_res.issues:
            issues.extend(unit_res.issues)
        elif energy_unit is not None and unit_res.unit != energy_unit:
            issues.append("行单位与列头单位不一致")
        else:
            energy_unit = unit_res.unit
            unit_factor = unit_res.factor
    coefficient = energy_type.standard_coal_factor if data_type in catalog.consumption_data_types else None
    return EnergyContext(
        energy_type.energy_code,
        energy_type.name,
        data_type,
        energy_unit,
        unit_factor,
        coefficient,
        assumptions,
        issues,
        False,
    )


def _hint_category(dtype: int | None) -> str | None:
    if dtype is None:
        return None
    if dtype in {2, 7, 8}:
        return "cost"
    if dtype in {1, 3, 4, 5}:
        return "consumption"
    return None


def _context_from_row(
    catalog: Catalog,
    energy_text: str,
    *,
    explicit_dt: ExplicitDataType | None,
    unit_text: str | None,
    value_hint: ValueHeaderHint | None,
    hints: SheetHints,
    label_text: str | None = None,
) -> EnergyContext:
    text = label_text if label_text is not None else energy_text
    code = catalog.resolve_energy_code(energy_text)
    if code is None:
        analysis = catalog.analyze_label(
            text,
            data_type_hint=explicit_dt,
            unit_hint=unit_text,
            value_hint=value_hint,
            allow_default_unit=True,
        )
        return _context_from_analysis(
            catalog,
            analysis,
            explicit_dt=None,
            row_unit=None,
            label_text=text,
        )

    effective_explicit = explicit_dt
    if effective_explicit is None:
        normalized = normalize_text(text)
        if not COST_RE.search(normalized) and not CONSUMPTION_RE.search(normalized):
            unit_for_category = unit_text or (
                value_hint.raw_unit if value_hint is not None else None
            )
            canonical_unit = (
                catalog.canonical_unit_token(unit_for_category)
                if unit_for_category
                else None
            )
            if canonical_unit in catalog.cost_units:
                effective_explicit = ExplicitDataType("cost")
            elif canonical_unit is not None:
                effective_explicit = ExplicitDataType("consumption")
            elif value_hint is not None and value_hint.category:
                effective_explicit = ExplicitDataType(value_hint.category)
            else:
                category = _hint_category(hints.energy_data_type)
                if category is not None:
                    effective_explicit = ExplicitDataType(category)

    analysis = catalog.analyze_energy_type(
        code,
        explicit=effective_explicit,
        label_text=text,
        unit_text=unit_text,
        value_hint=value_hint,
        allow_default_unit=True,
    )
    return _context_from_analysis(
        catalog,
        analysis,
        explicit_dt=None,
        row_unit=None,
        label_text=text,
    )


def _context_from_sheet_hint(
    catalog: Catalog,
    hints: SheetHints,
    *,
    explicit_dt: ExplicitDataType | None,
    unit_text: str | None,
    value_hint: ValueHeaderHint | None,
) -> EnergyContext:
    if hints.energy_type is None:
        return EnergyContext(None, None, None, None, Decimal(1), None, issues=["缺少能源类型"])
    effective_explicit = explicit_dt
    if effective_explicit is None:
        if value_hint is not None and value_hint.category:
            effective_explicit = ExplicitDataType(value_hint.category)
        else:
            category = _hint_category(hints.energy_data_type)
            if category is not None:
                effective_explicit = ExplicitDataType(category)
    analysis = catalog.analyze_energy_type(
        hints.energy_type.energy_code,
        explicit=effective_explicit,
        label_text="",
        unit_text=unit_text,
        value_hint=value_hint,
        allow_default_unit=True,
    )
    context = _context_from_analysis(
        catalog,
        analysis,
        explicit_dt=None,
        row_unit=None,
        label_text="",
    )
    context.used_energy_hint = True
    context.assumptions.append("能源类型取自工作表名称或标题")
    return context


def _build_group_profile(specs: list[ColumnSpec]) -> GroupProfile:
    first = specs[0]
    if first.label and first.label.energy_code:
        label = first.label
        return GroupProfile(
            labeled=True,
            energy_code=label.energy_code,
            data_type=label.data_type,
            unit=label.energy_unit,
            unit_factor=label.unit_factor,
            coefficient=label.standard_coal_coefficient,
            unit_hint=first.unit_hint,
        )
    value_hint = first.value_hint
    return GroupProfile(
        labeled=False,
        value_category=value_hint.category if value_hint else None,
        value_raw_unit=value_hint.raw_unit if value_hint else None,
        unit_hint=first.unit_hint,
    )


def _profile_key(spec: ColumnSpec) -> tuple[Any, ...]:
    if spec.label and spec.label.energy_code:
        label = spec.label
        return (
            "labeled",
            label.energy_code,
            label.data_type,
            label.energy_unit,
            str(label.unit_factor),
            str(label.standard_coal_coefficient),
        )
    value_hint = spec.value_hint
    return (
        "row",
        value_hint.category if value_hint else None,
        value_hint.raw_unit if value_hint else None,
        spec.unit_hint,
    )


def _select_finest_columns(
    specs: list[ColumnSpec],
) -> tuple[list[ColumnSpec], list[ColumnSpec]]:
    finest = min(spec.period.granularity for spec in specs if spec.period is not None)
    selected = [spec for spec in specs if spec.period and spec.period.granularity == finest]
    ignored = [spec for spec in specs if spec not in selected]
    return selected, ignored


def _parse_optional_dt(
    catalog: Catalog,
    row: list[Any],
    spec: ColumnSpec | None,
    issues: list[str],
) -> ExplicitDataType | None:
    if spec is None:
        return None
    raw = _cell_at(row, spec.col)
    if not _cell_text(raw):
        return None
    explicit, error = catalog.parse_explicit_data_type(raw)
    if error:
        issues.append(error)
    return explicit


def _parse_is_alone(
    catalog: Catalog,
    row: list[Any],
    spec: ColumnSpec | None,
    default_is_alone: int,
) -> tuple[int, bool, list[str]]:
    if spec is None:
        return default_is_alone, True, []
    raw = _cell_at(row, spec.col)
    if not _cell_text(raw):
        return default_is_alone, True, []
    value, error = catalog.parse_is_alone(raw)
    if error:
        return default_is_alone, False, [error]
    return value if value is not None else default_is_alone, False, []


def _confidence(
    assumptions: list[str],
    issues: list[str],
    *,
    used_year_hint: bool,
    used_energy_hint: bool,
) -> float:
    value = 0.98
    if used_year_hint:
        value -= 0.05
    if used_energy_hint:
        value -= 0.05
    for assumption in assumptions:
        if "默认单位" in assumption:
            value -= 0.03
        elif "单独计量" in assumption or "较粗粒度" in assumption or "真实用量" in assumption:
            value -= 0.02
    if issues:
        value = min(value, 0.5)
    return round(max(0.0, min(1.0, value)), 2)


def _merge_assumptions(target: list[str], items: Iterable[str]) -> None:
    for item in items:
        if item and item not in target:
            target.append(item)


def _append_evidence(target: list[dict[str, Any]], items: Iterable[dict[str, Any]]) -> None:
    existing = {
        (item.get("path"), item.get("sheet"), item.get("row"), item.get("cell"), item.get("method"))
        for item in target
    }
    for item in items:
        key = (item.get("path"), item.get("sheet"), item.get("row"), item.get("cell"), item.get("method"))
        if key not in existing and len(target) < MAX_EVIDENCE:
            target.append(item)
            existing.add(key)


def _period_datas_from_row(
    row: list[Any],
    selected_cols: list[ColumnSpec],
    *,
    row_idx: int,
    is_alone: int,
    context: EnergyContext,
    relative_path: str,
    file_name: str,
    sheet: str,
    method: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[str]]:
    datas: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    issues: list[str] = []
    assumptions: list[str] = []

    periods: dict[str, PeriodSpec] = {}
    normal_cols: dict[str, list[ColumnSpec]] = {}
    real_cols: dict[str, list[ColumnSpec]] = {}
    for spec in selected_cols:
        if spec.period is None:
            continue
        periods.setdefault(spec.period.code, spec.period)
        bucket = real_cols if spec.is_real_period else normal_cols
        bucket.setdefault(spec.period.code, []).append(spec)

    if is_alone == 0 and not real_cols:
        issues.append("isAlone=0 需要同时提供用量列和真实用量列")

    def read_columns(spec_list: list[ColumnSpec], label: str) -> list[tuple[Decimal, ColumnSpec]]:
        found: list[tuple[Decimal, ColumnSpec]] = []
        for spec in spec_list:
            raw = _cell_at(row, spec.col)
            if not _cell_text(raw):
                continue
            number = parse_decimal(raw)
            if number is None:
                issues.append(f"{periods[spec.period.code].name} {label}不是有效数字: {_cell_text(raw)}")
                continue
            if context.unit_factor != Decimal(1) and (context.data_type or 1) in {1, 3, 4, 5}:
                number = number * context.unit_factor
            found.append((number, spec))
        return found

    for code in sorted(periods, key=lambda item: period_order(item)):
        period = periods[code]
        normal_values = read_columns(normal_cols.get(code, []), "用量")
        real_values = read_columns(real_cols.get(code, []), "真实用量")

        def pick_value(values: list[tuple[Decimal, ColumnSpec]], label: str) -> tuple[Decimal | None, list[ColumnSpec]]:
            if not values:
                return None, []
            distinct = {item[0] for item in values}
            if len(distinct) > 1:
                issues.append(
                    f"{period.name} 存在多个不同的{label}: "
                    + ", ".join(str(item[0]) for item in values)
                )
                return None, [item[1] for item in values]
            return values[0][0], [item[1] for item in values]

        normal_value, normal_used = pick_value(normal_values, "用量")
        real_value, real_used = pick_value(real_values, "真实用量")
        if normal_value is None and real_value is None:
            continue
        if is_alone == 0:
            if normal_value is None or real_value is None:
                issues.append(f"{period.name} 缺少用量或真实用量")
                continue
            data: dict[str, Any] = {
                "periodCode": period.code,
                "periodName": period.name,
                "energyValue": normal_value,
                "realValue": real_value,
            }
            used_specs = [*normal_used, *real_used]
        else:
            if normal_value is None:
                issues.append(f"{period.name} 仅提供了真实用量，缺少用量")
                continue
            data = {
                "periodCode": period.code,
                "periodName": period.name,
                "energyValue": normal_value,
            }
            used_specs = normal_used
            if real_used:
                assumptions.append("存在真实用量列，但 isAlone=1，已忽略真实用量")
        if context.energy_unit:
            data["energyUnit"] = context.energy_unit
        datas.append(data)
        for spec in used_specs:
            raw = _cell_at(row, spec.col)
            evidence.append(
                _evidence(
                    relative_path,
                    file_name,
                    sheet,
                    row_idx=row_idx,
                    col_idx=spec.col,
                    quote=_quote(raw),
                    method=method,
                )
            )
    return datas, evidence, issues, assumptions


def _parse_period_wide(
    grid: SheetGrid,
    specs: list[ColumnSpec],
    data_start: int,
    hints: SheetHints,
    catalog: Catalog,
    default_is_alone: int,
    relative_path: str,
    file_name: str,
    extension: str,
) -> list[RawEnergyRecord]:
    records: list[RawEnergyRecord] = []
    period_specs = [spec for spec in specs if spec.kind == "period_value"]
    if not period_specs:
        return records
    year_spec = _first_spec(specs, "year")
    energy_spec = _first_spec(specs, "energy")
    dtype_spec = _first_spec(specs, "data_type")
    unit_spec = _first_spec(specs, "unit")
    alone_spec = _first_spec(specs, "is_alone")

    grouped: dict[tuple[Any, ...], list[ColumnSpec]] = {}
    for spec in period_specs:
        grouped.setdefault(_profile_key(spec), []).append(spec)

    for row_idx in range(data_start, len(grid.rows)):
        row = grid.rows[row_idx]
        if _row_is_empty(row):
            continue
        year_text = _cell_text(_cell_at(row, year_spec.col)) if year_spec else ""
        energy_text = _cell_text(_cell_at(row, energy_spec.col)) if energy_spec else ""
        if normalize_text(year_text) in {"合计", "总计", "小计", "合计/平均"} or normalize_text(energy_text) in {
            "合计",
            "总计",
            "小计",
        }:
            continue

        year, year_issues, year_assumptions, year_evidence = _resolve_row_year(row, year_spec, hints)
        if year_spec is not None and _cell_text(_cell_at(row, year_spec.col)):
            _append_evidence(
                year_evidence,
                [
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        row_idx,
                        year_spec.col,
                        _quote(_cell_at(row, year_spec.col)),
                        f"{extension}:period_wide.year",
                    )
                ],
            )
        if energy_spec is not None and energy_text:
            _append_evidence(
                year_evidence,
                [
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        row_idx,
                        energy_spec.col,
                        _quote(energy_text),
                        f"{extension}:period_wide.energy",
                    )
                ],
            )
        explicit_dt = _parse_optional_dt(catalog, row, dtype_spec, year_issues)
        is_alone, defaulted_alone, alone_issues = _parse_is_alone(
            catalog, row, alone_spec, default_is_alone
        )
        year_issues.extend(alone_issues)
        row_unit = _cell_text(_cell_at(row, unit_spec.col)) if unit_spec else ""
        method = f"{extension}:period_wide"

        for profile_key, group_specs in grouped.items():
            selected, ignored = _select_finest_columns(group_specs)
            profile = _build_group_profile(selected)
            group_assumptions: list[str] = []
            group_issues: list[str] = []
            group_evidence: list[dict[str, Any]] = list(year_evidence)
            used_energy_hint = False

            if ignored:
                labels = sorted({spec.period.name for spec in ignored if spec.period})
                group_assumptions.append("已忽略较粗粒度列: " + "、".join(labels))

            value_hint = ValueHeaderHint(profile.value_category, profile.value_raw_unit)
            chosen_unit = row_unit or profile.unit_hint or profile.value_raw_unit
            if sum(bool(item) for item in {row_unit, profile.unit_hint, profile.value_raw_unit}) > 1:
                canonical_units = {
                    catalog.canonical_unit_token(item)
                    for item in (row_unit, profile.unit_hint, profile.value_raw_unit)
                    if item
                }
                if len(canonical_units) > 1:
                    group_issues.append("同一列存在多个不一致的单位标注")

            if profile.labeled:
                label = selected[0].label
                assert label is not None
                context = _context_from_analysis(
                    catalog,
                    label,
                    explicit_dt=explicit_dt,
                    row_unit=row_unit or None,
                    label_text=selected[0].raw,
                )
            elif energy_text:
                context = _context_from_row(
                    catalog,
                    energy_text,
                    explicit_dt=explicit_dt,
                    unit_text=chosen_unit or None,
                    value_hint=value_hint,
                    hints=hints,
                )
            else:
                context = _context_from_sheet_hint(
                    catalog,
                    hints,
                    explicit_dt=explicit_dt,
                    unit_text=chosen_unit or None,
                    value_hint=value_hint,
                )
                used_energy_hint = context.used_energy_hint
                if hints.energy_evidence:
                    group_evidence.append(hints.energy_evidence)

            assumptions = [*year_assumptions, *group_assumptions, *context.assumptions]
            issues = [*year_issues, *group_issues, *context.issues]
            if defaulted_alone:
                assumptions.append(f"未提供单独计量字段，按 default_is_alone={default_is_alone} 处理")
            if context.used_energy_hint and hints.energy_evidence:
                pass

            datas, cell_evidence, cell_issues, cell_assumptions = _period_datas_from_row(
                row,
                selected,
                row_idx=row_idx,
                is_alone=is_alone,
                context=context,
                relative_path=relative_path,
                file_name=file_name,
                sheet=grid.name,
                method=method,
            )
            _append_evidence(group_evidence, cell_evidence)
            issues.extend(cell_issues)
            _merge_assumptions(assumptions, cell_assumptions)
            if not datas and not issues:
                continue

            granularity = selected[0].period.granularity if selected[0].period else None
            values: dict[str, Any] = {
                "year": year,
                "dataType": context.data_type,
                "energyCode": context.energy_code,
                "energyName": context.energy_name,
                "energyUnit": context.energy_unit,
                "standardCoalCoefficient": context.standard_coal_coefficient,
                "granularity": granularity,
                "isAlone": is_alone,
                "datas": datas,
            }
            records.append(
                RawEnergyRecord(
                    values=values,
                    evidence=group_evidence,
                    confidence=_confidence(
                        assumptions,
                        issues,
                        used_year_hint=any("年份取自" in item for item in assumptions),
                        used_energy_hint=used_energy_hint or "工作表名称或标题" in "".join(assumptions),
                    ),
                    assumptions=assumptions,
                    issues=issues,
                    layout="period_wide",
                    source_path=relative_path,
                    sheet=grid.name,
                )
            )
    return records


def _parse_annual_summary(
    grid: SheetGrid,
    specs: list[ColumnSpec],
    data_start: int,
    hints: SheetHints,
    catalog: Catalog,
    default_is_alone: int,
    relative_path: str,
    file_name: str,
    extension: str,
) -> list[RawEnergyRecord]:
    records: list[RawEnergyRecord] = []
    metric_specs = [spec for spec in specs if spec.kind == "metric"]
    if not metric_specs:
        return records
    year_spec = _first_spec(specs, "year")
    dtype_spec = _first_spec(specs, "data_type")
    unit_spec = _first_spec(specs, "unit")
    alone_spec = _first_spec(specs, "is_alone")
    method = f"{extension}:annual_summary"

    for row_idx in range(data_start, len(grid.rows)):
        row = grid.rows[row_idx]
        if _row_is_empty(row):
            continue
        year, year_issues, year_assumptions, year_evidence = _resolve_row_year(row, year_spec, hints)
        if year_spec is not None and _cell_text(_cell_at(row, year_spec.col)):
            _append_evidence(
                year_evidence,
                [
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        row_idx,
                        year_spec.col,
                        _quote(_cell_at(row, year_spec.col)),
                        f"{extension}:annual_summary.year",
                    )
                ],
            )
        explicit_dt = _parse_optional_dt(catalog, row, dtype_spec, year_issues)
        is_alone, defaulted_alone, alone_issues = _parse_is_alone(
            catalog, row, alone_spec, default_is_alone
        )
        row_unit = _cell_text(_cell_at(row, unit_spec.col)) if unit_spec else ""

        for metric in metric_specs:
            raw_cell = _cell_at(row, metric.col)
            if not _cell_text(raw_cell):
                continue
            issues = [*year_issues, *alone_issues]
            assumptions = list(year_assumptions)
            if metric.label is None:
                continue
            if is_alone == 0:
                issues.append("年度汇总列缺少真实用量拆分，不能按 isAlone=0 写入")
            if defaulted_alone:
                assumptions.append(f"未提供单独计量字段，按 default_is_alone={default_is_alone} 处理")
            context = _context_from_analysis(
                catalog,
                metric.label,
                explicit_dt=explicit_dt,
                row_unit=row_unit or None,
                label_text=metric.raw,
            )
            issues.extend(context.issues)
            _merge_assumptions(assumptions, context.assumptions)
            number = parse_decimal(raw_cell)
            if number is None:
                issues.append(f"不是有效数字: {_cell_text(raw_cell)}")
            elif context.unit_factor != Decimal(1) and (context.data_type or 1) in {1, 3, 4, 5}:
                number = number * context.unit_factor
            evidence = [*year_evidence]
            _append_evidence(
                evidence,
                [
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        row_idx,
                        metric.col,
                        _quote(raw_cell),
                        method,
                    )
                ],
            )
            datas: list[dict[str, Any]] = []
            if number is not None:
                data = {
                    "periodCode": "YEAR",
                    "periodName": "全年",
                    "energyValue": number,
                }
                if context.energy_unit:
                    data["energyUnit"] = context.energy_unit
                datas.append(data)
            values = {
                "year": year,
                "dataType": context.data_type,
                "energyCode": context.energy_code,
                "energyName": context.energy_name,
                "energyUnit": context.energy_unit,
                "standardCoalCoefficient": context.standard_coal_coefficient,
                "granularity": 5,
                "isAlone": is_alone,
                "datas": datas,
            }
            records.append(
                RawEnergyRecord(
                    values=values,
                    evidence=evidence,
                    confidence=_confidence(
                        assumptions,
                        issues,
                        used_year_hint=any("年份取自" in item for item in assumptions),
                        used_energy_hint=context.used_energy_hint,
                    ),
                    assumptions=assumptions,
                    issues=issues,
                    layout="annual_summary",
                    source_path=relative_path,
                    sheet=grid.name,
                )
            )
    return records


def _parse_period_metric_long(
    grid: SheetGrid,
    specs: list[ColumnSpec],
    data_start: int,
    hints: SheetHints,
    catalog: Catalog,
    default_is_alone: int,
    relative_path: str,
    file_name: str,
    extension: str,
) -> list[RawEnergyRecord]:
    records: list[RawEnergyRecord] = []
    metric_specs = [spec for spec in specs if spec.kind == "metric"]
    year_spec = _first_spec(specs, "year")
    period_spec_col = _first_spec(specs, "period_key")
    dtype_spec = _first_spec(specs, "data_type")
    unit_spec = _first_spec(specs, "unit")
    alone_spec = _first_spec(specs, "is_alone")
    method = f"{extension}:period_metric_long"

    for row_idx in range(data_start, len(grid.rows)):
        row = grid.rows[row_idx]
        if _row_is_empty(row):
            continue
        year, year_issues, year_assumptions, year_evidence = _resolve_row_year(row, year_spec, hints)
        period_raw = _cell_at(row, period_spec_col.col) if period_spec_col else None
        period = parse_period_label(period_raw, allow_numeric_month=True, allow_year_month=True)
        if year is None and parse_year(period_raw) is not None:
            year_issues = [item for item in year_issues if item != "缺少年份"]
            year = parse_year(period_raw)
            year_assumptions.append("年份取自统计周期")
            if period_spec_col is not None:
                _append_evidence(
                    year_evidence,
                    [
                        _evidence(
                            relative_path,
                            file_name,
                            grid.name,
                            row_idx,
                            period_spec_col.col,
                            _quote(period_raw),
                            f"{extension}:period_metric_long.period_year",
                        )
                    ],
                )
        elif year_spec is not None and _cell_text(_cell_at(row, year_spec.col)):
            _append_evidence(
                year_evidence,
                [
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        row_idx,
                        year_spec.col,
                        _quote(_cell_at(row, year_spec.col)),
                        f"{extension}:period_metric_long.year",
                    )
                ],
            )
        row_issues = list(year_issues)
        if period is None and _cell_text(period_raw):
            row_issues.append(f"无法识别统计周期: {_cell_text(period_raw)}")
        elif period is None:
            row_issues.append("缺少统计周期")
        explicit_dt = _parse_optional_dt(catalog, row, dtype_spec, row_issues)
        is_alone, defaulted_alone, alone_issues = _parse_is_alone(
            catalog, row, alone_spec, default_is_alone
        )
        row_issues.extend(alone_issues)
        row_unit = _cell_text(_cell_at(row, unit_spec.col)) if unit_spec else ""

        for metric in metric_specs:
            raw_cell = _cell_at(row, metric.col)
            if not _cell_text(raw_cell):
                continue
            if metric.label is None:
                continue
            issues = list(row_issues)
            assumptions = list(year_assumptions)
            if is_alone == 0:
                issues.append("长表按 isAlone=0 写入时需提供真实用量列，当前列结构不支持")
            if defaulted_alone:
                assumptions.append(f"未提供单独计量字段，按 default_is_alone={default_is_alone} 处理")
            context = _context_from_analysis(
                catalog,
                metric.label,
                explicit_dt=explicit_dt,
                row_unit=row_unit or None,
                label_text=metric.raw,
            )
            issues.extend(context.issues)
            _merge_assumptions(assumptions, context.assumptions)
            number = parse_decimal(raw_cell)
            if number is None:
                issues.append(f"不是有效数字: {_cell_text(raw_cell)}")
            elif context.unit_factor != Decimal(1) and (context.data_type or 1) in {1, 3, 4, 5}:
                number = number * context.unit_factor
            datas: list[dict[str, Any]] = []
            if period is not None and number is not None:
                data = {
                    "periodCode": period.code,
                    "periodName": period.name,
                    "energyValue": number,
                }
                if context.energy_unit:
                    data["energyUnit"] = context.energy_unit
                datas.append(data)
            evidence = [*year_evidence]
            _append_evidence(
                evidence,
                [
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        row_idx,
                        metric.col,
                        _quote(raw_cell),
                        method,
                    )
                ],
            )
            records.append(
                RawEnergyRecord(
                    values={
                        "year": year,
                        "dataType": context.data_type,
                        "energyCode": context.energy_code,
                        "energyName": context.energy_name,
                        "energyUnit": context.energy_unit,
                        "standardCoalCoefficient": context.standard_coal_coefficient,
                        "granularity": period.granularity if period else None,
                        "isAlone": is_alone,
                        "datas": datas,
                    },
                    evidence=evidence,
                    confidence=_confidence(
                        assumptions,
                        issues,
                        used_year_hint=any("年份取自" in item for item in assumptions),
                        used_energy_hint=context.used_energy_hint,
                    ),
                    assumptions=assumptions,
                    issues=issues,
                    layout="period_metric_long",
                    source_path=relative_path,
                    sheet=grid.name,
                )
            )
    return records


def _parse_long_rows(
    grid: SheetGrid,
    specs: list[ColumnSpec],
    data_start: int,
    hints: SheetHints,
    catalog: Catalog,
    default_is_alone: int,
    relative_path: str,
    file_name: str,
    extension: str,
    *,
    implicit_period: PeriodSpec | None = None,
) -> list[RawEnergyRecord]:
    records: list[RawEnergyRecord] = []
    year_spec = _first_spec(specs, "year")
    period_spec_col = _first_spec(specs, "period_key")
    energy_spec = _first_spec(specs, "energy")
    dtype_spec = _first_spec(specs, "data_type")
    value_spec = _first_spec(specs, "value")
    real_spec = _first_spec(specs, "real_value")
    unit_spec = _first_spec(specs, "unit")
    granularity_spec = _first_spec(specs, "granularity")
    alone_spec = _first_spec(specs, "is_alone")
    if value_spec is None:
        return records
    value_header_hint = catalog.analyze_value_header(value_spec.raw)
    if value_spec.unit_hint and not value_header_hint.raw_unit:
        value_header_hint = ValueHeaderHint(value_header_hint.category, value_spec.unit_hint)
    real_header_hint = (
        catalog.analyze_value_header(real_spec.raw)
        if real_spec is not None
        else ValueHeaderHint(None, None)
    )
    method = f"{extension}:{'annual_long' if implicit_period else 'long_table'}"

    for row_idx in range(data_start, len(grid.rows)):
        row = grid.rows[row_idx]
        if _row_is_empty(row):
            continue
        year, year_issues, year_assumptions, year_evidence = _resolve_row_year(row, year_spec, hints)
        issues = list(year_issues)
        assumptions = list(year_assumptions)

        period_raw = _cell_at(row, period_spec_col.col) if period_spec_col else None
        period: PeriodSpec | None
        if implicit_period is not None:
            period = implicit_period
        else:
            period = parse_period_label(period_raw, allow_numeric_month=True, allow_year_month=True)
            if period is None:
                issues.append(f"无法识别统计周期: {_cell_text(period_raw)}" if _cell_text(period_raw) else "缺少统计周期")
                if year is None:
                    year = parse_year(period_raw)
            elif year is None and parse_year(period_raw) is not None:
                issues = [item for item in issues if item != "缺少年份"]
                year = parse_year(period_raw)
                assumptions.append("年份取自统计周期")
                if period_spec_col is not None:
                    _append_evidence(
                        year_evidence,
                        [
                            _evidence(
                                relative_path,
                                file_name,
                                grid.name,
                                row_idx,
                                period_spec_col.col,
                                _quote(period_raw),
                                f"{extension}:long_table.period_year",
                            )
                        ],
                    )
        if year_spec is not None and _cell_text(_cell_at(row, year_spec.col)):
            _append_evidence(
                year_evidence,
                [
                    _evidence(
                        relative_path,
                        file_name,
                        grid.name,
                        row_idx,
                        year_spec.col,
                        _quote(_cell_at(row, year_spec.col)),
                        f"{extension}:long_table.year",
                    )
                ],
            )

        explicit_dt = _parse_optional_dt(catalog, row, dtype_spec, issues)
        is_alone, defaulted_alone, alone_issues = _parse_is_alone(
            catalog, row, alone_spec, default_is_alone
        )
        issues.extend(alone_issues)
        if defaulted_alone:
            assumptions.append(f"未提供单独计量字段，按 default_is_alone={default_is_alone} 处理")

        granularity_raw = _cell_at(row, granularity_spec.col) if granularity_spec else None
        if _cell_text(granularity_raw):
            declared_granularity, gran_error = catalog.parse_granularity(granularity_raw)
            if gran_error:
                issues.append(gran_error)
            elif period is not None and declared_granularity != period.granularity:
                issues.append("统计粒度列与统计周期不一致")

        cell = _cell_at(row, value_spec.col)
        real_cell = _cell_at(row, real_spec.col) if real_spec else None
        if not _cell_text(cell) and not _cell_text(real_cell):
            continue

        energy_text = _cell_text(_cell_at(row, energy_spec.col)) if energy_spec else ""
        row_unit = _cell_text(_cell_at(row, unit_spec.col)) if unit_spec else ""
        unit_candidates = [
            item
            for item in (
                row_unit,
                value_spec.unit_hint,
                value_header_hint.raw_unit,
                real_header_hint.raw_unit,
            )
            if item
        ]
        if len({catalog.canonical_unit_token(item) or item for item in unit_candidates}) > 1:
            issues.append("同一行存在多个不一致的单位标注")
        chosen_unit = row_unit or value_spec.unit_hint or value_header_hint.raw_unit or hints.unit_text

        if not energy_text and hints.energy_type is None:
            context = EnergyContext(None, None, None, None, Decimal(1), None, issues=["缺少能源类型"])
        elif energy_text:
            context = _context_from_row(
                catalog,
                energy_text,
                explicit_dt=explicit_dt,
                unit_text=chosen_unit or None,
                value_hint=value_header_hint,
                hints=hints,
            )
        else:
            context = _context_from_sheet_hint(
                catalog,
                hints,
                explicit_dt=explicit_dt,
                unit_text=chosen_unit or None,
                value_hint=value_header_hint,
            )
            if hints.energy_evidence:
                year_evidence.append(hints.energy_evidence)

        issues.extend(context.issues)
        _merge_assumptions(assumptions, context.assumptions)

        factor = context.unit_factor if context.data_type in {1, 3, 4, 5} else Decimal(1)
        energy_value = parse_decimal(cell) if _cell_text(cell) else None
        if _cell_text(cell) and energy_value is None:
            issues.append(f"不是有效数字: {_cell_text(cell)}")
        real_value = parse_decimal(real_cell) if _cell_text(real_cell) else None
        if _cell_text(real_cell) and real_value is None:
            issues.append(f"真实用量不是有效数字: {_cell_text(real_cell)}")

        datas: list[dict[str, Any]] = []
        evidence = [*year_evidence]
        if period is not None:
            if is_alone == 0:
                if energy_value is None or real_value is None:
                    issues.append("isAlone=0 需要同时提供有效用量和真实用量")
                else:
                    data: dict[str, Any] = {
                        "periodCode": period.code,
                        "periodName": period.name,
                        "energyValue": energy_value * factor,
                        "realValue": real_value * factor,
                    }
                    if context.energy_unit:
                        data["energyUnit"] = context.energy_unit
                    datas.append(data)
            elif energy_value is not None:
                data = {
                    "periodCode": period.code,
                    "periodName": period.name,
                    "energyValue": energy_value * factor,
                }
                if context.energy_unit:
                    data["energyUnit"] = context.energy_unit
                datas.append(data)

        evidence.append(
            _evidence(
                relative_path,
                file_name,
                grid.name,
                row_idx,
                value_spec.col,
                _quote(cell),
                method,
            )
        )
        if is_alone == 0 and real_spec is not None and _cell_text(real_cell):
            evidence.append(
                _evidence(
                    relative_path,
                    file_name,
                    grid.name,
                    row_idx,
                    real_spec.col,
                    _quote(real_cell),
                    method,
                )
            )

        records.append(
            RawEnergyRecord(
                values={
                    "year": year,
                    "dataType": context.data_type,
                    "energyCode": context.energy_code,
                    "energyName": context.energy_name,
                    "energyUnit": context.energy_unit,
                    "standardCoalCoefficient": context.standard_coal_coefficient,
                    "granularity": period.granularity if period else None,
                    "isAlone": is_alone,
                    "datas": datas,
                },
                evidence=evidence,
                confidence=_confidence(
                    assumptions,
                    issues,
                    used_year_hint=any("年份取自" in item for item in assumptions),
                    used_energy_hint=context.used_energy_hint,
                ),
                assumptions=assumptions,
                issues=issues,
                layout="annual_long" if implicit_period else "long_table",
                source_path=relative_path,
                sheet=grid.name,
            )
        )
    return records


def _detect_layout(
    specs: list[ColumnSpec],
    hints: SheetHints,
) -> str | None:
    kinds = {spec.kind for spec in specs}
    period_cols = [spec for spec in specs if spec.kind == "period_value"]
    metric_cols = [spec for spec in specs if spec.kind == "metric"]
    has_year = "year" in kinds or hints.year is not None
    if "period_key" in kinds and metric_cols:
        return "period_metric_long"
    if "period_key" in kinds and "energy" in kinds and ({"value", "real_value"} & kinds):
        return "long_table"
    if period_cols and has_year and (
        "energy" in kinds or hints.energy_type is not None or any(
            (spec.label and spec.label.energy_code) or spec.value_hint for spec in period_cols
        )
    ):
        return "period_wide"
    if metric_cols and has_year:
        return "annual_summary"
    if "energy" in kinds and has_year and ({"value", "real_value"} & kinds):
        return "annual_long"
    return None


def parse_energy_file(
    path: Path,
    relative_path: str,
    catalog: Catalog,
    *,
    default_is_alone: int = 1,
) -> FileParseResult:
    path = Path(path)
    file_name = path.name
    extension = path.suffix.lower().lstrip(".") or "text"
    try:
        if path.suffix.lower() == ".xlsx":
            sheets, read_issues = _read_xlsx(path)
        elif path.suffix.lower() == ".csv":
            sheets, read_issues = _read_csv(path)
        else:
            return FileParseResult(
                relative_path,
                file_name,
                "skipped",
                [],
                [],
                [],
                reason="不支持的文件类型",
            )
    except Exception as exc:
        return FileParseResult(
            relative_path,
            file_name,
            "failed",
            [],
            [],
            [str(exc)],
            reason="文件读取失败",
        )

    records: list[RawEnergyRecord] = []
    layouts: list[str] = []
    issues = list(read_issues)

    for grid in sheets:
        if len(grid.rows) < 2:
            continue
        header_idx = _find_header_row(grid, catalog)
        if header_idx is None:
            continue
        hints = _detect_hints(grid, header_idx, catalog, relative_path, file_name)
        specs, data_start = _build_columns(grid, header_idx, catalog, hints)
        layout = _detect_layout(specs, hints)
        if layout is None:
            continue
        if layout not in layouts:
            layouts.append(layout)

        if layout == "period_wide":
            sheet_records = _parse_period_wide(
                grid,
                specs,
                data_start,
                hints,
                catalog,
                default_is_alone,
                relative_path,
                file_name,
                extension,
            )
        elif layout == "annual_summary":
            sheet_records = _parse_annual_summary(
                grid,
                specs,
                data_start,
                hints,
                catalog,
                default_is_alone,
                relative_path,
                file_name,
                extension,
            )
        elif layout == "period_metric_long":
            sheet_records = _parse_period_metric_long(
                grid,
                specs,
                data_start,
                hints,
                catalog,
                default_is_alone,
                relative_path,
                file_name,
                extension,
            )
        elif layout == "annual_long":
            sheet_records = _parse_long_rows(
                grid,
                specs,
                data_start,
                hints,
                catalog,
                default_is_alone,
                relative_path,
                file_name,
                extension,
                implicit_period=PeriodSpec("YEAR", "全年", 5, 1, 12),
            )
        else:
            sheet_records = _parse_long_rows(
                grid,
                specs,
                data_start,
                hints,
                catalog,
                default_is_alone,
                relative_path,
                file_name,
                extension,
            )
        records.extend(sheet_records)

    if not records and not layouts:
        return FileParseResult(
            relative_path,
            file_name,
            "skipped",
            [],
            [],
            issues,
            reason="未识别为受支持的能源台账",
        )
    return FileParseResult(
        relative_path,
        file_name,
        "parsed",
        layouts,
        records,
        issues,
        reason=None,
    )
