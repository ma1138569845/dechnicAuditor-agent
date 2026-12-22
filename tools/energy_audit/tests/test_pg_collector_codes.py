import importlib.util
import sys
import types
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def restore_import_surface():
    snapshot = dict(sys.modules)
    yield
    for name in tuple(sys.modules):
        if name not in snapshot:
            sys.modules.pop(name, None)
    sys.modules.update(snapshot)


def _module(name):
    module = types.ModuleType(name)
    sys.modules[name] = module
    return module


def _load_pg_collector():
    package = __import__("tools.energy_audit", fromlist=["energy_audit"])
    package.PgDataQuery = type("PgDataQuery", (), {})

    paths = _module("tools.energy_audit._paths")
    paths.PROJECT_ROOT = ROOT

    project_data = _module("tools.energy_audit.project_data")
    for name in (
        "AuditProject",
        "ProjectBase",
        "BuildingInfo",
        "EnergyYearly",
        "EnergyMonthly",
        "EnergyAnomaly",
        "Equipment",
        "MeteringInfo",
        "ManagementInfo",
        "EnergySaving",
        "SharedOfficeUnit",
        "TeamMember",
        "CoopMember",
        "ImageItem",
    ):
        setattr(project_data, name, type(name, (), {}))
    for name in (
        "save_project",
        "SourceResolver",
        "first_non_empty_source",
        "is_valid_coefficient",
        "total_building_area",
        "normalize_photo_category",
        "photo_category_for_equipment",
        "dedupe_image_items",
        "extract_equipment_image_fields",
        "chapter6_route_for_equipment",
    ):
        setattr(project_data, name, lambda *args, **kwargs: None)

    indicators = _module("tools.energy_audit.indicators")
    indicators.compute_project_indicators = lambda *args, **kwargs: {}
    indicators.COEFFICIENT_RANGES = {}

    classifier = _module("tools.energy_audit.institution_classifier")
    classifier.classify_institution = lambda name: ("未分类", "其他")

    file_resolver = _module("tools.energy_audit.file_resolver")
    for name in (
        "enrich_energy_saving_images",
        "enrich_management_info",
        "enrich_meter_ledger",
        "parse_file_ids",
        "resolve_attachment_urls",
        "download_attachment_images",
    ):
        setattr(file_resolver, name, lambda *args, **kwargs: None)

    path = ROOT / "tools" / "energy_audit" / "pg_collector.py"
    spec = importlib.util.spec_from_file_location(
        "pg_collector_under_test",
        path,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_collector_uses_field_type_and_province_namespace():
    module = _load_pg_collector()
    category, resolved = module.resolve_customer_codes(
        {
            "field_type": "20",
            "customer_func": "B",
            "children_func": "",
            "province": "山东",
        }
    )
    assert category == "机关办公"
    assert resolved["public_building_subtype"] == "agency_office"
    assert resolved["dictionary_type"] == "public_build_type"


def test_collector_preserves_raw_codes_when_resolution_fails():
    module = _load_pg_collector()
    category, resolved = module.resolve_customer_codes(
        {
            "field_type": "20",
            "customer_func": "A",
            "children_func": "",
            "province": "山东",
        }
    )
    assert category == ""
    assert resolved["customer_func"] == "A"
    assert resolved["children_func"] == ""
    assert "A1/A2/A3" in resolved["error"]


def test_public_building_raw_codes_are_not_used_as_legacy_institution_codes():
    module = _load_pg_collector()
    _, resolved = module.resolve_customer_codes(
        {
            "field_type": "20",
            "customer_func": "C",
            "children_func": "",
            "province": "山东",
        }
    )
    assert resolved["public_building_subtype"] == "business_office"
    assert module.chapter6_code_context(resolved) == ("", "")


def test_public_building_missing_province_is_not_defaulted_to_shandong():
    module = _load_pg_collector()

    assert module.province_default_for_unit_type("公共建筑") == ""
    assert module.province_default_for_unit_type("公共机构") == "山东"


def test_public_building_missing_province_is_added_to_collection_gaps():
    module = _load_pg_collector()
    result = {
        "found": {
            "customer_info": {
                "field_type": "20",
                "province": "",
            },
        },
        "missing": [],
    }

    module._add_dictionary_collection_gaps(result)

    assert "所属省份（公共建筑类型路由必需）" in result["missing"]


def test_public_building_block_uses_only_registered_bed_values():
    module = _load_pg_collector()

    block = module._build_public_building_block(
        {
            "hotel_bed_num": 200,
            "annual_rented_bed_num": 43800,
            "bed_num": 0,
        }
    )

    assert block == {
        "hotel_bed_num": 200,
        "annual_rented_bed_num": 43800,
        "occupancy": 0.6,
        "occupancy_basis": "平台登记年出租床位数 ÷（客房床位数×365）",
    }


def test_public_building_block_does_not_infer_occupancy_without_bed_count():
    module = _load_pg_collector()

    assert module._build_public_building_block(
        {
            "hotel_bed_num": 0,
            "annual_rented_bed_num": 43800,
            "bed_num": 200,
        }
    ) == {"annual_rented_bed_num": 43800}


def test_pg_people_count_includes_logistics_staff_for_medical_institution():
    module = _load_pg_collector()
    pg_result = {
        "found": {
            "people_count": 578,
            "staff_parts": {
                "work_staff": 578,
                "logistics_staff": 302,
                "clinic_num": 2000,
                "bed_num": 570,
            },
        }
    }

    assert module._pg_people_count(pg_result, "医疗机构", "") == 3450


def test_pg_people_count_includes_logistics_staff_for_non_medical_institution():
    module = _load_pg_collector()
    pg_result = {
        "found": {
            "people_count": 120,
            "staff_parts": {
                "work_staff": 120,
                "logistics_staff": 35,
                "clinic_num": 999,
                "bed_num": 88,
            },
        }
    }

    assert module._pg_people_count(pg_result, "党政机关", "") == 155


def test_pg_people_count_non_medical_only_adds_logistics_staff():
    module = _load_pg_collector()
    pg_result = {
        "found": {
            "staff_parts": {
                "work_staff": 80,
                "logistics_staff": 12,
                "clinic_num": 300,
                "bed_num": 40,
            },
        }
    }

    assert module._pg_people_count(pg_result, "教育机构", "高校") == 92


def test_pg_people_count_falls_back_when_staff_parts_are_absent():
    module = _load_pg_collector()

    assert module._pg_people_count(
        {"found": {"people_count": 66}},
        "党政机关",
        "",
    ) == 66


def test_pg_people_by_year_keeps_each_scene_years_count():
    module = _load_pg_collector()
    scenes = [
        {"year": 2025, "work_staff": 200, "logistics_staff": 34,
         "clinic_num": 999, "bed_num": 88},
        {"year": 2024, "work_staff": 200, "logistics_staff": 29},
        {"year": 2023, "work_staff": 200, "logistics_staff": 28},
        {"year": 2022, "work_staff": 0, "logistics_staff": 0},
    ]

    assert module._pg_people_by_year(scenes, "党政机关", "") == {
        2023: 228,
        2024: 229,
        2025: 234,
    }


def test_pg_people_by_year_uses_medical_four_part_formula():
    module = _load_pg_collector()
    scenes = [
        {
            "year": 2025,
            "work_staff": 100,
            "logistics_staff": 20,
            "clinic_num": 300,
            "bed_num": 80,
        },
        {
            "year": 2024,
            "work_staff": 90,
            "logistics_staff": 15,
            "clinic_num": 280,
            "bed_num": 75,
        },
    ]

    assert module._pg_people_by_year(scenes, "医疗机构", "") == {
        2024: 460,
        2025: 500,
    }

