from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


SKILL_DIR = Path(__file__).resolve().parents[1]
REFERENCES_DIR = SKILL_DIR / "references"


@dataclass(frozen=True)
class EnergyType:
    energy_code: str
    code: str
    name: str
    canonical_unit: str
    standard_coal_factor: Decimal
    kind: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class LabelAnalysis:
    energy_code: str | None
    energy_name: str | None
    data_type: int | None
    energy_unit: str | None
    unit_factor: Decimal
    explicit_unit: bool
    standard_coal_coefficient: Decimal | None
    assumptions: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()
    ignored_reason: str | None = None


@dataclass(frozen=True)
class ExplicitDataType:
    category: str
    value: int | None = None


@dataclass(frozen=True)
class UnitResolution:
    unit: str | None
    factor: Decimal
    explicit: bool
    assumptions: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class ValueHeaderHint:
    category: str | None
    raw_unit: str | None


YEAR_HEADERS = {"年份", "年度", "统计年份", "year", "年"}
PERIOD_KEY_HEADERS = {"期间", "月份", "周期", "统计周期", "period", "month", "所属期间", "时间"}
ENERGY_KEY_HEADERS = {
    "能源",
    "能源类型",
    "能源名称",
    "能源种类",
    "能源编码",
    "energy",
    "energycode",
    "energyname",
    "energytype",
}
DATA_TYPE_HEADERS = {"数据类型", "类型", "数据类别", "datatype"}
VALUE_HEADERS = {
    "数值",
    "用量",
    "能耗值",
    "能耗数",
    "能源消耗量",
    "消耗量",
    "数量",
    "value",
    "amount",
    "统计值",
    "年用量",
    "年度用量",
}
REAL_VALUE_HEADERS = {
    "真实用量",
    "真实能耗",
    "真实用量数",
    "剔除后用量",
    "剔除后能耗",
    "实际用量",
    "realvalue",
    "real_value",
}
UNIT_HEADERS = {"单位", "计量单位", "energyunit", "unit"}
GRANULARITY_HEADERS = {"粒度", "统计粒度", "周期粒度", "granularity"}
IS_ALONE_HEADERS = {"是否单独计量", "单独计量", "isalone", "is_alone"}

IGNORED_METRIC_WORDS = (
    "单价",
    "价格",
    "均价",
    "费率",
    "占比",
    "比重",
    "同比",
    "环比",
    "增长率",
    "下降率",
    "建筑面积",
    "用能人数",
    "人数",
    "指标",
    "单位面积",
    "人均",
    "强度",
    "单耗",
    "定额",
)

COST_RE = re.compile(r"(费用|电费|水费|燃气费|气费|热费|供暖费|采暖费|热力费|油费|金额|支出|费(?!率))")
CONSUMPTION_RE = re.compile(r"(用量|使用量|消耗量|耗量|能耗|用电|用水|用气|用热|用冷|数量)")
QUANTITY_HEADER_RE = re.compile(r"(用量|使用量|消耗量|耗量|能耗|消费量|数量|value|amount)")

UNIT_ALIASES: dict[str, str] = {
    "kwh": "kWh",
    "度": "kWh",
    "千瓦时": "kWh",
    "mwh": "MWh",
    "兆瓦时": "MWh",
    "万kwh": "万kWh",
    "万千瓦时": "万kWh",
    "万度": "万kWh",
    "m3": "m³",
    "立方米": "m³",
    "方": "m³",
    "千m3": "千m³",
    "千立方米": "千m³",
    "万m3": "万m³",
    "万立方米": "万m³",
    "t": "t",
    "吨": "t",
    "kg": "kg",
    "千克": "kg",
    "公斤": "kg",
    "gj": "GJ",
    "吉焦": "GJ",
    "千gj": "千GJ",
    "千吉焦": "千GJ",
    "万gj": "万GJ",
    "万吉焦": "万GJ",
    "mj": "MJ",
    "兆焦": "MJ",
    "kj": "kJ",
    "千焦": "kJ",
    "l": "L",
    "升": "L",
    "元": "元",
    "人民币": "元",
    "rmb": "元",
    "千元": "千元",
    "万元": "万元",
}

