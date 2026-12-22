from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone, UTC
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from catalog import Catalog, EnergyType, to_json_number
from excel_energy import MAX_EVIDENCE, RawEnergyRecord
from periods import period_name_for_code, period_order, validate_period_code


SCHEMA_VERSION = "1.0"
WRITE_MODE = "fill_blanks"
ALLOWED_VALUE_FIELDS = {
    "year",
    "dataType",
    "energyCode",
    "energyName",
    "energyUnit",
    "standardCoalCoefficient",
    "granularity",
    "isAlone",
    "datas",
    "alones",
}
ALLOWED_DATA_FIELDS = {
    "periodCode",
    "periodName",
    "energyValue",
    "realValue",
    "energyUnit",
}
DATA_TYPES_BY_KIND = {
    "general": {1, 2},
    "heating": {4, 7},
    "transport": {5, 8},
}


class _RecordRejected(Exception):
    def __init__(self, reasons: str | Iterable[str]) -> None:
        if isinstance(reasons, str):
            reasons = [reasons]
        self.reasons = [item for item in reasons if item]
        super().__init__("; ".join(self.reasons))


@dataclass(frozen=True)
class _ValidatedPeriod:
    period_code: str
    period_name: str
    energy_value: Decimal
    real_value: Decimal | None
    energy_unit: str


@dataclass(frozen=True)
class _ValidatedRecord:
    raw: RawEnergyRecord
    year: int
    data_type: int
    energy_type: EnergyType
    energy_unit: str
    granularity: int
    is_alone: int
    coefficient: Decimal | None
    datas: tuple[_ValidatedPeriod, ...]
    confidence: float
    evidence: tuple[dict[str, Any], ...]
    assumptions: tuple[str, ...]

    @property
    def record_key(self) -> dict[str, Any]:
        return {
            "year": self.year,
            "dataType": self.data_type,
            "energyCode": self.energy_type.energy_code,
        }


@dataclass
class PlanBuildResult:
    plan: dict[str, Any]
    rejected: list[dict[str, Any]]
    summary: dict[str, Any]


