"""Write layer-2 Lemon subgraph roots and the page-to-root mapping.

Run from the repository root:

    python scripts/extract_lemon_section_roots.py
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from caragent.lemon_sections import (
    CATALOG_RELATIVE, FULL_TREE_RELATIVE, build_section_catalog, write_section_catalog,
)


def main() -> None:
    html_path = ROOT / FULL_TREE_RELATIVE
    if not html_path.is_file():
        raise SystemExit(f"Tam ağaç yok: {html_path}")
    catalog = build_section_catalog(
        html_path.read_text(encoding="utf-8"), require_twin_pairs=True,
    )
    output = ROOT / CATALOG_RELATIVE
    write_section_catalog(catalog, output)
    summary = catalog["summary"]
    print(
        f"{summary['section_count']} bölüm, {summary['alias_count']} alias, "
        f"{summary['assigned_page_count']} sayfa -> {output.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
