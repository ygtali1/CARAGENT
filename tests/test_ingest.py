import json
from pathlib import Path

import pytest
from pypdf import PdfWriter

from caragent.cli import main
from caragent.ingest import (LEMON_MARKET, canonical_url, ingest_lemon_folder,
                             lemon_url_from_breadcrumb, parse_html, parse_offline_page,
                             read_manifest)
from caragent.models import (Manual, Page, Vehicle, chunks_for_manual, components,
                             resolve_chunking, split_text)
from caragent.tuning import compare_chunking


def test_html_tables_keep_values_and_ignore_navigation():
    html = '''<div class="header">Navigation noise</div><div class="main"><h1>Oil inspection</h1>
    <button>Expand All</button><table><tr><td>Label</td><td>Test value</td></tr>
    <tr><td>Engine oil</td><td>Refer to the correct vehicle manual</td></tr></table>
    <p>This is a synthetic extraction fixture.</p><img src="diagram.png"></div>'''
    page, _ = parse_html(html, "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/test/")
    assert "Label | Test value" in page.text
    assert "Navigation noise" not in page.text and "Expand All" not in page.text
    assert page.images[0].endswith("/test/diagram.png")


def test_html_table_rowspan_label_is_repeated_on_every_covered_row():
    html = '''<div class="main"><h1>Torque Specifications</h1><table>
    <thead><tr><th>Description</th><th colspan="2">Part Tightened</th><th>N*m</th></tr></thead>
    <tr><td rowspan="3">AIR CONDITIONING UNIT</td><td colspan="2">Bracket x Body</td><td>25 N*m</td></tr>
    <tr><td colspan="2">Earth wire</td><td>8.5 N*m</td></tr>
    <tr><td colspan="2">Relay block holder</td><td>8.0 N*m</td></tr>
    <tr><td>COMPRESSOR</td><td colspan="2">Compressor x Engine</td><td>25 N*m</td></tr>
    </table></div>'''
    page, _ = parse_html(html, "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/torque/")
    assert page.text.splitlines() == [
        "Description | Part Tightened | N*m",
        "AIR CONDITIONING UNIT | Bracket x Body | 25 N*m",
        "AIR CONDITIONING UNIT | Earth wire | 8.5 N*m",
        "AIR CONDITIONING UNIT | Relay block holder | 8.0 N*m",
        "COMPRESSOR | Compressor x Engine | 25 N*m",
    ]


def test_directory_is_not_a_manual():
    page, links = parse_html('<div class="main"><h1>Index</h1><ul><li><a href="Oil/">Oil</a></li></ul></div>',
                             "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/")
    assert page is None and links[0].endswith("/Oil/")


def test_canonical_url_keeps_encoded_slash_inside_segment():
    root = "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/"
    url = root + "Heating%2C%20Ventilation%20%26%20A%2FC%20%28HVAC%29/Service%20%5B06%2F2018%5D/"
    assert canonical_url(url) == url
    assert canonical_url(root + "A/./B//C/../D/") == root + "A/B/D/"
    assert canonical_url(root + "Repair%20and%20Diagnosis/") == root + "Repair%20and%20Diagnosis/"


def _offline_page(crumbs: list[str], main: str) -> str:
    links = " &gt;&gt; ".join(f'<a class="breadcrumb-part" href="../404.html">{c}</a>'
                              for c in ["Home", "Toyota", "2024", "Corolla LE", *crumbs])
    return (f'<html><body><div class="theme-colors header"><div class="branding">LEMON</div>{links}'
            f'</div><div class="main">{main}</div><div class="footer">About</div></body></html>')