COST_UNIT_ALIASES = {"元", "千元", "万元"}
_UNIT_PATTERN = re.compile(
    "|".join(re.escape(key) for key in sorted(UNIT_ALIASES, key=len, reverse=True)),
    re.IGNORECASE,
)
_BRACKET_PATTERN = re.compile(r"[\(（\[]([^()（）\[\]]+)[\)）\]]")
_SLASH_UNIT_PATTERN = re.compile(r"[/\\]\s*([^/\\\s]+)$")
_INTENSITY_UNIT_RE = re.compile(r"[/／]\s*(?:m2|m²|㎡|人|p\b|床|台|间|平方米|万m2|万m²)", re.IGNORECASE)


def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    return text


def normalize_match_text(value: Any) -> str:
    text = normalize_text(value)
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text)


def normalize_header_key(value: Any) -> str:
    text = normalize_text(value)
    text = re.sub(r"[（(\[].*?[）)\]]", "", text)
    return re.sub(r"\s+", "", text)


def normalize_unit_token(value: Any) -> str:
    text = normalize_text(value)
    text = re.sub(r"\s+", "", text)
    text = text.replace("·", "").replace(".", "").replace("³", "3").replace("²", "2")
    return text


class Catalog:
    def __init__(
        self,
        energy_types: list[EnergyType],
        data_types: dict[str, str],
        consumption_data_types: set[int],
        cost_data_types: set[int],
        cost_units: set[str],
        field_catalog: dict[str, Any],
    ) -> None:
        self.energy_types = energy_types
        self.data_types = data_types
        self.consumption_data_types = consumption_data_types
        self.cost_data_types = cost_data_types
        self.cost_units = cost_units
        self.field_catalog = field_catalog
        self._by_code = {item.energy_code: item for item in energy_types}
        self._alias_to_codes: dict[str, set[str]] = {}
        for item in energy_types:
            for alias in (item.energy_code, item.code, item.name, *item.aliases):
                normalized = normalize_match_text(alias)
                if normalized and not normalized.isdigit():
                    self._alias_to_codes.setdefault(normalized, set()).add(item.energy_code)
        ordered = sorted(self._alias_to_codes, key=len, reverse=True)
        self._alias_regex = re.compile("|".join(re.escape(alias) for alias in ordered)) if ordered else None

    @classmethod
    def load(cls, references_dir: Path | None = None) -> Catalog:
        root = Path(references_dir) if references_dir else REFERENCES_DIR
        codes_data = json.loads((root / "energy_codes.json").read_text(encoding="utf-8"))
        field_catalog = json.loads((root / "field_catalog.json").read_text(encoding="utf-8"))
        energy_types = [
            EnergyType(
                energy_code=str(item["energy_code"]),
                code=str(item.get("code", "")),
                name=str(item.get("name", "")),
                canonical_unit=str(item.get("canonical_unit", "")),
                standard_coal_factor=Decimal(str(item.get("standard_coal_factor", 0))),
                kind=str(item.get("kind", "general")),
                aliases=tuple(str(alias) for alias in item.get("aliases", [])),
            )
            for item in codes_data.get("codes", [])
        ]
        return cls(
            energy_types=energy_types,
            data_types={str(key): str(value) for key, value in codes_data.get("data_types", {}).items()},
            consumption_data_types={int(value) for value in codes_data.get("consumption_data_types", [])},
            cost_data_types={int(value) for value in codes_data.get("cost_data_types", [])},
            cost_units={str(value) for value in codes_data.get("cost_units", [])},
            field_catalog=field_catalog,
        )

    def get_energy(self, energy_code: Any) -> EnergyType | None:
        return self._by_code.get(str(energy_code).strip()) if energy_code is not None else None

    def is_year_header(self, value: Any) -> bool:
        return normalize_header_key(value) in YEAR_HEADERS

    def is_period_key_header(self, value: Any) -> bool:
        return normalize_header_key(value) in PERIOD_KEY_HEADERS

    def is_energy_key_header(self, value: Any) -> bool:
        return normalize_header_key(value) in ENERGY_KEY_HEADERS

    def is_data_type_header(self, value: Any) -> bool:
        return normalize_header_key(value) in DATA_TYPE_HEADERS

    def is_value_header(self, value: Any) -> bool:
        return normalize_header_key(value) in VALUE_HEADERS

    def is_real_value_header(self, value: Any) -> bool:
        return normalize_header_key(value) in REAL_VALUE_HEADERS

    def is_unit_header(self, value: Any) -> bool:
        return normalize_header_key(value) in UNIT_HEADERS

    def is_granularity_header(self, value: Any) -> bool:
        return normalize_header_key(value) in GRANULARITY_HEADERS

    def is_alone_header(self, value: Any) -> bool:
        return normalize_header_key(value) in IS_ALONE_HEADERS

    def detect_energy_codes(self, text: Any) -> list[str]:
        normalized = normalize_match_text(text)
        if not normalized or self._alias_regex is None:
            return []
        codes: list[str] = []
        for match in self._alias_regex.finditer(normalized):
            for code in self._alias_to_codes.get(match.group(0), ()):
                if code not in codes:
                    codes.append(code)
        return codes

    def resolve_energy_code(self, value: Any) -> str | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)) and float(value).is_integer():
            value = str(int(value))
        text = unicodedata.normalize("NFKC", str(value)).strip()
        if not text:
            return None
        if text in self._by_code:
            return text
        if text.isdigit() and len(text) == 1 and f"0{text}" in self._by_code:
            return f"0{text}"
        normalized = normalize_match_text(text)
        exact_codes = self._alias_to_codes.get(normalized)
        if exact_codes and len(exact_codes) == 1:
            return next(iter(exact_codes))
        detected = self.detect_energy_codes(text)
        return detected[0] if len(detected) == 1 else None

    def extract_unit_text(self, label: Any) -> str | None:
        raw = unicodedata.normalize("NFKC", str(label or "")).strip()
        if not raw:
            return None
        for match in reversed(list(_BRACKET_PATTERN.finditer(raw))):
            token = self._find_unit_in_text(match.group(1))
            if token is not None:
                return token
        slash_match = _SLASH_UNIT_PATTERN.search(raw)
        if slash_match:
            token = self._find_unit_in_text(slash_match.group(1))
            if token is not None:
                return token
        return None

    def _find_unit_in_text(self, text: str) -> str | None:
        raw = unicodedata.normalize("NFKC", str(text or "")).strip()
        if not raw:
            return None
        if raw.startswith("单位"):
            raw = re.sub(r"^单位\s*[:：]?\s*", "", raw)
        cleaned = normalize_unit_token(raw)
        if cleaned in UNIT_ALIASES:
            return raw
        match = _UNIT_PATTERN.search(cleaned)
        if match:
            return match.group(0)
        return None

    def analyze_label(
        self,
        label: Any,
        *,
        data_type_hint: ExplicitDataType | None = None,
        unit_hint: str | None = None,
        value_hint: ValueHeaderHint | None = None,
        allow_default_unit: bool = True,
    ) -> LabelAnalysis:
        raw = unicodedata.normalize("NFKC", str(label or "")).strip()
        normalize_text(raw)
        compact = normalize_match_text(raw)
        if not compact:
            return LabelAnalysis(None, None, None, None, Decimal(1), False, None, issues=("表头为空",))

        for ignored_word in IGNORED_METRIC_WORDS:
            if normalize_match_text(ignored_word) in compact:
                return LabelAnalysis(
                    None,
                    None,
                    None,
                    None,
                    Decimal(1),
                    False,
                    None,
                    ignored_reason=f"忽略派生指标列: {raw}",
                )
        if _INTENSITY_UNIT_RE.search(raw):
            return LabelAnalysis(
                None,
                None,
                None,
                None,
                Decimal(1),
                False,
                None,
                ignored_reason=f"忽略单位强度指标列: {raw}",
            )

        codes = self.detect_energy_codes(raw)
        if not codes:
            return LabelAnalysis(None, None, None, None, Decimal(1), False, None, issues=("无法识别能源类型",))
        if len(codes) > 1:
            return LabelAnalysis(
                None,
                None,
                None,
                None,
                Decimal(1),
                False,
                None,
                issues=(f"表头匹配到多个能源类型: {', '.join(codes)}",),
            )

        return self.analyze_energy_type(
            codes[0],
            explicit=data_type_hint,
            unit_text=unit_hint,
            label_text=raw,
            value_hint=value_hint,
            allow_default_unit=allow_default_unit,
        )

    def analyze_energy_type(
        self,
        energy_code: Any,
        *,
        explicit: ExplicitDataType | None = None,
        label_text: str = "",
        unit_text: Any = None,
        value_hint: ValueHeaderHint | None = None,
        allow_default_unit: bool = True,
    ) -> LabelAnalysis:
        energy_type = self.get_energy(energy_code)
        if energy_type is None:
            return LabelAnalysis(
                None,
                None,
                None,
                None,
                Decimal(1),
                False,
                None,
                issues=(f"未知能源编码: {energy_code}",),
            )
        data_type, type_issues = self.resolve_data_type(
            energy_type,
            explicit=explicit,
            label_text=label_text,
            value_hint=value_hint,
        )
        if data_type is None:
            return LabelAnalysis(
                energy_type.energy_code,
                energy_type.name,
                None,
                None,
                Decimal(1),
                False,
                None,
                issues=type_issues,
            )

        explicit_unit_text = self.extract_unit_text(label_text)
        raw_unit = explicit_unit_text or unit_text
        unit_result = self.resolve_unit(
            raw_unit,
            energy_type,
            data_type,
            explicit=explicit_unit_text is not None,
            allow_default=allow_default_unit,
        )
        assumptions = list(unit_result.assumptions)
        issues = [*type_issues, *unit_result.issues]

        coefficient = None
        if data_type in self.consumption_data_types:
            coefficient = energy_type.standard_coal_factor
        return LabelAnalysis(
            energy_code=energy_type.energy_code,
            energy_name=energy_type.name,
            data_type=data_type,
            energy_unit=unit_result.unit,
            unit_factor=unit_result.factor,
            explicit_unit=unit_result.explicit,
            standard_coal_coefficient=coefficient,
            assumptions=tuple(assumptions),
            issues=tuple(issues),
        )

    def analyze_energy_hint(self, text: Any) -> tuple[EnergyType | None, int | None]:
        raw = unicodedata.normalize("NFKC", str(text or "")).strip()
        if not raw:
            return None, None
        codes = self.detect_energy_codes(raw)
        if len(codes) != 1:
            return None, None
        energy_type = self._by_code[codes[0]]
        normalized = normalize_text(raw)
        has_cost = bool(COST_RE.search(normalized))
        has_quantity = bool(CONSUMPTION_RE.search(normalized))
        if has_cost and has_quantity:
            return None, None
        if has_cost:
            category = "cost"
        elif has_quantity:
            category = "consumption"
        else:
            category = None
        data_type = None
        if category is not None:
            data_type, issues = self.resolve_data_type(
                energy_type,
                explicit=ExplicitDataType(category),
            )
            if issues:
                data_type = None
        return energy_type, data_type

    def extract_unit_hint(self, text: Any) -> str | None:
        raw = unicodedata.normalize("NFKC", str(text or "")).strip()
        if not raw:
            return None
        raw = re.sub(r"^[^:：]*单位\s*[:：]?\s*", "", raw)
        return self._find_unit_in_text(raw)

    def is_pure_unit(self, text: Any) -> bool:
        raw = unicodedata.normalize("NFKC", str(text or "")).strip()
        if not raw:
            return False
        stripped = re.sub(r"^[\(（\[]|[\)）\]]$", "", raw).strip()
        cleaned = normalize_unit_token(stripped)
        return cleaned in UNIT_ALIASES

    def canonical_unit_token(self, text: Any) -> str | None:
        raw = unicodedata.normalize("NFKC", str(text or "")).strip()
        if not raw:
            return None
        extracted = self.extract_unit_hint(raw) or self.extract_unit_text(raw)
        if extracted is None:
            return None
        return UNIT_ALIASES.get(normalize_unit_token(extracted))

    def analyze_value_header(self, label: Any) -> ValueHeaderHint:
        raw = unicodedata.normalize("NFKC", str(label or "")).strip()
        category: str | None = None
        if COST_RE.search(normalize_text(raw)):
            category = "cost"
        elif QUANTITY_HEADER_RE.search(normalize_text(raw)):
            category = "consumption"
        return ValueHeaderHint(category=category, raw_unit=self.extract_unit_text(raw))

    def parse_explicit_data_type(self, value: Any) -> tuple[ExplicitDataType | None, str | None]:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None, None
        if isinstance(value, bool):
            return None, f"无法识别数据类型: {value}"
        if isinstance(value, (int, float)):
            if not float(value).is_integer():
                return None, f"无法识别数据类型: {value}"
            return self._explicit_from_int(int(value))
        raw = unicodedata.normalize("NFKC", str(value)).strip()
        compact = normalize_match_text(raw)
        if compact.isdigit():
            return self._explicit_from_int(int(compact))
        mapping = {
            "能耗": ExplicitDataType("consumption"),
            "能源消耗": ExplicitDataType("consumption"),
            "消耗": ExplicitDataType("consumption"),
            "消耗量": ExplicitDataType("consumption"),
            "费用": ExplicitDataType("cost"),
            "金额": ExplicitDataType("cost"),
            "成本": ExplicitDataType("cost"),
            "支出": ExplicitDataType("cost"),
            "供冷": ExplicitDataType("exact", 3),
            "供冷能耗": ExplicitDataType("exact", 3),
            "供热能耗": ExplicitDataType("exact", 4),
            "供暖能耗": ExplicitDataType("exact", 4),
            "采暖能耗": ExplicitDataType("exact", 4),
            "交通能耗": ExplicitDataType("exact", 5),
            "车辆能耗": ExplicitDataType("exact", 5),
            "供热费用": ExplicitDataType("exact", 7),
            "供暖费用": ExplicitDataType("exact", 7),
            "采暖费用": ExplicitDataType("exact", 7),
            "交通费用": ExplicitDataType("exact", 8),
            "车辆费用": ExplicitDataType("exact", 8),
        }
        for key, item in mapping.items():
            if normalize_match_text(key) == compact:
                return item, None
        return None, f"无法识别数据类型: {raw}"

    def _explicit_from_int(self, value: int) -> tuple[ExplicitDataType | None, str | None]:
        if value == 1:
            return ExplicitDataType("consumption", 1), None
        if value == 2:
            return ExplicitDataType("cost", 2), None
        if value in {3, 4, 5, 7, 8}:
            return ExplicitDataType("exact", value), None
        return None, f"不支持的数据类型: {value}"

    def resolve_data_type(
        self,
        energy_type: EnergyType,
        *,
        explicit: ExplicitDataType | None = None,
        label_text: str = "",
        value_hint: ValueHeaderHint | None = None,
    ) -> tuple[int | None, tuple[str, ...]]:
        issues: list[str] = []
        category: str | None = None
        exact_value: int | None = None

        if explicit is not None:
            category = explicit.category
            exact_value = explicit.value
        else:
            normalized = normalize_text(label_text)
            has_cost = bool(COST_RE.search(normalized))
            has_quantity = bool(CONSUMPTION_RE.search(normalized))
            if has_cost and has_quantity:
                issues.append("标签同时包含用量和费用，无法确定数据类型")
                return None, tuple(issues)
            if has_cost:
                category = "cost"
            elif has_quantity:
                category = "consumption"
            elif value_hint is not None and value_hint.category:
                category = value_hint.category
            else:
                category = "consumption"

        if category == "exact":
            if exact_value == 3:
                return None, ("供冷数据类型暂不支持自动映射，请人工录入",)
            if exact_value in {4, 7} and energy_type.kind != "heating":
                return None, ("供热数据类型与能源类型不匹配",)
            if exact_value in {5, 8} and energy_type.kind != "transport":
                return None, ("交通数据类型与能源类型不匹配",)
            if exact_value not in self.data_types:
                return None, (f"不支持的数据类型: {exact_value}",)
            return exact_value, ()

        if category == "cost":
            mapping = {"general": 2, "heating": 7, "transport": 8}
            return mapping.get(energy_type.kind, 2), ()
        mapping = {"general": 1, "heating": 4, "transport": 5}
        return mapping.get(energy_type.kind, 1), ()

    def resolve_unit(
        self,
        raw_unit: Any,
        energy_type: EnergyType,
        data_type: int,
        *,
        explicit: bool = True,
        allow_default: bool = True,
    ) -> UnitResolution:
        unit_text = unicodedata.normalize("NFKC", str(raw_unit or "")).strip()
        if data_type in self.cost_data_types:
            if not unit_text:
                return UnitResolution(None, Decimal(1), False, issues=("费用列缺少金额单位，不允许猜测",))
            cleaned = normalize_unit_token(unit_text)
            if cleaned.startswith("单位"):
                cleaned = re.sub(r"^单位[:：]?", "", cleaned)
            if cleaned in {"rmb", "人民币", "¥", "￥"}:
                cleaned = "元"
            normalized = next(
                (canonical for alias, canonical in UNIT_ALIASES.items() if alias == cleaned),
                cleaned,
            )
            if normalized not in self.cost_units:
                return UnitResolution(
                    None,
                    Decimal(1),
                    explicit,
                    issues=(f"费用单位必须为 {'/'.join(sorted(self.cost_units))}，实际为 {unit_text}",),
                )
            return UnitResolution(normalized, Decimal(1), explicit)

        if not unit_text:
            if not allow_default:
                return UnitResolution(None, Decimal(1), False, issues=("用量列缺少计量单位",))
            if not energy_type.canonical_unit:
                return UnitResolution(None, Decimal(1), False, issues=("该能源没有默认计量单位，请显式提供单位",))
            return UnitResolution(
                energy_type.canonical_unit,
                Decimal(1),
                False,
                assumptions=(f"单位缺失，按能源编码 {energy_type.energy_code} 默认单位 {energy_type.canonical_unit} 处理",),
            )

        cleaned = normalize_unit_token(unit_text)
        if cleaned.startswith("单位"):
            cleaned = re.sub(r"^单位[:：]?", "", cleaned)
        canonical_alias = self._canonical_unit_label(cleaned)
        if canonical_alias is None:
            if energy_type.energy_code == "17" and len(unit_text) <= 20:
                return UnitResolution(unit_text, Decimal(1), explicit)
            return UnitResolution(None, Decimal(1), explicit, issues=(f"无法识别计量单位: {unit_text}",))

        code = energy_type.energy_code
        if code == "45":
            if canonical_alias == "kWh":
                return UnitResolution("kWh", Decimal(1), explicit)
            if canonical_alias == "MWh":
                return UnitResolution("kWh", Decimal(1000), explicit)
            if canonical_alias == "万kWh":
                return UnitResolution("kWh", Decimal(10000), explicit)
        elif code in {"25", "35"}:
            if canonical_alias == "m³":
                return UnitResolution("m³", Decimal(1), explicit)
            if canonical_alias == "千m³":
                return UnitResolution("m³", Decimal(1000), explicit)
            if canonical_alias == "万m³":
                return UnitResolution("m³", Decimal(10000), explicit)
        elif code in {"01", "15"}:
            if canonical_alias in {"t", "m³"}:
                return UnitResolution(canonical_alias, Decimal(1), explicit)
            if canonical_alias == "kg":
                return UnitResolution("t", Decimal("0.001"), explicit)
        elif code == "11":
            if canonical_alias == "kg":
                return UnitResolution("kg", Decimal(1), explicit)
            if canonical_alias == "t":
                return UnitResolution("kg", Decimal(1000), explicit)
        elif code == "300301":
            if canonical_alias == "L":
                return UnitResolution("L", Decimal(1), explicit)
        elif code == "300303":
            if canonical_alias == "t":
                return UnitResolution("t", Decimal(1), explicit)
        elif code in {"14", "50", "16"}:
            if canonical_alias == "GJ":
                return UnitResolution("GJ", Decimal(1), explicit)
            if canonical_alias == "千GJ":
                return UnitResolution("GJ", Decimal(1000), explicit)
            if canonical_alias == "万GJ":
                return UnitResolution("GJ", Decimal(10000), explicit)
            if canonical_alias == "MWh":
                return UnitResolution("GJ", Decimal("3.6"), explicit)
            if canonical_alias == "kWh":
                return UnitResolution("GJ", Decimal("0.0036"), explicit)
            if canonical_alias == "MJ":
                return UnitResolution("GJ", Decimal("0.001"), explicit)
            if canonical_alias == "kJ":
                return UnitResolution("GJ", Decimal("0.000001"), explicit)
        elif code == "17":
            return UnitResolution(unit_text, Decimal(1), explicit)

        return UnitResolution(
            None,
            Decimal(1),
            explicit,
            issues=(f"单位 {unit_text} 与能源 {energy_type.name}({code}) 不匹配",),
        )

    def is_unit_compatible(self, energy_code: str, data_type: int, unit: str) -> bool:
        energy_type = self.get_energy(energy_code)
        if energy_type is None or not str(unit or "").strip():
            return False
        canonical_unit = self.canonical_unit_token(unit) or str(unit).strip()
        if data_type in self.cost_data_types:
            return canonical_unit in self.cost_units
        resolved = self.resolve_unit(canonical_unit, energy_type, data_type, explicit=True)
        return not resolved.issues and resolved.unit == canonical_unit

    def parse_granularity(self, value: Any) -> tuple[int | None, str | None]:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None, None
        if isinstance(value, bool):
            return None, f"无法识别统计粒度: {value}"
        if isinstance(value, (int, float)) and float(value).is_integer():
            number = int(value)
            return (number, None) if number in {1, 2, 3, 4, 5} else (None, f"无法识别统计粒度: {value}")
        compact = normalize_match_text(value)
        mapping = {
            "1": 1,
            "月": 1,
            "月度": 1,
            "按月": 1,
            "month": 1,
            "2": 2,
            "双月": 2,
            "双月度": 2,
            "3": 3,
            "季": 3,
            "季度": 3,
            "quarter": 3,
            "4": 4,
            "半年": 4,
            "半年度": 4,
            "5": 5,
            "年": 5,
            "年度": 5,
            "year": 5,
        }
        if compact in mapping:
            return mapping[compact], None
        return None, f"无法识别统计粒度: {value}"

    def parse_is_alone(self, value: Any) -> tuple[int | None, str | None]:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None, None
        if isinstance(value, bool):
            return (1 if value else 0), None
        if isinstance(value, (int, float)) and float(value).is_integer():
            number = int(value)
            return (number, None) if number in {0, 1} else (None, f"无法识别是否单独计量: {value}")
        compact = normalize_match_text(value)
        mapping = {
            "1": 1,
            "是": 1,
            "单独计量": 1,
            "true": 1,
            "yes": 1,
            "y": 1,
            "0": 0,
            "否": 0,
            "非单独计量": 0,
            "false": 0,
            "no": 0,
            "n": 0,
        }
        if compact in mapping:
            return mapping[compact], None
        return None, f"无法识别是否单独计量: {value}"

    @staticmethod
    def _canonical_unit_label(cleaned: str) -> str | None:
        if cleaned in UNIT_ALIASES:
            return UNIT_ALIASES[cleaned]
        for alias, canonical in UNIT_ALIASES.items():
            if alias == cleaned:
                return canonical
        return None


