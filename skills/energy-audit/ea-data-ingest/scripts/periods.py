from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any


@dataclass(frozen=True)
class PeriodSpec:
    code: str
    name: str
    granularity: int
    start_month: int
    end_month: int

    @property
    def order(self) -> int:
        return self.start_month


MONTH_CN = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
    "十一": 11,
    "十二": 12,
    "正": 1,
}

QUARTER_CN = {"一": 1, "二": 2, "三": 3, "四": 4}

DOUBLE_MONTHS = {(1, 2), (3, 4), (5, 6), (7, 8), (9, 10), (11, 12)}
QUARTERS = {(1, 3), (4, 6), (7, 9), (10, 12)}
HALVES = {(1, 6), (7, 12)}

YEAR_CODES = {"YEAR"}
MONTH_CODES = {f"{month:02d}" for month in range(1, 13)}
DOUBLE_CODES = {f"{start:02d}~{end:02d}" for start, end in DOUBLE_MONTHS}
QUARTER_CODES = {f"{start:02d}~{end:02d}" for start, end in QUARTERS}
HALF_CODES = {f"{start:02d}~{end:02d}" for start, end in HALVES}

PERIOD_CODES_BY_GRANULARITY = {
    1: MONTH_CODES,
    2: DOUBLE_CODES,
    3: QUARTER_CODES,
    4: HALF_CODES,
    5: YEAR_CODES,
}

_RANGE_RE = re.compile(r"^(\d{1,2})[-~至到](\d{1,2})月?$")
_CN_MONTH_RE = re.compile(r"^([一二三四五六七八九十正]{1,2})月(?:份)?$")
_QUARTER_CN_RE = re.compile(r"^第?([一二三四])季度$|^([一二三四])季$")
_QUARTER_NUM_RE = re.compile(r"^(?:第)?([1-4])季度$|^q([1-4])$|^([1-4])季$")
_MONTH_RE = re.compile(r"^(?:m)?0?([1-9]|1[0-2])(?:月|月份|期)?$")
_YEAR_MONTH_RE = re.compile(r"^(20\d{2})[-/.年](\d{1,2})月?$")


def _clean(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value)).strip().lower()
    text = re.sub(r"\s+", "", text)
    text = text.replace("～", "~").replace("〜", "~").replace("—", "~").replace("–", "~")
    return text.strip("()[]（）【】")


def _month_spec(month: int, name: str | None = None) -> PeriodSpec:
    return PeriodSpec(
        code=f"{month:02d}",
        name=name or f"{month}月",
        granularity=1,
        start_month=month,
        end_month=month,
    )


def _quarter_spec(quarter: int, from_chinese: bool = False) -> PeriodSpec:
    start = (quarter - 1) * 3 + 1
    end = start + 2
    return PeriodSpec(
        code=f"{start:02d}~{end:02d}",
        name=f"第{quarter}季度" if from_chinese else f"{start}-{end}月",
        granularity=3,
        start_month=start,
        end_month=end,
    )


