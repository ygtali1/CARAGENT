"""Read Toyota manifests, PDFs and extracted Lemon folders from local files only."""
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urljoin, urlsplit, unquote, quote, urlunsplit
import json
import time

from bs4 import BeautifulSoup
from pypdf import PdfReader

from .config import ROOT
from .models import Manual, Page, Vehicle, components, normalize

DEFAULT_LEMON_FOLDER = ROOT / "data" / "2024 Toyota Corolla LE"
LEMON_MARKET = "Lemon dataset (market unspecified)"
# Lemon ships every article twice; this top-level section is the duplicate copy.
SINGLE_PAGE_EXPORT = "Repair and Diagnosis (Single Page)"
# Offline breadcrumbs start with Home > Make > Year > Model; later parts are the online path.
_BREADCRUMB_VEHICLE_PARTS = 4

# Most manuals sit under "Repair and Diagnosis > <system>"; everything else (Labor Times,
# Specifications, ...) uses its own top-level name as the category. Grouping keeps the output
# manageable (a handful of files instead of one per Lemon category) while brake content always
# gets its own file regardless of which category or top-level section it was filed under.
CATEGORY_GROUPS = {
    "Brakes": "brakes",
    "Engine Performance": "powertrain",
    "Engine Mechanical": "powertrain",
    "Transmission": "powertrain",
    "Drivelines & Axles": "powertrain",
    "Hybrid/Electric Powertrain": "powertrain",
    "Body & Frame": "chassis_body",
    "Suspension": "chassis_body",
    "Steering": "chassis_body",
    "Restraints": "chassis_body",
    "Accessories & Equipment": "electrical_comfort",
    "Electrical": "electrical_comfort",
    "Heating, Ventilation & A/C (HVAC)": "electrical_comfort",
    "General Information": "general",
    "Maintenance": "general",
    "Quick Lookups": "general",
}


def category_group(section_parts: list[str], title: str) -> str:
    """Pick the split-manifest file for an article from its breadcrumb category and title."""
    top = section_parts[0] if section_parts else ""
    category = (section_parts[1] if top == "Repair and Diagnosis" and len(section_parts) > 1
                else top)
    if "brake" in components(f"{category} {title}"):
        return "brakes"
    return CATEGORY_GROUPS.get(category, "other")


def canonical_url(url: str) -> str:
    p = urlsplit(url)
    # Normalize segment by segment: Lemon titles such as "A/C" are encoded as %2F and must
    # stay inside their segment instead of becoming an extra directory level.
    segments = []
    for raw in p.path.split("/"):
        segment = unquote(raw)
        if segment in {"", "."}:
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segments.append(quote(segment, safe=""))
    path = "/" + "/".join(segments)
    if segments and p.path.endswith("/"):
        path += "/"
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, "", ""))


def _span(cell, name: str) -> int:
    try:
        return max(1, int(cell.get(name, 1)))
    except ValueError:
        return 1


def _table_rows(table) -> list[list[str]]:
    """Repeat rowspan cells on every covered row so each flattened row is self-contained."""
    rows, pending = [], {}
    for row in table.find_all("tr"):
        cells, column = [], 0
        for cell in row.find_all(["th", "td"], recursive=False):
            while column in pending:
                text, width, remaining = pending[column]
                cells.append(text)
                pending[column] = (text, width, remaining - 1)
                column += width
            text, width = cell.get_text(" ", strip=True), _span(cell, "colspan")
            cells.append(text)
            if _span(cell, "rowspan") > 1:
                pending[column] = (text, width, _span(cell, "rowspan") - 1)
            column += width
        while column in pending:
            text, width, remaining = pending[column]
            cells.append(text)
            pending[column] = (text, width, remaining - 1)
            column += width
        pending = {key: value for key, value in pending.items() if value[2] > 0}
        rows.append(cells)
    return rows


def parse_html(html: str, url: str) -> tuple[Page | None, list[str]]:
    return _parse_main(BeautifulSoup(html, "html.parser"), url)


def _parse_main(soup, url: str) -> tuple[Page | None, list[str]]:
    body = soup.select_one(".main") or soup.select_one("main") or soup.select_one("article")
    if body is None:
        raise ValueError("Kılavuz içerik alanı bulunamadı: " + url)
    title_node = body.find("h1")
    title = title_node.get_text(" ", strip=True) if title_node else "Toyota manual"
    links = list(dict.fromkeys(canonical_url(urljoin(url, a["href"]))
                              for a in body.select("a[href]") if a["href"] and not a["href"].startswith("#")))
    images = tuple(dict.fromkeys(urljoin(url, img["src"]) for img in body.select("img[src]")))
    for tag in body.select("script, style, button, nav"):
        tag.decompose()
    # Flatten tables by row; preserve the association between labels and values.
    for table in body.find_all("table"):
        rows = [" | ".join(cells) for cells in _table_rows(table)]
        table.replace_with("\n" + "\n".join(r for r in rows if r) + "\n")
    # Lemon directory pages contain a list of links, whereas articles have divs/tables.
    directory = body.find("ul", recursive=False) is not None
    if directory:
        return None, links
    if title_node:
        title_node.decompose()
    text = normalize(body.get_text("\n", strip=True))
    if len(text) < 40:
        return None, links
    return Page(1, text, title, url, images), links


