from tools.energy_audit.indicators import (
    compute_project_indicators,
    energy_yearly_to_yearly_energy_data,
)
from tools.energy_audit.project_data import (
    AuditProject,
    EnergyYearly,
    ProjectBase,
)


def _project() -> AuditProject:
    base = ProjectBase(
        name="测试街道办事处能源审计",
        unit_name="测试街道办事处",
        institution_category="党政机关",
        building_area=1000,
        people_count=234,
    )
    return AuditProject(
        base=base,
        energy_yearly=[
            EnergyYearly(
                year=2023,
                people_count=228,
                electricity_kwh=2280,
                water_m3=228,
            ),
            EnergyYearly(
                year=2024,
                people_count=229,
                electricity_kwh=2280,
                water_m3=229,
            ),
            EnergyYearly(
                year=2025,
                people_count=234,
                electricity_kwh=2280,
                water_m3=234,
            ),
        ],
    )


def test_yearly_conversion_uses_each_years_people_count():
    project = _project()

    converted = [
        energy_yearly_to_yearly_energy_data(ey, project.base)
        for ey in project.energy_yearly
    ]

    assert [item.people_count for item in converted] == [228, 229, 234]


def test_yearly_conversion_falls_back_to_base_for_legacy_data():
    project = _project()
    legacy = EnergyYearly(year=2022, electricity_kwh=100)

    converted = energy_yearly_to_yearly_energy_data(legacy, project.base)

    assert converted.people_count == 234


def test_project_indicators_use_each_years_people_count_as_denominator():
    result = compute_project_indicators(_project())

    assert result["status"] == "ok"
    assert result["people_by_year"] == {
        "2023": 228.0,
        "2024": 229.0,
        "2025": 234.0,
    }
    yearly = result["yearly"]
    assert [item["year"] for item in yearly] == [2023, 2024, 2025]
    assert [item["people_count"] for item in yearly] == [228, 229, 234]
    assert [item["per_capita_energy"]["people_count"] for item in yearly] == [
        228,
        229,
        234,
    ]
    assert [item["per_capita_energy"]["kgce_per_person"] for item in yearly] == [
        3.10,
        3.09,
        3.02,
    ]
    assert [item["water_indicator"]["m3_per_person"] for item in yearly] == [
        1.0,
        1.0,
        1.0,
    ]
