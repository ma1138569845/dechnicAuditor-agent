import importlib.util
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[5]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_docx_asserts():
    path = Path(__file__).resolve().parents[1] / "ea_docx_asserts.py"
    spec = importlib.util.spec_from_file_location(
        "ea_docx_asserts_platform_gate_under_test",
        path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DOCX_ASSERTS = _load_docx_asserts()
W_NS_DECL = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _doc(body: str) -> str:
    return f'<w:document {W_NS_DECL}><w:body>{body}</w:body></w:document>'


@pytest.mark.parametrize(
    "term",
    (
        "平台登记",
        "平台未登记",
        "未登记",
        "待平台补录",
        "系统数据",
    ),
)
def test_each_exact_platform_term_is_detected(term):
    assert term in DOCX_ASSERTS.platform_language_hits(f"审计情况：{term}。")


def test_banned_term_is_detected_when_word_splits_across_runs():
    xml = _doc(
        '<w:p><w:r><w:t>第1章 建筑概况</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>平台</w:t></w:r>'
        '<w:r><w:t>未登记</w:t></w:r></w:p>'
    )

    assert "平台未登记" in DOCX_ASSERTS.platform_language_hits_from_docx(xml)


def test_platform_language_hits_do_not_join_separate_paragraphs():
    xml = _doc(
        '<w:p><w:r><w:t>第1章 建筑概况</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>系统</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>数据</w:t></w:r></w:p>'
    )

    assert DOCX_ASSERTS.platform_language_hits_from_docx(xml) == []


def test_platform_language_hits_scan_textbox_paragraphs():
    xml = _doc(
        '<w:p><w:r><w:t>第1章 建筑概况</w:t></w:r></w:p>'
        '<w:p><w:pict><w:txbxContent><w:p><w:r>'
        '<w:t>系统</w:t></w:r><w:r><w:t>数据</w:t></w:r>'
        '</w:p></w:txbxContent></w:pict></w:p>'
    )

    assert "系统数据" in DOCX_ASSERTS.platform_language_hits_from_docx(xml)


def test_platform_language_gate_does_not_scan_appendix():
    xml = _doc(
        '<w:p><w:r><w:t>第1章 建筑概况</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>正文不含禁用词。</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>附录1 建筑能耗数据信息表</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>附录保留系统数据原字段。</w:t></w:r></w:p>'
    )

    assert DOCX_ASSERTS.platform_language_hits_from_docx(xml) == []


def test_normal_platform_phrases_do_not_trigger():
    text = "建设信息化平台、智能控制平台和创新平台。"

    assert DOCX_ASSERTS.platform_language_hits(text) == []


def test_allowed_phrase_does_not_mask_banned_status():
    text = "智能控制平台未登记相关数据。"

    assert "未登记" in DOCX_ASSERTS.platform_language_hits(text)


def test_platform_language_gate_is_blocking():
    assert "no_platform_language" not in DOCX_ASSERTS.P1_NONBLOCKING
