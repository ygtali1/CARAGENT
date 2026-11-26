"""Load the offline Lemon archive into Neo4j without contacting the website."""

from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import os
import sys

from .ingest import parse_html
from .lemon_sections import FULL_TREE_RELATIVE, full_tree_page_ids, page_section_links
from .models import Manual, Page, Vehicle, stable_id

LOCAL_ARCHIVE = FULL_TREE_RELATIVE.parent.parent


def parse_archive_file(job: tuple[str, str]) -> dict | None:
    """Parse one local Lemon HTML file. Directory listings and short pages return None."""
    page_id, path_text = job
    source = f"pages/{page_id}.html"
    try:
        html = Path(path_text).read_text(encoding="utf-8")
        page, _links = parse_html(html, source)
    except (OSError, ValueError):
        return None
    if page is None:
        return None
    return {"page_id": page_id, "title": page.title, "text": page.text,
            "images": list(page.images), "source": source}


def unique_page_records(records) -> tuple[list[dict], int, int]:
    """Keep the first copy of each normalized text."""
    kept, seen = [], set()
    skipped_empty = duplicates = 0
    for record in records:
        if not record:
            skipped_empty += 1
            continue
        digest = stable_id(record["text"])
        if digest in seen:
            duplicates += 1
            continue
        seen.add(digest)
        kept.append(record)
    return kept, skipped_empty, duplicates


def _archive_jobs(archive: Path) -> tuple[list[tuple[str, str]], dict]:
    tree_path = archive / "pages" / "3.html"
    if not tree_path.is_file():
        raise ValueError(f"Yerel tam ağaç yok: {tree_path}")
    page_ids = full_tree_page_ids(tree_path.read_text(encoding="utf-8"))
    jobs, missing = [], 0
    for page_id in page_ids:
        path = archive / "pages" / f"{page_id}.html"
        if not path.is_file():
            missing += 1
            continue
        jobs.append((page_id, str(path)))
    return jobs, {"linked_pages": len(page_ids), "missing_files": missing}


def read_local_pages(archive: Path, workers: int) -> tuple[list[dict], dict]:
    """Parse the full-tree pages in parallel and drop exact text duplicates."""
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError("İşçi sayısı en az 1 olmalı.")
    jobs, summary = _archive_jobs(archive)
    parsed = []
    total = len(jobs)
    if workers == 1:
        iterator = map(parse_archive_file, jobs)
        for index, record in enumerate(iterator, start=1):
            parsed.append(record)
            if index % 2000 == 0 or index == total:
                print(f"[{index}/{total}] yerel sayfa okundu", file=sys.stderr, flush=True)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for index, record in enumerate(pool.map(parse_archive_file, jobs, chunksize=32), start=1):
                parsed.append(record)
                if index % 2000 == 0 or index == total:
                    print(f"[{index}/{total}] yerel sayfa okundu", file=sys.stderr, flush=True)
    kept, skipped_empty, duplicates = unique_page_records(parsed)
    summary.update({"read_files": total, "skipped_empty": skipped_empty,
                    "duplicate_texts": duplicates, "manuals": len(kept), "workers": workers})
    return kept, summary


def records_to_manuals(records) -> list[Manual]:
    vehicle = Vehicle("Corolla LE", 2024, "Lemon dataset (market unspecified)")
    manuals = []
    for record in records:
        title = record["title"] or f"Lemon page {record['page_id']}"
        manuals.append(Manual(
            record["page_id"], title, vehicle, "en", record["source"],
            (Page(1, record["text"], title, record["source"], tuple(record["images"])),),
        ))
    return manuals


def default_workers() -> int:
    return max(1, os.cpu_count() or 1)


def load_local_archive(store, archive: Path, *, workers: int, chunking, batch_size: int) -> dict:
    """Replace the CARAGENT graph with the local Repair and Diagnosis archive."""
    store.verify()
    print("Yerel Lemon arşivi okunuyor...", file=sys.stderr, flush=True)
    records, read_summary = read_local_pages(archive, workers)
    manuals = records_to_manuals(records)
    print(f"{len(manuals)} makale hazır. Mevcut graf siliniyor...", file=sys.stderr, flush=True)
    reset_report = store.reset()

    def show_progress(done, total):
        print(f"[{done}/{total}] Neo4j", file=sys.stderr, flush=True)

    ingest_report = store.ingest_many(manuals, chunking, batch_size=batch_size, progress=show_progress)
    tree_path = archive / "pages" / "3.html"
    print("Bölüm bağları yazılıyor...", file=sys.stderr, flush=True)
    payload = page_section_links(tree_path.read_text(encoding="utf-8"))
    link_report = store.link_sections(payload["sections"], payload["links"])
    return {"archive": str(archive), **read_summary, **reset_report, **ingest_report,
            "sections": link_report, "stats": store.stats()}