def parse_year(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (datetime, date)):
        year = value.year
        return year if 2000 <= year <= 2100 else None
    if isinstance(value, (int, float)):
        if float(value).is_integer():
            year = int(value)
            return year if 2000 <= year <= 2100 else None
        return None
    raw = unicodedata.normalize("NFKC", str(value)).strip()
    if not raw:
        return None
    matches = {int(item) for item in re.findall(r"(?<!\d)(20\d{2})(?!\d)", raw)}
    if len(matches) != 1:
        return None
    year = next(iter(matches))
    return year if 2000 <= year <= 2100 else None


def parse_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, (int, float)):
        try:
            result = Decimal(str(value))
        except InvalidOperation:
            return None
        return result if result.is_finite() else None
    raw = unicodedata.normalize("NFKC", str(value)).strip()
    if not raw or raw in {"-", "--", "—", "/", "N/A", "n/a"}:
        return None
    raw = raw.replace(",", "").replace("，", "").replace(" ", "")
    raw = raw.replace("¥", "").replace("￥", "").replace("人民币", "").replace("RMB", "").replace("rmb", "")
    for token in sorted(
        [*UNIT_ALIASES.keys(), "元", "万元", "千元"],
        key=len,
        reverse=True,
    ):
        if raw.lower().endswith(token.lower()) and len(raw) > len(token):
            raw = raw[: -len(token)]
            break
    try:
        result = Decimal(raw)
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def to_json_number(value: Decimal | float | None) -> int | float | None:
    if value is None:
        return None
    decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
    if decimal_value == decimal_value.to_integral_value():
        return int(decimal_value)
    return float(decimal_value)