def read_manifest(path: Path) -> list[Manual]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("manuals"), list):
        raise ValueError("Manifest schema_version=1 ve manuals listesi içermeli.")
    manuals = []
    for item in data["manuals"]:
        vehicle = Vehicle(**item["vehicle"])
        pages = []
        if "pages" in item:
            for p in item["pages"]:
                pages.append(Page(int(p["number"]), normalize(p["text"]), p.get("title", ""),
                                  p.get("url", ""), tuple(p.get("images", []))))
        else:
            file = (path.parent / item["file"]).resolve()
            if file.suffix.lower() == ".pdf":
                reader = PdfReader(file)
                for number, p in enumerate(reader.pages, 1):
                    text = normalize(p.extract_text() or "")
                    if text:
                        pages.append(Page(number, text, item["title"], item.get("source", "")))
            elif file.suffix.lower() in {".txt", ".md"}:
                for number, text in enumerate(file.read_text(encoding="utf-8").split("\f"), 1):
                    if normalize(text):
                        pages.append(Page(number, normalize(text), item["title"], item.get("source", "")))
            elif file.suffix.lower() in {".html", ".htm"}:
                page, _ = parse_html(file.read_text(encoding="utf-8"), item.get("source", ""))
                if page:
                    pages.append(page)
            else:
                raise ValueError("Desteklenmeyen dosya türü: " + file.suffix)
        if not pages or any(p.number < 1 for p in pages) or len({p.number for p in pages}) != len(pages):
            raise ValueError("Metin içeren, benzersiz pozitif sayfa numaraları gerekli: " + item["key"])
        if not any(p.text.strip() for p in pages):
            raise ValueError("Metin bulunamadı; taranmış PDF için önce OCR uygulayın.")
        manuals.append(Manual(item["key"], item["title"], vehicle, item.get("language", "en"),
                              item.get("source", ""), tuple(sorted(pages, key=lambda p: p.number))))
    if len({m.id for m in manuals}) != len(manuals):
        raise ValueError("Aynı araçta aynı kılavuz key değeri tekrar edemez.")
    return manuals


def parse_offline_page(html: str, relative_path: str) -> tuple[Page | None, list[str], bool]:
    """Parse a page of an extracted Lemon .zip: (page, breadcrumb names, other-variant flag)."""
    soup = BeautifulSoup(html, "html.parser")
    breadcrumb = [a.get_text(" ", strip=True) for a in soup.select(".header a.breadcrumb-part")]
    other_variant = soup.select_one(".main .other-variant") is not None
    page, _ = _parse_main(soup, relative_path)
    return page, breadcrumb, other_variant


def lemon_url_from_breadcrumb(breadcrumb: list[str], vehicle: Vehicle) -> str:
    """Rebuild the online Lemon URL so offline and crawled manuals share keys and links."""
    expected = [vehicle.make, str(vehicle.year), vehicle.model]
    if breadcrumb[1:_BREADCRUMB_VEHICLE_PARTS] != expected:
        raise ValueError(f"Breadcrumb araç bilgisi uyuşmuyor: {' > '.join(breadcrumb)}")
    sections = breadcrumb[_BREADCRUMB_VEHICLE_PARTS:]
    if not sections:
        raise ValueError("Breadcrumb bölüm içermiyor.")
    return canonical_url(lemon_root(vehicle)
                         + "".join(quote(part, safe="") + "/" for part in sections))


def lemon_root(vehicle: Vehicle) -> str:
    return canonical_url(f"https://lemon-manuals.la/{quote(vehicle.make)}/{vehicle.year}/"
                         f"{quote(vehicle.model)}/")


def _parse_offline_file(args: tuple[str, str]) -> tuple[str, str, dict | None, list[str], str | None]:
    folder, relative_path = args
    try:
        html = (Path(folder) / relative_path).read_text(encoding="utf-8")
        page, breadcrumb, other_variant = parse_offline_page(html, relative_path)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return relative_path, "error", None, [], str(exc)
    if page is None:
        return relative_path, "no_text", None, breadcrumb, None
    return (relative_path, "other_variant" if other_variant else "article",
            asdict(page), breadcrumb, None)


def _page_sort_key(path: Path):
    return (0, int(path.stem), "") if path.stem.isdigit() else (1, 0, path.stem)


