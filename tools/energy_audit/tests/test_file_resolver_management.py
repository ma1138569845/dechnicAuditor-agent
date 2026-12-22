from dataclasses import asdict

from tools.energy_audit import file_resolver
from tools.energy_audit.project_data import (
    AuditProject,
    EnergySaving,
    ProjectBase,
    _dict_to_dataclass,
)


class _Response:
    def __init__(self, content=b"", error=None):
        self.content = content
        self._error = error

    def raise_for_status(self):
        if self._error:
            raise self._error


def _project_with_management_file() -> AuditProject:
    return AuditProject(
        base=ProjectBase(
            name="浙江清华长三角研究院专家公寓能源审计",
            unit_name="浙江清华长三角研究院专家公寓",
            unit_short="专家公寓",
        ),
        energy_saving=[
            EnergySaving(
                statistical_year=2024,
                energy_management=1,
                management_files="2127275371533201408",
            )
        ],
    )


def test_public_building_data_roundtrip_preserves_registered_values():
    project = AuditProject(
        base=ProjectBase(
            name="浙江公共建筑测试项目",
            unit_name="测试酒店",
        ),
        public_building={
            "hotel_bed_num": 200,
            "annual_rented_bed_num": 43800,
            "occupancy": 0.6,
            "occupancy_basis": "平台登记年出租床位数 ÷（客房床位数×365）",
        }
    )

    restored = _dict_to_dataclass(asdict(project), AuditProject)

    assert restored.public_building == project.public_building


def test_download_failure_is_recorded_in_diagnostics(tmp_path, monkeypatch):
    diagnostics = []
    signed_url = (
        "https://example.invalid/management.pdf?token=top-secret#section"
    )

    def fail_download(url, *args, **kwargs):
        raise RuntimeError(f"network unavailable: {url}")

    monkeypatch.setattr(file_resolver, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(file_resolver.requests, "get", fail_download)

    docs = file_resolver.download_attachment_docs(
        [
            {
                "group_id": 2127275371533201408,
                "name": "管理制度.pdf",
                "url": signed_url,
            }
        ],
        diagnostics=diagnostics,
    )

    assert docs == []
    assert diagnostics[0]["download_status"] == "download_failed"
    assert "network unavailable" in diagnostics[0]["error"]
    assert diagnostics[0]["url"] == "https://example.invalid/management.pdf"
    assert "top-secret" not in diagnostics[0]["url"]
    assert "top-secret" not in diagnostics[0]["error"]


def test_management_resolution_failure_is_persisted(monkeypatch):
    project = _project_with_management_file()
    monkeypatch.setattr(
        file_resolver,
        "resolve_attachment_urls",
        lambda *args, **kwargs: [],
    )

    file_resolver.enrich_management_info(
        project,
        base_url="https://example.invalid/files",
    )

    assert project.management.attachment_processing_status == "resolve_failed"
    assert project.management.source_management_files == "2127275371533201408"
    assert project.management.source_management_flag == 1
    assert any(
        row["group_id"] == 2127275371533201408
        and row["download_status"] == "not_found"
        for row in project.management.attachment_diagnostics
    )


def test_extracted_management_text_survives_without_llm_summary(
    tmp_path, monkeypatch
):
    project = _project_with_management_file()
    document = tmp_path / "管理制度.pdf"
    document.write_bytes(b"%PDF-fake")

    monkeypatch.setattr(
        file_resolver,
        "resolve_attachment_urls",
        lambda *args, **kwargs: [
            {
                "group_id": 2127275371533201408,
                "name": "水电费管理办法.pdf",
                "url": "https://example.invalid/management.pdf",
            }
        ],
    )
    monkeypatch.setattr(
        file_resolver,
        "download_attachment_docs",
        lambda attachments, diagnostics=None: [
            {
                "group_id": 2127275371533201408,
                "name": "水电费管理办法.pdf",
                "path": str(document),
            }
        ],
    )
    monkeypatch.setattr(
        file_resolver,
        "extract_doc_text_with_meta",
        lambda path: {
            "text": "第一条 为加强水电费管理，明确后勤保障部门职责。",
            "status": "text_layer",
            "ocr_used": False,
            "error": "",
        },
    )

    file_resolver.enrich_management_info(
        project,
        base_url="https://example.invalid/files",
    )

    assert project.management.attachment_processing_status == "text_extracted"
    assert "后勤保障部门职责" in project.management.management_document_excerpt
    assert project.management.management_document_chars > 0
    assert project.management.source_attachment_names == ["水电费管理办法.pdf"]


def test_multiple_management_files_mark_partial_extraction(
    tmp_path, monkeypatch
):
    project = _project_with_management_file()
    project.energy_saving[0].management_files = (
        "2127275371533201408,2127310228101899776"
    )
    document = tmp_path / "管理制度.pdf"
    document.write_bytes(b"%PDF-fake")
    monkeypatch.setattr(
        file_resolver,
        "resolve_attachment_urls",
        lambda *args, **kwargs: [
            {
                "group_id": 2127275371533201408,
                "name": "管理制度.pdf",
                "url": "https://example.invalid/management.pdf",
            }
        ],
    )
    monkeypatch.setattr(
        file_resolver,
        "download_attachment_docs",
        lambda attachments, diagnostics=None: [
            {
                "group_id": 2127275371533201408,
                "name": "管理制度.pdf",
                "path": str(document),
            }
        ],
    )
    monkeypatch.setattr(
        file_resolver,
        "extract_doc_text_with_meta",
        lambda path: {
            "text": "第一条 明确能源管理职责。",
            "status": "text_layer",
            "ocr_used": False,
            "error": "",
        },
    )

    file_resolver.enrich_management_info(
        project,
        base_url="https://example.invalid/files",
    )

    assert project.management.attachment_processing_status == (
        "text_extracted_partial"
    )
    assert any(
        row["group_id"] == 2127310228101899776
        and row["download_status"] == "not_found"
        for row in project.management.attachment_diagnostics
    )


def test_pdf_without_text_layer_uses_ocr_fallback(tmp_path, monkeypatch):
    pdf = tmp_path / "scanned.pdf"
    pdf.write_bytes(b"%PDF-fake")
    monkeypatch.setattr(file_resolver, "_extract_pdf_text_layer", lambda path: "")
    monkeypatch.setattr(
        file_resolver,
        "_ocr_pdf_document",
        lambda path: ("第一条 能源管理职责。", "rapidocr", ""),
    )

    result = file_resolver.extract_doc_text_with_meta(str(pdf))

    assert result["text"] == "第一条 能源管理职责。"
    assert result["ocr_used"] is True
    assert result["status"] == "ocr"
    assert result["engine"] == "rapidocr"


def test_scanned_pdf_reports_unavailable_ocr(tmp_path, monkeypatch):
    pdf = tmp_path / "scanned.pdf"
    pdf.write_bytes(b"%PDF-fake")
    monkeypatch.setattr(file_resolver, "_extract_pdf_text_layer", lambda path: "")
    monkeypatch.setattr(
        file_resolver,
        "_ocr_pdf_document",
        lambda path: ("", "", "未安装 OCR 引擎"),
    )

    result = file_resolver.extract_doc_text_with_meta(str(pdf))

    assert result["text"] == ""
    assert result["ocr_used"] is False
    assert result["status"] == "extract_failed"
    assert "OCR" in result["error"]