def _write_offline_folder(folder: Path) -> None:
    (folder / "pages").mkdir(parents=True)
    (folder / "index.html").write_text(
        '<div class="main"><h1>Toyota: 2024: Corolla LE</h1><ul><li>x</ul></div>', encoding="utf-8")
    article = ("<h1>Torque Specifications [11/2022 - ]</h1><table>"
               "<tr><th>Part</th><th>Torque</th></tr><tr><td>Drain plug</td><td>40 N*m</td></tr>"
               "</table><p>Tighten the bolts in the order shown.</p><img src='../images/a.png'>")
    pages = {
        "1": _offline_page([], '<h1>Toyota: 2024: Corolla LE</h1><ul><li><a href="2.html">R</a></ul>'),
        "2": _offline_page(["Repair and Diagnosis", "HVAC", "Torque Specifications [11/2022 - ]"],
                           article),
        "3": _offline_page(["Repair and Diagnosis (Single Page)", "HVAC",
                            "Torque Specifications [11/2022 - ]"], article),
        "10": _offline_page(["Labor Times", "Other Variant", "Brake: Remove & Replace"],
                            '<h1>Brake: Remove &amp; Replace</h1><div class="other-warning '
                            'other-variant"><b>WARNING:</b> This page is about the Corolla Hybrid '
                            'LE.</div><table><tr><td>1.4</td><td>0.8</td></tr></table>'),
    }
    for name, html in pages.items():
        (folder / "pages" / f"{name}.html").write_text(html, encoding="utf-8")


def test_offline_breadcrumb_rebuilds_online_lemon_url():
    html = _offline_page(["Repair and Diagnosis", "Heating, Ventilation & A/C (HVAC)",
                          "Service Data [06/2020 - ]"],
                         "<h1>Service Data [06/2020 - ]</h1><p>Refrigerant charge volume: 420 +/- 30 g for the vehicle.</p>")
    page, breadcrumb, other_variant = parse_offline_page(html, "pages/9.html")
    url = lemon_url_from_breadcrumb(breadcrumb, Vehicle("Corolla LE", 2024, LEMON_MARKET))
    assert url == ("https://lemon-manuals.la/Toyota/2024/Corolla%20LE/Repair%20and%20Diagnosis/"
                   "Heating%2C%20Ventilation%20%26%20A%2FC%20%28HVAC%29/"
                   "Service%20Data%20%5B06%2F2020%20-%20%5D/")
    assert page.title == "Service Data [06/2020 - ]" and "LEMON" not in page.text
    assert other_variant is False
    with pytest.raises(ValueError):
        lemon_url_from_breadcrumb(breadcrumb, Vehicle("Camry", 2024, LEMON_MARKET))


def _read_all_manifests(report) -> list[Manual]:
    manuals = []
    for manifest_path in report["manifests"].values():
        manuals.extend(read_manifest(Path(manifest_path)))
    return manuals


def test_local_folder_ingest_skips_duplicates_and_other_variants_then_chunks(tmp_path):
    folder, output = tmp_path / "2024 Toyota Corolla LE", tmp_path / "local.json"
    _write_offline_folder(folder)
    report = ingest_lemon_folder(folder, output, workers=1)
    assert (report["articles"], report["single_page_export_skipped"],
            report["other_variant_skipped"], report["no_text"], report["errors"]) == (1, 1, 1, 1, 0)
    assert report["complete"] is True
    assert set(report["manifests"]) == {"other"}
    manuals = _read_all_manifests(report)
    manual = manuals[0]
    assert manual.key == ("https://lemon-manuals.la/Toyota/2024/Corolla%20LE/Repair%20and%20Diagnosis/"
                          "HVAC/Torque%20Specifications%20%5B11%2F2022%20-%20%5D/")
    assert manual.vehicle == Vehicle("Corolla LE", 2024, LEMON_MARKET)
    assert manual.pages[0].images == ("images/a.png",)
    assert "Drain plug | 40 N*m" in manual.pages[0].text
    chunks = chunks_for_manual(manual, resolve_chunking("character"))
    assert chunks and chunks[0].source == manual.key
    included = ingest_lemon_folder(folder, output, workers=1, include_other_variants=True)
    assert included["articles"] == 2 and included["other_variant_skipped"] == 0
    assert set(included["manifests"]) == {"other", "brakes"}
    other = next(m for m in read_manifest(Path(included["manifests"]["brakes"]))
                 if m.title.startswith("Brake"))
    assert "Corolla Hybrid" in other.pages[0].text


def test_local_folder_ingest_limit_counts_articles_and_cli_has_no_url_crawl(tmp_path):
    folder, output = tmp_path / "2024 Toyota Corolla LE", tmp_path / "local.json"
    _write_offline_folder(folder)
    (folder / "pages" / "11.html").write_text(_offline_page(
        ["Repair and Diagnosis", "Brakes", "Brake Pad Inspection"],
        "<h1>Brake Pad Inspection</h1><p>Measure the brake pad thickness at several points.</p>"),
        encoding="utf-8")
    report = ingest_lemon_folder(folder, output, workers=1, limit=1)
    assert report["articles"] == 1 and report["complete"] is False
    assert main(["ingest-local", str(folder), "--output", str(output), "--workers", "1"]) == 0
    assert len(read_manifest(output.with_name("local-other.json"))) == 1
    assert len(read_manifest(output.with_name("local-brakes.json"))) == 1
    with pytest.raises(SystemExit):
        main(["crawl"])


