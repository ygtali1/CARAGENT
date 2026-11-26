import json
from pathlib import Path

import pytest

from caragent.lemon_sections import (
    CANONICAL_SECTION_OF, CATALOG_RELATIVE, FULL_TREE_RELATIVE, SEPARATE_ROOTS, TWIN_PAIRS,
    article_section_path, build_section_catalog, full_tree_page_ids, lemon_path_segments,
    page_section_links, matching_section_ids, section_id, section_search_terms,
)
from caragent.local_lemon import parse_archive_file, unique_page_records


FIXTURE_TREE = """
<ul>
<li class="li-folder"><a name="Heating%2C%20Ventilation%20%26%20A%2FC%20%28HVAC%29/"></a><ul>
  <li class="li-folder"><a name="Heating%2C%20Ventilation%20%26%20A%2FC%20%28HVAC%29/HVAC%20Control%20Systems/"></a><ul>
    <li><a href="../pages/10.html">Cabin</a></li>
  </ul></li>
</ul></li>
<li class="li-folder"><a name="Engine%20Performance/"></a><ul>
  <li class="li-folder"><a name="Engine%20Performance/System/"></a><ul>
    <li><a href="../pages/1.html">P0100</a></li>
  </ul></li>
  <li class="li-folder"><a name="Engine%20Performance/Testing%20%26%20Diagnosis/"></a><ul>
    <li><a href="../pages/2.html">P0100 copy</a></li>
  </ul></li>
  <li class="li-folder"><a name="Engine%20Performance/Fuel%20Delivery/"></a><ul>
    <li><a href="../pages/3.html">Fuel pump</a></li>
  </ul></li>
</ul></li>
<li class="li-folder"><a name="Accessories%20%26%20Equipment/"></a><ul>
  <li class="li-folder"><a name="Accessories%20%26%20Equipment/Entertainment%20Systems/"></a><ul>
    <li><a href="../pages/4.html">Audio</a></li>
  </ul></li>
  <li class="li-folder"><a name="Accessories%20%26%20Equipment/Infotainment/"></a><ul>
    <li><a href="../pages/5.html">Navigation</a></li>
  </ul></li>
</ul></li>
<li><a href="../pages/9.html">Orphan</a></li>
</ul>
"""


SECTION_FIXTURE = """
<ul>
<li class="li-folder"><a name="Engine%20Performance/"></a><ul>
  <li class="li-folder"><a name="Engine%20Performance/System/"></a><ul>
    <li><a href="../pages/1.html">P0100</a></li>
  </ul></li>
  <li class="li-folder"><a name="Engine%20Performance/Testing%20%26%20Diagnosis/"></a><ul>
    <li><a href="../pages/2.html">P0100 copy</a></li>
  </ul></li>
</ul></li>
<li><a href="../pages/9.html">Orphan</a></li>
</ul>
"""


def test_article_section_path_uses_canonical_layer2_folder():
    root = "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/"
    assert article_section_path(root + "Repair%20and%20Diagnosis/Brakes/Traction%20Control/Bleeding/") == (
        "Brakes", "Anti-Lock Brakes",
    )
    assert article_section_path(
        root + "Repair%20and%20Diagnosis/Brakes/Mechanical%20-%20Hydraulic/Fluid/"
    ) == ("Brakes", "Mechanical - Hydraulic")
    assert article_section_path(root + "Repair%20and%20Diagnosis/Engine/") is None
    assert article_section_path(root + "Labor%20Times/Brakes/Bleeding/") == (
        "Labor Times / Brakes", "Bleeding",
    )


def test_canonical_section_map_matches_catalog():
    catalog = json.loads(Path(CATALOG_RELATIVE).read_text(encoding="utf-8"))
    expected = {}
    for section in catalog["sections"]:
        canonical = tuple(section["path"])
        for alias in section["aliases"]:
            expected[tuple(alias["path"])] = canonical
    assert expected == CANONICAL_SECTION_OF


def test_page_section_links_collapse_twins_and_skip_shallow_pages():
    payload = page_section_links(SECTION_FIXTURE)
    assert payload["unassigned_pages"] == 1
    assert payload["links"] == [
        {"source": "pages/1.html", "section_id": "engine-performance/system"},
        {"source": "pages/2.html", "section_id": "engine-performance/system"},
    ]
    assert [section["id"] for section in payload["sections"]] == ["engine-performance/system"]
    assert "engine-performance/testing-and-diagnosis" not in {
        section["id"] for section in payload["sections"]
    }