def build_write_plan(
    raw_records: Iterable[RawEnergyRecord],
    *,
    customer_id: int,
    job_id: str,
    project_id: int | None = None,
    catalog: Catalog | None = None,
    confidence_threshold: float = 0.7,
    generated_at: str | None = None,
) -> PlanBuildResult:
    customer_id = _positive_int(customer_id, "customer_id")
    if project_id is not None:
        project_id = _positive_int(project_id, "project_id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise ValueError("job_id 不能为空")
    if (
        isinstance(confidence_threshold, bool)
        or not isinstance(confidence_threshold, (int, float))
        or not math.isfinite(float(confidence_threshold))
        or not 0 <= float(confidence_threshold) <= 1
    ):
        raise ValueError("confidence_threshold 必须在 0 到 1 之间")

    catalog = catalog or Catalog.load()
    records = list(raw_records)
    validated: list[_ValidatedRecord] = []
    rejected: list[dict[str, Any]] = []

    for record in records:
        try:
            validated.append(
                _validate_record(record, catalog, float(confidence_threshold))
            )
        except _RecordRejected as exc:
            rejected.append(_validation_rejection(record, exc.reasons))

    plan_records: list[dict[str, Any]] = []
    grouped: dict[tuple[int, int, str], list[_ValidatedRecord]] = defaultdict(list)
    for record in validated:
        grouped[(record.year, record.data_type, record.energy_type.energy_code)].append(record)

    for key in sorted(grouped, key=lambda item: (item[0], item[1], item[2])):
        group = grouped[key]
        plan_record, group_rejections = _merge_group(group, customer_id)
        if group_rejections:
            rejected.extend(group_rejections)
        elif plan_record is not None:
            plan_records.append(plan_record)

    plan_records.sort(
        key=lambda item: (
            item["values"]["year"],
            item["values"]["dataType"],
            item["values"]["energyCode"],
        )
    )
    rejected.sort(
        key=lambda item: (
            (item.get("record_key") or {}).get("year") or 0,
            (item.get("record_key") or {}).get("dataType") or 0,
            (item.get("record_key") or {}).get("energyCode") or "",
            ",".join(sorted(source["path"] for source in item.get("sources", []))),
        )
    )

    summary = {
        "raw_records": len(records),
        "records": len(plan_records),
        "periods": sum(len(item["values"]["datas"]) for item in plan_records),
        "rejected": len(rejected),
    }
    plan = {
        "schema_version": SCHEMA_VERSION,
        "job_id": job_id.strip(),
        "customer_id": customer_id,
        "project_id": project_id,
        "mode": WRITE_MODE,
        "generated_at": generated_at or _utc_now(),
        "summary": summary,
        "records": plan_records,
    }
    return PlanBuildResult(plan=plan, rejected=rejected, summary=summary)


def _validate_record(
    raw: RawEnergyRecord,
    catalog: Catalog,
    confidence_threshold: float,
) -> _ValidatedRecord:
    issues = [str(item) for item in (raw.issues or []) if str(item).strip()]
    if issues:
        raise _RecordRejected(issues)
    confidence = _validate_confidence(raw.confidence)
    if confidence < confidence_threshold:
        raise _RecordRejected(
            f"识别置信度 {confidence:.2f} 低于阈值 {confidence_threshold:.2f}"
        )
    evidence = _validate_evidence(raw.evidence)
    values = raw.values
    if not isinstance(values, dict):
        raise _RecordRejected("记录缺少 values 对象")

    unknown_fields = sorted(set(values) - ALLOWED_VALUE_FIELDS)
    if unknown_fields:
        raise _RecordRejected(f"包含不允许写入的字段: {', '.join(unknown_fields)}")
    if values.get("alones"):
        raise _RecordRejected("当前版本不支持自动写入合计计量明细 alones")

    year = _integer_in_range(values.get("year"), 2000, 2100, "年份")
    data_type = _integer_in_range(values.get("dataType"), 1, 8, "数据类型")
    energy_code = catalog.resolve_energy_code(values.get("energyCode"))
    if energy_code is None:
        raise _RecordRejected(f"无法识别能源编码: {values.get('energyCode')}")
    energy_type = catalog.get_energy(energy_code)
    if energy_type is None:
        raise _RecordRejected(f"未知能源编码: {energy_code}")
    _validate_data_type(energy_type, data_type)

    granularity = _integer_in_range(values.get("granularity"), 1, 5, "统计粒度")
    is_alone = _integer_in_range(values.get("isAlone"), 0, 1, "单独计量标记")
    energy_unit = _validate_unit(
        catalog,
        energy_type,
        data_type,
        values.get("energyUnit"),
    )
    coefficient = _validate_coefficient(
        catalog,
        energy_type,
        data_type,
        values.get("standardCoalCoefficient"),
    )
    datas = _validate_datas(
        values.get("datas"),
        catalog=catalog,
        energy_type=energy_type,
        data_type=data_type,
        granularity=granularity,
        is_alone=is_alone,
        energy_unit=energy_unit,
    )
    assumptions = _unique_strings(raw.assumptions or [])
    return _ValidatedRecord(
        raw=raw,
        year=year,
        data_type=data_type,
        energy_type=energy_type,
        energy_unit=energy_unit,
        granularity=granularity,
        is_alone=is_alone,
        coefficient=coefficient,
        datas=tuple(datas),
        confidence=confidence,
        evidence=tuple(evidence),
        assumptions=tuple(assumptions),
    )


def _validate_data_type(energy_type: EnergyType, data_type: int) -> None:
    if data_type == 3:
        raise _RecordRejected("供冷数据类型暂不支持自动映射")
    allowed = DATA_TYPES_BY_KIND.get(energy_type.kind)
    if allowed is None or data_type not in allowed:
        raise _RecordRejected(
            f"数据类型 {data_type} 与能源 {energy_type.name}({energy_type.energy_code}) 不匹配"
        )


def _validate_unit(
    catalog: Catalog,
    energy_type: EnergyType,
    data_type: int,
    raw_unit: Any,
) -> str:
    if not isinstance(raw_unit, str) or not raw_unit.strip():
        raise _RecordRejected("缺少能源单位")
    resolution = catalog.resolve_unit(
        raw_unit.strip(),
        energy_type,
        data_type,
        explicit=True,
    )
    if resolution.issues:
        raise _RecordRejected(resolution.issues)
    if resolution.unit is None:
        raise _RecordRejected(f"无法识别能源单位: {raw_unit}")
    if resolution.factor != Decimal(1):
        raise _RecordRejected(
            f"写入计划必须使用归一化单位 {resolution.unit}，不能使用 {raw_unit}"
        )
    if not catalog.is_unit_compatible(
        energy_type.energy_code,
        data_type,
        resolution.unit,
    ):
        raise _RecordRejected(f"单位 {resolution.unit} 与能源/数据类型不匹配")
    return resolution.unit


def _validate_coefficient(
    catalog: Catalog,
    energy_type: EnergyType,
    data_type: int,
    raw_value: Any,
) -> Decimal | None:
    if data_type not in catalog.consumption_data_types:
        return None
    expected = energy_type.standard_coal_factor
    if raw_value is None:
        return expected
    parsed = _decimal_or_none(raw_value)
    if parsed is None:
        raise _RecordRejected(f"标准煤系数不是有效数字: {raw_value}")
    if parsed != expected:
        raise _RecordRejected(
            f"标准煤系数 {parsed} 与能源 {energy_type.name} 的目录系数 {expected} 不一致"
        )
    return expected


def _validate_datas(
    raw_datas: Any,
    *,
    catalog: Catalog,
    energy_type: EnergyType,
    data_type: int,
    granularity: int,
    is_alone: int,
    energy_unit: str,
) -> list[_ValidatedPeriod]:
    if not isinstance(raw_datas, list) or not raw_datas:
        raise _RecordRejected("datas 至少需要包含一个周期明细")
    deduped: dict[str, _ValidatedPeriod] = {}
    for index, item in enumerate(raw_datas, start=1):
        if not isinstance(item, dict):
            raise _RecordRejected(f"第 {index} 条周期明细不是对象")
        unknown = sorted(set(item) - ALLOWED_DATA_FIELDS)
        if unknown:
            raise _RecordRejected(
                f"第 {index} 条周期明细包含不允许字段: {', '.join(unknown)}"
            )
        code = str(item.get("periodCode") or "").strip()
        if not validate_period_code(code, granularity):
            raise _RecordRejected(
                f"周期编码 {code or '(空)'} 与统计粒度 {granularity} 不匹配"
            )
        name = period_name_for_code(code, granularity)
        energy_value = _required_decimal(item.get("energyValue"), f"周期 {name} 用量")
        real_value = _decimal_or_none(item.get("realValue"))
        if is_alone == 1:
            if real_value is not None and real_value != energy_value:
                raise _RecordRejected(
                    f"周期 {name} 在 isAlone=1 时 realValue 必须等于 energyValue"
                )
            real_value = None
        elif real_value is None:
            raise _RecordRejected(f"周期 {name} 在 isAlone=0 时必须提供 realValue")

        data_unit = item.get("energyUnit")
        if data_unit is not None and str(data_unit).strip():
            unit_resolution = catalog.resolve_unit(
                str(data_unit).strip(),
                energy_type,
                data_type,
                explicit=True,
            )
            if unit_resolution.issues or unit_resolution.unit != energy_unit:
                raise _RecordRejected(
                    f"周期 {name} 单位 {data_unit} 与记录单位 {energy_unit} 不一致"
                )
        period = _ValidatedPeriod(
            period_code=code,
            period_name=name,
            energy_value=energy_value,
            real_value=real_value,
            energy_unit=energy_unit,
        )
        previous = deduped.get(code)
        if previous is not None:
            if (
                previous.energy_value != period.energy_value
                or previous.real_value != period.real_value
            ):
                raise _RecordRejected(f"周期 {name} 重复且数值不一致")
            continue
        deduped[code] = period
    return sorted(
        deduped.values(),
        key=lambda period: (period_order(period.period_code, granularity), period.period_code),
    )


def _merge_group(
    group: list[_ValidatedRecord],
    customer_id: int,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    first = group[0]
    conflicts: list[str] = []
    for attribute, label in (
        ("granularity", "统计粒度"),
        ("is_alone", "单独计量标记"),
        ("energy_unit", "能源单位"),
    ):
        values = sorted({getattr(item, attribute) for item in group})
        if len(values) > 1:
            conflicts.append(f"同一业务键存在不同{label}: {', '.join(map(str, values))}")
    if conflicts:
        return None, [_group_rejection(group, conflicts)]

    merged_periods: dict[str, _ValidatedPeriod] = {}
    for record in group:
        for period in record.datas:
            previous = merged_periods.get(period.period_code)
            if previous is None:
                merged_periods[period.period_code] = period
                continue
            if (
                previous.energy_value != period.energy_value
                or previous.real_value != period.real_value
            ):
                conflicts.append(
                    f"周期 {period.period_name} 存在冲突值: "
                    f"{_decimal_text(previous.energy_value)} 与 "
                    f"{_decimal_text(period.energy_value)}"
                )
    if conflicts:
        return None, [_group_rejection(group, _unique_strings(conflicts))]

    datas = sorted(
        merged_periods.values(),
        key=lambda period: (
            period_order(period.period_code, first.granularity),
            period.period_code,
        ),
    )
    evidence = _merge_evidence(group)
    assumptions = _unique_strings(
        item for record in group for item in record.assumptions
    )
    confidence = round(min(record.confidence for record in group), 2)
    values = {
        "year": first.year,
        "dataType": first.data_type,
        "energyCode": first.energy_type.energy_code,
        "energyName": first.energy_type.name,
        "energyUnit": first.energy_unit,
        "standardCoalCoefficient": (
            to_json_number(first.coefficient)
            if first.coefficient is not None
            else None
        ),
        "granularity": first.granularity,
        "isAlone": first.is_alone,
        "datas": [
            {
                "periodCode": period.period_code,
                "periodName": period.period_name,
                "energyValue": to_json_number(period.energy_value),
                **(
                    {"realValue": to_json_number(period.real_value)}
                    if period.real_value is not None
                    else {}
                ),
                "energyUnit": period.energy_unit,
            }
            for period in datas
        ],
    }
    record_key = first.record_key
    content_hash = _stable_hash(
        {
            "customer_id": customer_id,
            "record_key": record_key,
            "energyUnit": first.energy_unit,
            "granularity": first.granularity,
            "isAlone": first.is_alone,
            "datas": [_period_hash_payload(period) for period in datas],
        }
    )
    return (
        {
            "record_id": (
                f"energy-{first.year}-{first.data_type}-"
                f"{first.energy_type.energy_code}-{content_hash[:12]}"
            ),
            "domain": "energy",
            "operation": "upsert",
            "record_key": record_key,
            "values": values,
            "evidence": evidence,
            "confidence": confidence,
            "issues": [],
            "assumptions": assumptions,
            "idempotency_key": content_hash,
        },
        [],
    )


def _group_rejection(
    group: list[_ValidatedRecord],
    reasons: list[str],
) -> dict[str, Any]:
    sources = _unique_sources(group)
    return {
        "record_key": group[0].record_key,
        "sources": sources,
        "raw_record_count": len(group),
        "reasons": reasons,
    }


def _validation_rejection(
    raw: RawEnergyRecord,
    reasons: list[str],
) -> dict[str, Any]:
    values = raw.values if isinstance(raw.values, dict) else {}
    record_key = None
    if values:
        record_key = {
            "year": values.get("year"),
            "dataType": values.get("dataType"),
            "energyCode": values.get("energyCode"),
        }
    return {
        "record_key": record_key,
        "sources": [
            {
                "path": raw.source_path,
                "sheet": raw.sheet,
                "layout": raw.layout,
            }
        ],
        "raw_record_count": 1,
        "reasons": reasons,
    }


def _unique_sources(group: list[_ValidatedRecord]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str]] = set()
    sources: list[dict[str, Any]] = []
    for record in group:
        key = (record.raw.source_path, record.raw.sheet, record.raw.layout)
        if key in seen:
            continue
        seen.add(key)
        sources.append(
            {
                "path": record.raw.source_path,
                "sheet": record.raw.sheet,
                "layout": record.raw.layout,
            }
        )
    return sources


def _merge_evidence(group: list[_ValidatedRecord]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for record in group:
        for item in record.evidence:
            key = (
                item.get("path"),
                item.get("sheet"),
                item.get("row"),
                item.get("cell"),
                item.get("method"),
                item.get("quote"),
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(dict(item))
            if len(merged) >= MAX_EVIDENCE:
                return merged
    return merged


def _validate_evidence(raw_evidence: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_evidence, list) or not raw_evidence:
        raise _RecordRejected("记录缺少来源证据 evidence")
    validated: list[dict[str, Any]] = []
    for item in raw_evidence:
        if not isinstance(item, dict):
            raise _RecordRejected("evidence 条目必须是对象")
        for field in ("path", "file", "method"):
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                raise _RecordRejected(f"evidence 缺少必要字段 {field}")
        row = item.get("row")
        if row is not None and (isinstance(row, bool) or not isinstance(row, int) or row < 1):
            raise _RecordRejected(f"evidence 行号无效: {row}")
        validated.append(
            {
                "path": item["path"][:500],
                "file": item["file"][:255],
                "sheet": item.get("sheet") if isinstance(item.get("sheet"), str) else None,
                "row": row,
                "cell": item.get("cell") if isinstance(item.get("cell"), str) else None,
                "quote": item.get("quote") if isinstance(item.get("quote"), str) else None,
                "method": item["method"][:120],
            }
        )
    return validated


def _validate_confidence(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _RecordRejected("记录置信度无效")
    confidence = float(value)
    if not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise _RecordRejected("记录置信度必须在 0 到 1 之间")
    return round(confidence, 2)


def _required_decimal(value: Any, label: str) -> Decimal:
    parsed = _decimal_or_none(value)
    if parsed is None:
        raise _RecordRejected(f"{label}不是有效数字: {value}")
    return parsed


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return Decimal(str(value))
    if isinstance(value, str):
        raw = value.strip().replace(",", "").replace("，", "")
        if not raw:
            return None
        try:
            parsed = Decimal(raw)
        except InvalidOperation:
            return None
        return parsed if parsed.is_finite() else None
    return None


def _decimal_text(value: Decimal) -> str:
    normalized = format(value.normalize(), "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    if normalized in {"", "-0"}:
        return "0"
    return normalized


def _period_hash_payload(period: _ValidatedPeriod) -> dict[str, Any]:
    return {
        "periodCode": period.period_code,
        "energyValue": _decimal_text(period.energy_value),
        "realValue": (
            _decimal_text(period.real_value)
            if period.real_value is not None
            else None
        ),
    }


def _stable_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} 必须是正整数")
    return value


def _integer_in_range(value: Any, minimum: int, maximum: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _RecordRejected(f"{label}无效: {value}")
    if not minimum <= value <= maximum:
        raise _RecordRejected(f"{label}超出范围 {minimum}-{maximum}: {value}")
    return value


def _unique_strings(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            result.append(text)
            seen.add(text)
    return result


def _utc_now() -> str:
    return (
        datetime.now(UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