def lemon_folder_vehicle(folder: Path) -> Vehicle:
    index = folder / "index.html"
    if not index.is_file():
        raise ValueError(f"index.html bulunamadı; .zip tamamen çıkarılmış olmalı: {folder}")
    h1 = BeautifulSoup(index.read_text(encoding="utf-8"), "html.parser").select_one(".main h1")
    parts = [part.strip() for part in h1.get_text(strip=True).split(":")] if h1 else []
    if len(parts) != 3 or not parts[1].isdigit():
        raise ValueError("index.html başlığı 'Marka: Yıl: Model' biçiminde olmalı.")
    return Vehicle(parts[2], int(parts[1]), LEMON_MARKET, parts[0])


def ingest_lemon_folder(folder: Path, output: Path | None = None, *,
                        include_other_variants=False, workers: int | None = None,
                        limit=0) -> dict:
    """Convert an extracted Lemon offline manual into a schema_version=1 manifest."""
    started = time.monotonic()
    folder = Path(folder).resolve()
    vehicle = lemon_folder_vehicle(folder)
    if limit < 0 or (workers is not None and not 1 <= workers <= 61):
        raise ValueError("limit negatif olamaz; workers 1–61 olmalı.")
    files = sorted((folder / "pages").glob("*.html"), key=_page_sort_key)
    if not files:
        raise ValueError(f"pages/*.html bulunamadı: {folder}")
    jobs = [(str(folder), path.relative_to(folder).as_posix()) for path in files]
    output = output or ROOT / "data" / "processed" / (
        f"{vehicle.make}-{vehicle.model}-{vehicle.year}-local".casefold().replace(" ", "-") + ".json")
    output.parent.mkdir(parents=True, exist_ok=True)

    manuals, errors, by_key, groups = [], [], {}, {}
    counts = {"articles": 0, "no_text": 0, "other_variant_skipped": 0,
              "single_page_export_skipped": 0, "duplicate_skipped": 0, "key_collisions": 0,
              "errors": 0}
    executor, done = None, 0
    if workers == 1:
        results = map(_parse_offline_file, jobs)
    else:
        executor = ProcessPoolExecutor(max_workers=workers)
        results = executor.map(_parse_offline_file, jobs, chunksize=64)
    try:
        for done, (relative_path, status, page, breadcrumb, error) in enumerate(results, 1):
            if done % 5000 == 0:
                print(f"[{done}/{len(jobs)}] {len(manuals)} makale", flush=True)
            if status == "error":
                errors.append({"file": relative_path, "error": error})
                continue
            if status == "no_text":
                counts["no_text"] += 1
                continue
            if status == "other_variant" and not include_other_variants:
                counts["other_variant_skipped"] += 1
                continue
            try:
                url = lemon_url_from_breadcrumb(breadcrumb, vehicle)
            except ValueError as exc:
                errors.append({"file": relative_path, "error": str(exc)})
                continue
            if breadcrumb[_BREADCRUMB_VEHICLE_PARTS] == SINGLE_PAGE_EXPORT:
                counts["single_page_export_skipped"] += 1
                continue
            key = url
            if key in by_key:
                if by_key[key] == page["text"]:
                    counts["duplicate_skipped"] += 1
                    continue
                # Same breadcrumb path but different content: keep both, traceable to the file.
                counts["key_collisions"] += 1
                key = f"{url}#{relative_path}"
            by_key[key] = page["text"]
            page = {**page, "url": url}
            section_parts = breadcrumb[_BREADCRUMB_VEHICLE_PARTS:-1]
            manual = {"key": key, "title": page["title"], "vehicle": asdict(vehicle),
                     "language": "en", "source": url,
                     "section": " > ".join(section_parts),
                     "local_file": relative_path,
                     "other_variant": status == "other_variant",
                     "pages": [page]}
            manuals.append(manual)
            groups.setdefault(category_group(section_parts, page["title"]), []).append(manual)
            if limit and len(manuals) >= limit:
                break
    finally:
        if executor:
            executor.shutdown(wait=True, cancel_futures=True)
    counts["articles"] = len(manuals)
    counts["errors"] = len(errors)
    if not manuals:
        raise ValueError("Klasörde metin içeren makale bulunamadı.")
    manifests, group_counts = {}, {}
    for group in sorted(groups):
        group_manuals = groups[group]
        group_path = output.with_name(f"{output.stem}-{group}{output.suffix}")
        payload = {"schema_version": 1,
                   "local_import": {"folder": str(folder), "group": group,
                                    "articles": len(group_manuals)},
                   "manuals": group_manuals}
        group_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        manifests[group] = str(group_path)
        group_counts[group] = len(group_manuals)
    report = {"folder": str(folder), "vehicle": asdict(vehicle), "files": done,
              **counts, "complete": done == len(jobs) and not errors,
              "elapsed_seconds": round(time.monotonic() - started, 3),
              "settings": {"include_other_variants": include_other_variants,
                           "workers": workers, "limit": limit},
              "errors_sample": errors[:50], "manifests": manifests, "groups": group_counts}
    output.with_name(output.stem + "-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
