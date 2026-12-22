import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[5]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_docx_asserts():
    path = Path(__file__).resolve().parents[1] / "ea_docx_asserts.py"
    spec = importlib.util.spec_from_file_location(
        "ea_docx_asserts_ch2_region_under_test",
        path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DOCX_ASSERTS = _load_docx_asserts()
W_NS_DECL = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _doc(body: str) -> str:
    return f'<w:document {W_NS_DECL}><w:body>{body}</w:body></w:document>'


def _paragraph(text: str, style: str = "") -> str:
    style_xml = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{style_xml}<w:r><w:t>{text}</w:t></w:r></w:p>"


def test_ch2_22_region_uses_body_heading_when_toc_uses_numeric_style():
    xml = _doc(
        _paragraph("2.2 建筑物概况\t3", "21")
        + _paragraph("2.2 建筑物概况", "21")
        + _paragraph("建筑面积为 10000 m²。")
        + _paragraph("2.3 能源资源管理", "22")
    )

    region = DOCX_ASSERTS.ch2_22_region(xml)

    assert len(region) == 1
    assert "建筑面积为 10000 m²。" in DOCX_ASSERTS._ptext(region[0])