def test_local_folder_ingest_requires_extracted_index(tmp_path):
    with pytest.raises(ValueError, match="index.html"):
        ingest_lemon_folder(tmp_path, tmp_path / "out.json", workers=1)


def test_chunking_covers_text_without_crossing_pages():
    text = " ".join(f"token{i}" for i in range(1000))
    chunks = split_text(text, 300, 50)
    assert all(len(c) <= 300 for c in chunks)
    assert chunks[0].startswith("token0") and chunks[-1].endswith("token999")
    assert all(f"token{i}" in " ".join(chunks) for i in range(1000))
    with pytest.raises(ValueError):
        split_text(text, 300, 300)


def test_character_token_and_paragraph_chunking_have_valid_overlap():
    token_text = " ".join(f"word{i}" for i in range(80))
    token_chunks = split_text(token_text, 20, 5, "token")
    assert len(token_chunks) > 3
    assert token_chunks[0].split()[-5:] == token_chunks[1].split()[:5]
    paragraph_text = "\n".join(f"Paragraph {i}" for i in range(8))
    paragraph_chunks = split_text(paragraph_text, 3, 1, "paragraph")
    assert len(paragraph_chunks) == 4
    assert paragraph_chunks[0].splitlines()[-1] == paragraph_chunks[1].splitlines()[0]
    assert resolve_chunking("token").size == 250
    with pytest.raises(ValueError, match="Chunklama"):
        resolve_chunking("sentence")


def test_chunk_benchmark_compares_three_profiles_with_retrieval_proxy():
    manuals = read_manifest(Path("data/examples/manifest.json"))
    report = compare_chunking(manuals, [{"query": "engine oil", "expected_phrase": "engine oil"}])
    assert {row["profile"]["strategy"] for row in report["profiles"]} == {
        "character", "token", "paragraph"
    }
    assert all(row["recall_at_5"] == 1.0 for row in report["profiles"])


def test_chunk_benchmark_handles_small_medium_and_large_manuals():
    sentence = "Engine oil level inspection and tire pressure procedure.\nBattery precautions.\n"
    manuals = [Manual(name, name, Vehicle(name, 2024, "Synthetic"), "en", "",
                      (Page(1, sentence * multiplier),))
               for name, multiplier in (("small", 5), ("medium", 50), ("large", 500))]
    cases = [{"query": "engine oil level", "expected_phrase": "engine oil", "manual_key": name}
             for name in ("small", "medium", "large")]
    report = compare_chunking(manuals, cases)
    assert all(row["chunks"] >= 3 for row in report["profiles"])
    assert all(row["recall_at_5"] == 1.0 and row["mrr_at_5"] == 1.0
               for row in report["profiles"])


def test_vehicle_metadata_and_stable_identity():
    with pytest.raises(ValueError):
        Vehicle("Civic", 2024, "US", "Honda")
    assert Vehicle("Corolla LE", 2024, "US").id != Vehicle("Corolla LE", 2023, "US").id
    assert Vehicle("Corolla LE", 2024, "US").id != Vehicle("Corolla LE", 2024, "TR").id
    assert components("oilskin motorbike") == []
    assert "engine_oil" in components("Check engine oil")


def test_manifest_rejects_duplicate_pages_before_graph_write(tmp_path):
    example = json.loads(Path("data/examples/manifest.json").read_text(encoding="utf-8"))
    example["manuals"][0]["pages"][1]["number"] = 1
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(example), encoding="utf-8")
    with pytest.raises(ValueError, match="benzersiz"):
        read_manifest(path)


def test_image_only_pdf_requires_ocr(tmp_path):
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(tmp_path / "scan.pdf")
    example = json.loads(Path("data/examples/manifest.json").read_text(encoding="utf-8"))
    item = example["manuals"][0]
    del item["pages"]
    item["file"] = "scan.pdf"
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(example), encoding="utf-8")
    with pytest.raises(ValueError):
        read_manifest(path)
