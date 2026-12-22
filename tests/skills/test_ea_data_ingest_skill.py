"""Tests for the energy-audit ea-data-ingest skill."""
from __future__ import annotations

import copy
import csv
import io
import json
import sys
import urllib.error
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

import hermes_yaml as yaml
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "skills" / "energy-audit" / "ea-data-ingest"
SKILL_PATH = SKILL_DIR / "SKILL.md"
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import archive
import catalog as catalog_module
import classify_files
import excel_energy
import ingest_cli
import write_plan
import writer_client


def _write_csv(path: Path, rows: list[list[object]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerows(rows)


def _column_letter(col_idx: int) -> str:
    number = col_idx + 1
    letters = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _write_minimal_xlsx(
    path: Path,
    rows: list[list[object]],
    sheet_name: str = "Sheet1",
) -> None:
    sheet_rows: list[str] = []
    for row_number, row in enumerate(rows, start=1):
        cells: list[str] = []
        for col_idx, value in enumerate(row):
            if value is None or value == "":
                continue
            ref = f"{_column_letter(col_idx)}{row_number}"
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                text = escape(str(value))
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>')
        sheet_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive_file:
        archive_file.writestr("[Content_Types].xml", content_types)
        archive_file.writestr("_rels/.rels", root_rels)
        archive_file.writestr("xl/workbook.xml", workbook)
        archive_file.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive_file.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _frontmatter_and_body() -> tuple[dict, str]:
    content = SKILL_PATH.read_text(encoding="utf-8")
    assert content.startswith("---")
    match = content.find("\n---", 3)
    assert match != -1
    frontmatter_text = content[3:match]
    body = content[match + 4 :].lstrip("\n")
    frontmatter = yaml.safe_load(frontmatter_text)
    assert isinstance(frontmatter, dict)
    return frontmatter, body


def _plan_record(
    plan: dict,
    data_type: int,
    energy_code: str = "45",
) -> dict:
    for record in plan["records"]:
        values = record["values"]
        if values["dataType"] == data_type and values["energyCode"] == energy_code:
            return record
    raise AssertionError(f"record not found: {data_type}/{energy_code}")


def test_skill_document_contract():
    frontmatter, body = _frontmatter_and_body()
    for field in ("name", "description", "version", "author", "license", "platforms"):
        assert field in frontmatter, f"missing frontmatter field: {field}"
    assert frontmatter["name"] == "ea-data-ingest"
    description = str(frontmatter["description"])
    assert len(description) <= 60
    assert description.rstrip().endswith(".")
    for section in ("## When to Use", "## Procedure", "## Pitfalls", "## Verification"):
        assert section in body
    related = frontmatter["metadata"]["hermes"]["related_skills"]
    assert related
    for name in related:
        hits = (
            list(REPO_ROOT.glob(f"skills/*/{name}/SKILL.md"))
            + list(REPO_ROOT.glob(f"skills/*/*/{name}/SKILL.md"))
            + list(REPO_ROOT.glob(f"optional-skills/*/{name}/SKILL.md"))
            + list(REPO_ROOT.glob(f"optional-skills/*/*/{name}/SKILL.md"))
        )
        assert hits, f"dangling related skill: {name}"


def test_catalog_resolves_energy_aliases_and_normalizes_units():
    catalog = catalog_module.Catalog.load()
    assert catalog.resolve_energy_code("电") == "45"
    assert catalog.resolve_energy_code("电费") == "45"
    assert catalog.resolve_energy_code("气费") == "25"
    assert catalog.resolve_energy_code("水") == "01"

    electricity = catalog.get_energy("45")
    gas = catalog.get_energy("25")
    assert electricity is not None and gas is not None
    mwh = catalog.resolve_unit("MWh", electricity, 1, explicit=True)
    assert mwh.unit == "kWh"
    assert mwh.factor == Decimal(1000)
    cubic_meter = catalog.resolve_unit("立方米", gas, 1, explicit=True)
    assert cubic_meter.unit == "m³"
    assert cubic_meter.factor == Decimal(1)
    ten_thousand = catalog.resolve_unit("万元", electricity, 2, explicit=True)
    assert ten_thousand.unit == "万元"
    assert ten_thousand.factor == Decimal(1)
    assert catalog.is_unit_compatible("25", 1, "立方米") is True


def test_period_wide_csv_splits_consumption_cost_and_water(tmp_path: Path):
    catalog = catalog_module.Catalog.load()
    csv_path = tmp_path / "energy-ledger.csv"
    _write_csv(
        csv_path,
        [
            ["年份", "能源", "单位", "1月", "2月"],
            [2024, "电", "kWh", 100, 200],
            [2024, "电", "元", 80, 160],
            [2024, "水", "m³", 10, 20],
        ],
    )

    parsed = excel_energy.parse_energy_file(csv_path, csv_path.name, catalog)
    assert parsed.status == "parsed"
    assert parsed.layouts == ["period_wide"]
    assert parsed.issues == []
    assert len(parsed.records) == 3

    electricity = next(
        record
        for record in parsed.records
        if record.values["energyCode"] == "45" and record.values["dataType"] == 1
    )
    electricity_cost = next(
        record
        for record in parsed.records
        if record.values["energyCode"] == "45" and record.values["dataType"] == 2
    )
    water = next(
        record for record in parsed.records if record.values["energyCode"] == "01"
    )

    assert electricity.values["energyUnit"] == "kWh"
    assert [item["energyValue"] for item in electricity.values["datas"]] == [
        Decimal(100),
        Decimal(200),
    ]
    assert electricity_cost.values["energyUnit"] == "元"
    assert electricity_cost.values["standardCoalCoefficient"] is None
    assert [item["energyValue"] for item in electricity_cost.values["datas"]] == [
        Decimal(80),
        Decimal(160),
    ]
    assert water.values["energyUnit"] == "m³"
    assert [item["periodCode"] for item in water.values["datas"]] == ["01", "02"]

    evidence = {
        (item["row"], item["cell"]): item["quote"]
        for item in electricity.evidence
        if item["row"] is not None
    }
    assert evidence[(2, "A2")] == "2024"
    assert evidence[(2, "B2")] == "电"
    assert evidence[(2, "D2")] == "100"
    assert evidence[(2, "E2")] == "200"

    plan = write_plan.build_write_plan(
        parsed.records,
        customer_id=123,
        job_id="job-csv",
        catalog=catalog,
    )
    assert plan.summary["records"] == 3
    assert plan.summary["rejected"] == 0
    cost_record = _plan_record(plan.plan, 2, "45")
    assert cost_record["values"]["energyUnit"] == "元"
    assert cost_record["values"]["datas"][0]["energyValue"] == 80


def test_xlsx_unit_row_layout_preserves_excel_row_numbers(tmp_path: Path):
    catalog = catalog_module.Catalog.load()
    xlsx_path = tmp_path / "energy-ledger.xlsx"
    _write_minimal_xlsx(
        xlsx_path,
        [
            ["年份", "能源", "1月", "2月"],
            [None, None, "kWh", "kWh"],
            [2024, "电", 100, 200],
        ],
    )

    classification = classify_files.classify_file(xlsx_path, xlsx_path.name)
    assert classification.supported is True
    assert classification.category == "xlsx"

    parsed = excel_energy.parse_energy_file(xlsx_path, xlsx_path.name, catalog)
    assert parsed.status == "parsed"
    assert parsed.layouts == ["period_wide"]
    assert len(parsed.records) == 1
    record = parsed.records[0]
    assert record.issues == []
    assert [item["energyValue"] for item in record.values["datas"]] == [
        Decimal(100),
        Decimal(200),
    ]
    cell_evidence = {
        (item["row"], item["cell"]): item["quote"]
        for item in record.evidence
        if item["method"] == "xlsx:period_wide"
    }
    assert cell_evidence[(3, "C3")] == "100"
    assert cell_evidence[(3, "D3")] == "200"
    assert all(item["row"] == 3 for item in record.evidence)


def test_annual_summary_splits_consumption_and_cost_and_rejects_is_alone_zero(
    tmp_path: Path,
):
    catalog = catalog_module.Catalog.load()
    csv_path = tmp_path / "annual-summary.csv"
    _write_csv(
        csv_path,
        [
            ["年份", "用电量(kWh)", "电费(万元)"],
            [2024, 100, 1.2],
        ],
    )
    parsed = excel_energy.parse_energy_file(csv_path, csv_path.name, catalog)
    assert parsed.status == "parsed"
    assert parsed.layouts == ["annual_summary"]
    assert len(parsed.records) == 2

    consumption = next(
        record for record in parsed.records if record.values["dataType"] == 1
    )
    cost = next(record for record in parsed.records if record.values["dataType"] == 2)
    assert consumption.values["energyUnit"] == "kWh"
    assert consumption.values["granularity"] == 5
    assert cost.values["energyUnit"] == "万元"
    assert cost.values["granularity"] == 5
    assert cost.values["datas"][0]["periodCode"] == "YEAR"
    assert cost.values["datas"][0]["periodName"] == "全年"
    assert cost.values["datas"][0]["energyValue"] == Decimal("1.2")

    plan = write_plan.build_write_plan(
        parsed.records,
        customer_id=123,
        job_id="job-annual",
        catalog=catalog,
    )
    assert plan.summary["records"] == 2
    assert plan.summary["rejected"] == 0
    consumption_plan = _plan_record(plan.plan, 1, "45")
    cost_plan = _plan_record(plan.plan, 2, "45")
    assert consumption_plan["values"]["datas"][0]["periodCode"] == "YEAR"
    assert cost_plan["values"]["energyUnit"] == "万元"
    assert cost_plan["values"]["datas"][0]["energyValue"] == 1.2
    cost_cells = {
        item["cell"] for item in cost_plan["evidence"] if item["row"] is not None
    }
    assert "C2" in cost_cells

    alone_zero_path = tmp_path / "annual-not-alone.csv"
    _write_csv(
        alone_zero_path,
        [
            ["年份", "是否单独计量", "用电量(kWh)"],
            [2024, 0, 100],
        ],
    )
    alone_zero = excel_energy.parse_energy_file(
        alone_zero_path,
        alone_zero_path.name,
        catalog,
    )
    assert alone_zero.status == "parsed"
    assert alone_zero.records[0].values["isAlone"] == 0
    assert alone_zero.records[0].issues
    rejected_plan = write_plan.build_write_plan(
        alone_zero.records,
        customer_id=123,
        job_id="job-alone-zero",
        catalog=catalog,
    )
    assert rejected_plan.summary["records"] == 0
    assert rejected_plan.summary["rejected"] == 1


def test_long_table_merges_periods_and_idempotency_is_stable(tmp_path: Path):
    catalog = catalog_module.Catalog.load()
    csv_path = tmp_path / "long-ledger.csv"
    _write_csv(
        csv_path,
        [
            ["年份", "月份", "能源", "用量", "单位"],
            [2024, "1月", "电", 100, "kWh"],
            [2024, "2月", "电", 200, "kWh"],
        ],
    )
    parsed = excel_energy.parse_energy_file(csv_path, csv_path.name, catalog)
    assert parsed.status == "parsed"
    assert parsed.layouts == ["long_table"]
    assert len(parsed.records) == 2

    first = write_plan.build_write_plan(
        parsed.records,
        customer_id=123,
        job_id="job-long",
        catalog=catalog,
    )
    second = write_plan.build_write_plan(
        parsed.records,
        customer_id=123,
        job_id="job-long",
        catalog=catalog,
    )
    assert first.summary["records"] == 1
    assert first.summary["rejected"] == 0
    record = first.plan["records"][0]
    assert [item["periodCode"] for item in record["values"]["datas"]] == ["01", "02"]
    assert [item["energyValue"] for item in record["values"]["datas"]] == [100, 200]
    assert len(record["idempotency_key"]) == 64
    assert record["idempotency_key"] == second.plan["records"][0]["idempotency_key"]
    assert record["record_id"] == second.plan["records"][0]["record_id"]
    evidence_cells = {
        (item["row"], item["cell"]) for item in record["evidence"]
    }
    assert (2, "D2") in evidence_cells
    assert (3, "D3") in evidence_cells

    changed_records = copy.deepcopy(parsed.records)
    changed_records[1].values["datas"][0]["energyValue"] = Decimal(300)
    changed = write_plan.build_write_plan(
        changed_records,
        customer_id=123,
        job_id="job-long",
        catalog=catalog,
    )
    assert (
        changed.plan["records"][0]["idempotency_key"]
        != record["idempotency_key"]
    )


def test_write_plan_rejects_unknown_fields_unsafe_values_and_mixed_granularity(
    tmp_path: Path,
):
    catalog = catalog_module.Catalog.load()
    annual_path = tmp_path / "annual.csv"
    _write_csv(
        annual_path,
        [
            ["年份", "用电量(kWh)"],
            [2024, 100],
        ],
    )
    parsed = excel_energy.parse_energy_file(
        annual_path,
        annual_path.name,
        catalog,
    )
    base_record = parsed.records[0]

    def rejection_reasons(record) -> list[str]:
        result = write_plan.build_write_plan(
            [record],
            customer_id=1,
            job_id="job-reject",
            catalog=catalog,
        )
        assert result.summary["records"] == 0
        assert len(result.rejected) == 1
        return result.rejected[0]["reasons"]

    draft_override = copy.deepcopy(base_record)
    draft_override.values["isDraft"] = 1
    assert any("不允许写入的字段" in item for item in rejection_reasons(draft_override))

    alones_override = copy.deepcopy(base_record)
    alones_override.values["alones"] = [{"periodCode": "YEAR"}]
    assert any("alones" in item for item in rejection_reasons(alones_override))

    unresolved = copy.deepcopy(base_record)
    unresolved.issues = ["需要人工确认"]
    assert any("需要人工确认" in item for item in rejection_reasons(unresolved))

    non_normalized_unit = copy.deepcopy(base_record)
    non_normalized_unit.values["energyUnit"] = "MWh"
    non_normalized_unit.values["datas"][0]["energyUnit"] = "MWh"
    assert any("归一化单位" in item for item in rejection_reasons(non_normalized_unit))

    mismatched_period = copy.deepcopy(base_record)
    mismatched_period.values["granularity"] = 1
    assert any("不匹配" in item for item in rejection_reasons(mismatched_period))

    missing_real_value = copy.deepcopy(base_record)
    missing_real_value.values["isAlone"] = 0
    assert any("realValue" in item for item in rejection_reasons(missing_real_value))

    monthly_path = tmp_path / "monthly.csv"
    _write_csv(
        monthly_path,
        [
            ["年份", "能源", "1月"],
            [2024, "电", 100],
        ],
    )
    monthly = excel_energy.parse_energy_file(
        monthly_path,
        monthly_path.name,
        catalog,
    )
    mixed = write_plan.build_write_plan(
        [*monthly.records, *parsed.records],
        customer_id=1,
        job_id="job-mixed",
        catalog=catalog,
    )
    assert mixed.summary["records"] == 0
    assert mixed.summary["rejected"] == 1
    assert any(
        "统计粒度" in reason for reason in mixed.rejected[0]["reasons"]
    )


def test_collect_input_files_rejects_zip_slip(tmp_path: Path):
    zip_path = tmp_path / "package.zip"
    with zipfile.ZipFile(zip_path, "w") as archive_file:
        archive_file.writestr(zipfile.ZipInfo("../escape.csv"), "a,b\n1,2\n")
    output_dir = tmp_path / "output"
    with pytest.raises(archive.ArchiveError, match="路径穿越"):
        archive.collect_input_files(zip_path, output_dir)
    assert not (tmp_path / "escape.csv").exists()


class _FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body
        self.headers = None

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        return False


def test_writer_client_posts_json_with_bearer_and_handles_transport_errors():
    payload = {
        "customer_id": 123,
        "mode": "fill_blanks",
        "records": [{"values": {"energyUnit": "万元"}}],
    }
    captured: dict[str, object] = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeResponse(
            200,
            b'{"code":0,"data":{"created":1,"failed":0}}',
        )

    result = writer_client.post_write_plan(
        "http://127.0.0.1:48080/admin-api/energy-audit/data-ingest/energy/write",
        payload,
        token="secret-token",
        timeout=12,
        urlopen=fake_urlopen,
    )
    assert result["ok"] is True
    assert result["http_status"] == 200
    assert result["response"] == {"code": 0, "data": {"created": 1, "failed": 0}}
    assert captured["timeout"] == 12
    request = captured["request"]
    assert request.get_method() == "POST"
    assert request.full_url.endswith("/energy-audit/data-ingest/energy/write")
    headers = {key.lower(): value for key, value in request.headers.items()}
    assert headers["content-type"] == "application/json; charset=utf-8"
    assert headers["authorization"] == "Bearer secret-token"
    raw_body = request.data.decode("utf-8")
    assert "万元" in raw_body
    assert json.loads(raw_body) == payload

    def http_error(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            400,
            "Bad Request",
            None,
            io.BytesIO(b'{"code":400,"msg":"bad request"}'),
        )

    failed = writer_client.post_write_plan(
        "http://127.0.0.1:48080/admin-api/write",
        payload,
        urlopen=http_error,
    )
    assert failed["ok"] is False
    assert failed["http_status"] == 400
    assert failed["response"] == {"code": 400, "msg": "bad request"}
    assert failed["error"] == "HTTP 400"

    def network_error(request, timeout):
        raise urllib.error.URLError("connection refused")

    unreachable = writer_client.post_write_plan(
        "http://127.0.0.1:48080/admin-api/write",
        payload,
        urlopen=network_error,
    )
    assert unreachable["ok"] is False
    assert unreachable["http_status"] is None
    assert "connection refused" in unreachable["error"]

    with pytest.raises(ValueError):
        writer_client.post_write_plan("ftp://127.0.0.1/write", payload)
    with pytest.raises(ValueError):
        writer_client.post_write_plan(
            "http://127.0.0.1/write",
            payload,
            timeout=0,
        )


def test_ingest_cli_generates_plan_report_and_write_result(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    input_dir = tmp_path / "upload"
    input_dir.mkdir()
    _write_csv(
        input_dir / "energy-ledger.csv",
        [
            ["年份", "用电量(kWh)"],
            [2024, 100],
        ],
    )
    (input_dir / "scan.pdf").write_bytes(b"%PDF-1.4\n%fake\n")

    output_dir = tmp_path / "result"
    exit_code = ingest_cli.main(
        [
            "--input",
            str(input_dir),
            "--customer-id",
            "123",
            "--project-id",
            "9",
            "--output",
            str(output_dir),
            "--job-id",
            "job-cli",
        ]
    )
    assert exit_code == 0
    stdout = capsys.readouterr().out
    summary = json.loads(stdout.strip().splitlines()[-1])
    assert summary["ok"] is True
    assert summary["mode"] == "fill_blanks"

    plan = json.loads((output_dir / "write_plan.json").read_text(encoding="utf-8"))
    report = json.loads((output_dir / "report.json").read_text(encoding="utf-8"))
    assert plan["schema_version"] == "1.0"
    assert plan["customer_id"] == 123
    assert plan["project_id"] == 9
    assert plan["mode"] == "fill_blanks"
    assert len(plan["records"]) == 1
    assert report["status"] == "completed"
    assert report["summary"]["files_total"] == 2
    assert report["summary"]["files_parsed"] == 1
    assert report["summary"]["files_skipped"] == 1
    pdf_entry = next(item for item in report["files"] if item["file"] == "scan.pdf")
    assert pdf_entry["category"] == "pdf"
    assert pdf_entry["supported"] is False
    assert pdf_entry["status"] == "skipped"
    assert pdf_entry["reason"]

    write_output_dir = tmp_path / "write-result"
    fake_transport = {
        "ok": True,
        "http_status": 200,
        "response": {
            "code": 0,
            "data": {
                "total": 1,
                "created": 1,
                "updated": 0,
                "unchanged": 0,
                "skipped": 0,
                "failed": 0,
            },
        },
        "error": None,
    }
    with mock.patch.object(
        ingest_cli,
        "post_write_plan",
        return_value=fake_transport,
    ) as post_mock:
        write_exit = ingest_cli.main(
            [
                "--input",
                str(input_dir),
                "--customer-id",
                "123",
                "--project-id",
                "9",
                "--output",
                str(write_output_dir),
                "--job-id",
                "job-cli",
                "--write-url",
                "http://127.0.0.1:48080/admin-api/energy-audit/data-ingest/energy/write",
                "--token",
                "token-123",
            ]
        )
    assert write_exit == 0
    assert post_mock.call_count == 1
    write_url, sent_payload = post_mock.call_args.args[:2]
    assert write_url.endswith("/energy-audit/data-ingest/energy/write")
    assert post_mock.call_args.kwargs["token"] == "token-123"
    assert sent_payload["customer_id"] == 123
    assert sent_payload["project_id"] == 9
    assert sent_payload["mode"] == "fill_blanks"
    assert len(sent_payload["records"]) == 1
    assert sent_payload["records"][0]["evidence"]

    write_result = json.loads(
        (write_output_dir / "write_result.json").read_text(encoding="utf-8")
    )
    assert write_result["ok"] is True
    assert write_result["response"]["data"]["created"] == 1
