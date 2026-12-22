import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[5]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_builder():
    path = Path(__file__).resolve().parents[1] / "build_energy_audit_docx.py"
    spec = importlib.util.spec_from_file_location(
        "ea_docx_builder_pending_data_under_test",
        path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILDER = _load_builder()


def test_pending_data_marker_is_rendered_as_verify_note():
    text = "建筑面积暂未取得【待补充数据】。"

    assert BUILDER.VERIFY_MARK_RE.search(text)
    assert BUILDER._split_by_verify(text) == [
        ("建筑面积暂未取得【待补充数据】。", True),
    ]


def test_legacy_pending_marker_remains_compatible():
    assert BUILDER.VERIFY_MARK_RE.search("建筑面积【待补充】")