def test_question_matches_section_names_and_aliases():
    hydraulic = {
        "id": "brakes/mechanical-hydraulic",
        "name": "Mechanical - Hydraulic",
        "parent": "Brakes",
        "path": ["Brakes", "Mechanical - Hydraulic"],
        "aliases": [{"name": "not a search term"}],
    }
    anti_lock = {
        "id": "brakes/anti-lock-brakes",
        "name": "Anti-Lock Brakes",
        "parent": "Brakes",
        "path": ["Brakes", "Anti-Lock Brakes"],
    }
    parking = {
        "id": "brakes/parking-brake-system",
        "name": "Parking Brake System",
        "parent": "Brakes",
        "path": ["Brakes", "Parking Brake System"],
    }
    general_brakes = {
        "id": "general-information/brakes",
        "name": "Brakes",
        "parent": "General Information",
        "path": ["General Information", "Brakes"],
    }
    oil = {
        "id": "engine-mechanical/lubrication-system",
        "name": "Lubrication System",
        "parent": "Engine Mechanical",
        "path": ["Engine Mechanical", "Lubrication System"],
    }
    engine_control = {
        "id": "engine-performance/engine-control-systems",
        "name": "Engine Control Systems",
        "parent": "Engine Performance",
        "path": ["Engine Performance", "Engine Control Systems"],
    }
    general_engine = {
        "id": "general-information/engine",
        "name": "Engine",
        "parent": "General Information",
        "path": ["General Information", "Engine"],
    }
    automatic = {
        "id": "transmission/automatic-trans",
        "name": "Automatic Trans",
        "parent": "Transmission",
        "path": ["Transmission", "Automatic Trans"],
    }
    general_transmission = {
        "id": "general-information/manual-transmission",
        "name": "Trouble Shooting - Manual Transmission - General Information",
        "parent": "General Information",
        "path": ["General Information", "Trouble Shooting - Manual Transmission - General Information"],
    }
    sections = [hydraulic, anti_lock, parking, general_brakes, oil, engine_control,
                general_engine, automatic, general_transmission]
    assert matching_section_ids("motor yağı kaç litre", sections) == [
        "engine-mechanical/lubrication-system"]
    assert matching_section_ids("engine oil", sections) == [
        "engine-mechanical/lubrication-system"]
    assert matching_section_ids("el freni tutmuyor", sections) == [
        "brakes/parking-brake-system"]
    assert matching_section_ids("brake fluid", sections) == [
        "brakes/mechanical-hydraulic",
        "brakes/anti-lock-brakes",
        "brakes/parking-brake-system",
    ]
    assert matching_section_ids("abs", sections) == ["brakes/anti-lock-brakes"]
    assert matching_section_ids("cvt", sections) == ["transmission/automatic-trans"]
    assert "general-information/manual-transmission" not in matching_section_ids(
        "transmission", sections)
    assert "transmission/automatic-trans" in matching_section_ids("transmission", sections)
    assert "engine" not in section_search_terms(oil["name"], oil["parent"], oil["path"])
    assert "brake" not in section_search_terms(parking["name"], parking["parent"], parking["path"])
    airbag = {
        "id": "restraints/air-bag-srs",
        "name": "Air Bag, SRS",
        "parent": "Restraints",
        "path": ["Restraints", "Air Bag, SRS"],
    }
    hvac_control = {
        "id": "heating-ventilation-a-c-hvac/hvac-control-systems",
        "name": "HVAC Control Systems",
        "parent": "Heating, Ventilation & A/C (HVAC)",
        "path": ["Heating, Ventilation & A/C (HVAC)", "HVAC Control Systems"],
    }
    hvac_general = {
        "id": "heating-ventilation-a-c-hvac/general-servicing",
        "name": "General Servicing",
        "parent": "Heating, Ventilation & A/C (HVAC)",
        "path": ["Heating, Ventilation & A/C (HVAC)", "General Servicing"],
    }
    manual_steering = {
        "id": "steering/manual-steering",
        "name": "Manual Steering",
        "parent": "Steering",
        "path": ["Steering", "Manual Steering"],
    }
    anti_theft = {
        "id": "accessories-equipment/anti-theft-systems",
        "name": "Anti-Theft Systems",
        "parent": "Accessories & Equipment",
        "path": ["Accessories & Equipment", "Anti-Theft Systems"],
    }
    clutch = {
        "id": "transmission/m-t-clutch",
        "name": "M/T Clutch (Service Specifications)",
        "parent": "Transmission",
        "path": ["Transmission", "M/T Clutch (Service Specifications)"],
    }
    phrase_sections = sections + [
        airbag, hvac_control, hvac_general, manual_steering, anti_theft, clutch,
    ]
    assert matching_section_ids("air conditioning", phrase_sections) == [
        "heating-ventilation-a-c-hvac/hvac-control-systems",
        "heating-ventilation-a-c-hvac/general-servicing",
    ]
    assert matching_section_ids("manual transmission", phrase_sections) == [
        "transmission/automatic-trans",
        "transmission/m-t-clutch",
    ]
    assert matching_section_ids("anti-lock", phrase_sections) == ["brakes/anti-lock-brakes"]
    assert matching_section_ids("automatic transmission", phrase_sections) == [
        "transmission/automatic-trans"]


def test_full_tree_page_ids_are_unique_and_ordered():
    html = """
    <ul>
      <li><a href="../pages/9.html">Orphan</a></li>
      <li><a href="../pages/9.html">Orphan again</a></li>
      <li><a href="../pages/4.html">Audio</a></li>
    </ul>
    """
    assert full_tree_page_ids(html) == ["9", "4"]