def parse_period_label(
    value: Any,
    *,
    allow_numeric_month: bool = True,
    allow_year_month: bool = True,
) -> PeriodSpec | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return _month_spec(value.month)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not float(value).is_integer():
            return None
        month = int(value)
        if allow_numeric_month and 1 <= month <= 12:
            return _month_spec(month)
        return None

    raw = unicodedata.normalize("NFKC", str(value)).strip()
    if not raw:
        return None
    text = _clean(raw)

    if text in {"全年", "年度", "年", "年合计", "本年合计", "全年合计", "本年累计", "year", "y", "annual"}:
        return PeriodSpec("YEAR", "全年", 5, 1, 12)
    year_range = re.fullmatch(r"0?1[-~至到]12月?", text)
    if year_range:
        return PeriodSpec("YEAR", "全年", 5, 1, 12)

    if "上半年" in text:
        return PeriodSpec("01~06", "上半年", 4, 1, 6)
    if "下半年" in text:
        return PeriodSpec("07~12", "下半年", 4, 7, 12)

    quarter = _parse_quarter(text)
    if quarter is not None:
        return quarter

    year_month = _YEAR_MONTH_RE.fullmatch(text)
    if year_month and allow_year_month:
        month = int(year_month.group(2))
        if 1 <= month <= 12:
            return _month_spec(month)

    match = _RANGE_RE.fullmatch(text)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
        if (start, end) in HALVES:
            return PeriodSpec(f"{start:02d}~{end:02d}", f"{start}-{end}月", 4, start, end)
        if (start, end) in QUARTERS:
            return PeriodSpec(f"{start:02d}~{end:02d}", f"{start}-{end}月", 3, start, end)
        if (start, end) in DOUBLE_MONTHS:
            return PeriodSpec(f"{start:02d}~{end:02d}", f"{start}-{end}月", 2, start, end)
        if start == 1 and end == 12:
            return PeriodSpec("YEAR", "全年", 5, 1, 12)
        return None

    cn_month = _CN_MONTH_RE.fullmatch(text)
    if cn_month:
        month = MONTH_CN.get(cn_month.group(1))
        if month is not None:
            return _month_spec(month)
        return None

    month_match = _MONTH_RE.fullmatch(text)
    if month_match and allow_numeric_month:
        month = int(month_match.group(1))
        if 1 <= month <= 12:
            return _month_spec(month)
    return None


def _parse_quarter(text: str) -> PeriodSpec | None:
    cn_match = _QUARTER_CN_RE.fullmatch(text)
    if cn_match:
        raw = cn_match.group(1) or cn_match.group(2)
        return _quarter_spec(QUARTER_CN[raw], from_chinese=True)
    num_match = _QUARTER_NUM_RE.fullmatch(text)
    if num_match:
        raw = num_match.group(1) or num_match.group(2) or num_match.group(3)
        is_chinese_label = "季度" in text and not text.startswith("q")
        return _quarter_spec(int(raw), from_chinese=is_chinese_label)
    return None


def parse_period_prefix(label: str) -> tuple[PeriodSpec | None, str]:
    raw = unicodedata.normalize("NFKC", str(label or "")).strip()
    if not raw:
        return None, ""

    patterns = [
        re.compile(r"^0?1[-~至到]12月?"),
        re.compile(r"^\d{1,2}[-~至到]\d{1,2}月?"),
        re.compile(r"^(?:上半年|下半年)"),
        re.compile(r"^(?:第)?[一二三四1-4]季度"),
        re.compile(r"^q[1-4]", re.IGNORECASE),
        re.compile(r"^(?:全年|年度)"),
        re.compile(r"^(20\d{2}[-/.年])?(\d{1,2}月|月份|\d{1,2})"),
        re.compile(r"^([一二三四五六七八九十]{1,2}月)"),
    ]
    for pattern in patterns:
        match = pattern.match(raw)
        if not match:
            continue
        period_text = match.group(0)
        period = parse_period_label(period_text)
        if period is not None:
            remainder = raw[match.end() :].strip(" /\\-_:：（）()[]")
            return period, remainder
    return None, raw


def validate_period_code(code: Any, granularity: int) -> bool:
    if not isinstance(code, str):
        return False
    allowed = PERIOD_CODES_BY_GRANULARITY.get(granularity)
    return allowed is not None and code.strip() in allowed


def period_name_for_code(code: str, granularity: int | None = None) -> str:
    normalized = str(code or "").strip()
    if normalized == "YEAR":
        return "全年"
    if granularity == 1 or (granularity is None and normalized in MONTH_CODES):
        if normalized in MONTH_CODES:
            return f"{int(normalized)}月"
    for start, end in QUARTERS:
        if normalized == f"{start:02d}~{end:02d}":
            return f"{start}-{end}月"
    for start, end in DOUBLE_MONTHS:
        if normalized == f"{start:02d}~{end:02d}":
            return f"{start}-{end}月"
    for start, end in HALVES:
        if normalized == f"{start:02d}~{end:02d}":
            return "上半年" if start == 1 else "下半年"
    return normalized


def period_order(code: str, granularity: int | None = None) -> int:
    normalized = str(code or "").strip()
    if normalized == "YEAR":
        return 13
    match = re.match(r"^(\d{1,2})", normalized)
    if match:
        return int(match.group(1))
    return 99