def test_local_archive_keeps_articles_and_drops_duplicate_text(tmp_path):
    article = tmp_path / "10.html"
    article.write_text(
        "<div class='main'><h1>Torque</h1><p>Tighten the bracket to 25 N*m on this synthetic page.</p></div>",
        encoding="utf-8")
    duplicate = tmp_path / "11.html"
    duplicate.write_text(article.read_text(encoding="utf-8"), encoding="utf-8")
    listing = tmp_path / "12.html"
    listing.write_text("<div class='main'><h1>Index</h1><ul><li><a href='10.html'>Torque</a></li></ul></div>",
                       encoding="utf-8")
    first = parse_archive_file(("10", str(article)))
    second = parse_archive_file(("11", str(duplicate)))
    skipped = parse_archive_file(("12", str(listing)))
    assert first["title"] == "Torque" and "25 N*m" in first["text"]
    kept, empty, duplicates = unique_page_records([first, second, skipped])
    assert [item["page_id"] for item in kept] == ["10"]
    assert empty == 1 and duplicates == 1


def test_path_segments_keep_encoded_slash_inside_the_title():
    assert lemon_path_segments(
        "Heating%2C%20Ventilation%20%26%20A%2FC%20%28HVAC%29/HVAC%20Control%20Systems/"
    ) == ("Heating, Ventilation & A/C (HVAC)", "HVAC Control Systems")
    assert section_id(("Heating, Ventilation & A/C (HVAC)", "HVAC Control Systems")) == (
        "heating-ventilation-a-c-hvac/hvac-control-systems"
    )


def test_entertainment_and_infotainment_stay_separate_roots():
    twin_paths = {path for pair in TWIN_PAIRS for path in pair}
    assert set(SEPARATE_ROOTS).isdisjoint(twin_paths)


def test_fixture_merges_declared_twins_and_keeps_hvac_intact():
    catalog = build_section_catalog(FIXTURE_TREE, source="fixture")
    by_id = {section["id"]: section for section in catalog["sections"]}
    engine = by_id["engine-performance/system"]
    assert engine["page_ids"] == ["1", "2"]
    assert engine["aliases"] == [{
        "name": "Testing & Diagnosis",
        "parent": "Engine Performance",
        "path": ["Engine Performance", "Testing & Diagnosis"],
        "structure_match": False,
    }]
    assert "engine-performance/testing-and-diagnosis" not in by_id
    assert by_id["engine-performance/fuel-delivery"]["page_ids"] == ["3"]
    assert by_id["accessories-equipment/entertainment-systems"]["page_ids"] == ["4"]
    assert by_id["accessories-equipment/infotainment"]["page_ids"] == ["5"]
    hvac = by_id["heating-ventilation-a-c-hvac/hvac-control-systems"]
    assert hvac["parent"] == "Heating, Ventilation & A/C (HVAC)"
    assert hvac["page_ids"] == ["10"]
    assert catalog["unassigned_pages"] == [{"page_id": "9", "title": "Orphan", "path": []}]
    assert catalog["summary"]["section_count"] == 5
    assert catalog["summary"]["alias_count"] == 1


def test_duplicate_page_id_is_rejected():
    html = """
    <ul><li class="li-folder"><a name="Brakes/"></a><ul>
    <li class="li-folder"><a name="Brakes/Anti-Lock%20Brakes/"></a><ul>
      <li><a href="../pages/7.html">ABS</a></li>
    </ul></li>
    <li class="li-folder"><a name="Brakes/Parking%20Brake%20System/"></a><ul>
      <li><a href="../pages/7.html">Park</a></li>
    </ul></li>
    </ul></li></ul>
    """
    with pytest.raises(ValueError, match="7"):
        build_section_catalog(html, source="fixture")


def test_full_tree_catalog_matches_the_committed_layer_two_roots():
    root = Path(__file__).resolve().parents[1]
    html_path = root / FULL_TREE_RELATIVE
    catalog_path = root / CATALOG_RELATIVE
    if not html_path.is_file() or not catalog_path.is_file():
        pytest.skip("local Lemon archive or section catalog is not present")
    fresh = build_section_catalog(html_path.read_text(encoding="utf-8"), require_twin_pairs=True)
    saved = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert saved == fresh
    summary = fresh["summary"]
    assert summary["layer2_folder_count"] == 96
    assert summary["section_count"] == 90
    assert summary["alias_count"] == 6
    assert summary["page_count"] == 34611
    section_ids = {section["id"] for section in fresh["sections"]}
    assert "accessories-equipment/entertainment-systems" in section_ids
    assert "accessories-equipment/infotainment" in section_ids
    assert "engine-performance/testing-and-diagnosis" not in section_ids
    engine_roots = [section for section in fresh["sections"] if section["page_count"] == 11720]
    assert len(engine_roots) == 1
    engine_paths = {
        tuple(engine_roots[0]["path"]),
        tuple(engine_roots[0]["aliases"][0]["path"]),
    }
    assert engine_paths == {
        ("Engine Performance", "System"),
        ("Engine Performance", "Testing & Diagnosis"),
    }
