"""Repair and Diagnosis subgraph roots from the Lemon full tree.

Layer 2 (the folder under a top section such as Brakes / Mechanical - Hydraulic)
is the subgraph root. Layer 1 is only sixteen buckets, and Engine Performance
alone holds 12364 pages. Layer 3 is mostly procedure folders and DTC page slices.
"""

from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
import json
import re


FULL_TREE_RELATIVE = (
    Path("data/external/lemon-corolla-2024") / "2024 Toyota Corolla LE" / "pages" / "3.html"
)
CATALOG_RELATIVE = Path("data/lemon-section-roots.json")

# Equal-size mirrors with no shared page ids. The path that appears first in the
# full tree stays canonical; the other is an alias. Entertainment Systems and
# Infotainment are related but different sizes, so they are not in this list.
TWIN_PAIRS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("Engine Performance", "System"), ("Engine Performance", "Testing & Diagnosis")),
    (("Accessories & Equipment", "Anti-Theft Systems"), ("Body & Frame", "Door Locks")),
    (
        ("Accessories & Equipment", "Collision/Avoidance"),
        ("Accessories & Equipment", "Drivers Assistance Systems - ADAS"),
    ),
    (("Steering", "Manual Steering"), ("Steering", "Power Steering")),
    (("Restraints", "Seat Belts"), ("Restraints", "Restraints Control Systems")),
    (("Brakes", "Anti-Lock Brakes"), ("Brakes", "Traction Control")),
)

# Tuple order above is not canonical order. The alias is the folder that appears
# later in the full tree; these targets are the folders that stay as roots.
CANONICAL_SECTION_OF: dict[tuple[str, str], tuple[str, str]] = {
    ("Engine Performance", "Testing & Diagnosis"): ("Engine Performance", "System"),
    ("Body & Frame", "Door Locks"): ("Accessories & Equipment", "Anti-Theft Systems"),
    ("Accessories & Equipment", "Drivers Assistance Systems - ADAS"): (
        "Accessories & Equipment",
        "Collision/Avoidance",
    ),
    ("Steering", "Power Steering"): ("Steering", "Manual Steering"),
    ("Restraints", "Seat Belts"): ("Restraints", "Restraints Control Systems"),
    ("Brakes", "Traction Control"): ("Brakes", "Anti-Lock Brakes"),
}

REPAIR_AND_DIAGNOSIS = "Repair and Diagnosis"
ABOVE_LAYER2_SECTION_ID = "_above-layer-2"

SEPARATE_ROOTS: tuple[tuple[str, ...], ...] = (
    ("Accessories & Equipment", "Entertainment Systems"),
    ("Accessories & Equipment", "Infotainment"),
)

# Words that appear in many folder titles and would select almost the whole tree.
SECTION_TERM_STOPWORDS = frozenset({
    "and", "the", "for", "with", "system", "systems", "information", "general",
    "equipment", "accessories", "service", "control", "diagnosis", "testing",
})

# Extra words that are not already in the English folder title.
PARENT_ALIASES: dict[str, tuple[str, ...]] = {
    "Brakes": ("brake", "brakes", "fren"),
    "Steering": ("steering", "direksiyon"),
    "Suspension": ("suspension", "süspansiyon", "suspansiyon"),
    "Transmission": ("transmission", "transaxle", "şanzıman", "sanziman", "manual transmission"),
    "Engine Mechanical": ("engine", "motor"),
    "Engine Performance": ("engine", "motor"),
    "Electrical": ("electrical", "elektrik"),
    "Restraints": ("airbag", "srs", "restraint", "hava yastığı", "hava yastigi"),
    "Heating, Ventilation & A/C (HVAC)": ("hvac", "a/c", "klima", "air conditioning"),
    "Hybrid/Electric Powertrain": ("hybrid", "hibrit"),
    "Maintenance": ("maintenance", "bakım", "bakim"),
    "Body & Frame": ("body", "gövde", "govde"),
    "Drivelines & Axles": ("axle", "driveline", "şaft", "saft"),
}

NAME_ALIASES: dict[tuple[str, ...], tuple[str, ...]] = {
    ("Engine Mechanical", "Lubrication System"): ("oil", "yağ", "yag", "lubrication"),
    ("Engine Mechanical", "Cooling System (Mechanical)"): ("coolant", "soğutma", "sogutma", "antifreeze"),
    ("Engine Mechanical", "Cooling Fan"): ("coolant", "soğutma", "sogutma", "fan"),
    ("Engine Mechanical", "Fuel System"): ("fuel", "yakıt", "yakit"),
    ("Engine Performance", "Fuel Delivery"): ("fuel", "yakıt", "yakit"),
    ("Electrical", "Charging Systems"): ("battery", "akü", "aku", "alternator", "şarj", "sarj"),
    ("Suspension", "Wheels & Tire System"): ("tire", "tyre", "wheel", "lastik", "tpms"),
    ("Accessories & Equipment", "Anti-Theft Systems"): ("key", "immobilizer", "keyless", "anahtar"),
    ("Accessories & Equipment", "Collision/Avoidance"): (
        "radar", "camera", "cruise", "lane", "pre-collision", "adas",
    ),
    ("Accessories & Equipment", "Cruise Control Systems"): ("cruise", "hız sabitleme", "hiz sabitleme"),
    ("Accessories & Equipment", "Entertainment Systems"): (
        "audio", "bluetooth", "carplay", "android auto", "screen", "ekran",
    ),
    ("Accessories & Equipment", "Infotainment"): (
        "audio", "bluetooth", "carplay", "android auto", "screen", "ekran",
    ),
    ("Heating, Ventilation & A/C (HVAC)", "HVAC Control Systems"): (
        "hvac", "klima", "a/c", "air conditioning",
    ),
    ("Brakes", "Anti-Lock Brakes"): ("abs", "anti-lock", "antilock"),
    ("Brakes", "Mechanical - Hydraulic"): ("hidrolik", "hidroliği", "hidrolik fren"),
    ("Brakes", "Parking Brake System"): ("parking brake", "el freni"),
    ("Transmission", "Automatic Trans"): ("cvt", "automatic"),
    ("Restraints", "Air Bag, SRS"): ("airbag", "hava yastığı", "hava yastigi"),
}

_PAGE_HREF = re.compile(r"(?:^|/)pages/(\d+)\.html$")
_SLUG_GAP = re.compile(r"[^a-z0-9]+")


def full_tree_page_ids(html: str) -> list[str]:
    """Return each linked page id once, in full-tree order."""
    if not isinstance(html, str) or not html.strip():
        raise ValueError("Lemon tam ağaç HTML'i boş olamaz.")
    parser = _FullTreeParser()
    parser.feed(html)
    parser.close()
    seen: set[str] = set()
    ordered: list[str] = []
    for page_id, _ancestors in parser.placements:
        if page_id in seen:
            continue
        seen.add(page_id)
        ordered.append(page_id)
    return ordered


def lemon_path_segments(raw_name: str) -> tuple[str, ...]:
    """Split a folder anchor on `/`, then decode each segment.

    Titles such as ``A/C`` are stored as ``%2F``. Decoding the whole path first
    would turn that slash into another hierarchy level.
    """
    if not isinstance(raw_name, str):
        raise TypeError("Klasör yolu string olmalı.")
    return tuple(unquote(segment) for segment in raw_name.strip("/").split("/") if segment)


_SECTION_TOKEN = re.compile(r"[0-9a-zA-ZÀ-ÿğüşöçıİĞÜŞÖÇ]+(?:/[0-9a-zA-Z]+)?")


def section_id(path: tuple[str, ...]) -> str:
    """Stable slug for a layer-2 path. Parents keep colliding leaf names apart."""
    if len(path) != 2 or not all(isinstance(segment, str) and segment for segment in path):
        raise ValueError("Bölüm yolu tam olarak iki dolu segment olmalı.")
    parts = []
    for segment in path:
        slug = _SLUG_GAP.sub("-", segment.casefold()).strip("-")
        if not slug:
            raise ValueError(f"Bölüm adı slug üretmedi: {segment}")
        parts.append(slug)
    return "/".join(parts)


def article_section_path(url: str) -> tuple[str, str] | None:
    """Return the canonical layer-2 folder for a Lemon article URL.

    The two folders under Repair and Diagnosis are the section. A twin folder
    uses the canonical root instead of its own name. Other manual trees keep a
    separate pair so they do not overwrite a repair section. Pages that sit
    above layer 2 return None.
    """
    if not isinstance(url, str) or not url.strip():
        return None
    segments = [unquote(segment) for segment in urlsplit(url).path.split("/") if segment]
    if len(segments) >= 3 and segments[0] == "Toyota" and segments[1].isdigit():
        segments = segments[3:]
    if len(segments) < 3:
        return None
    tree_name, parent_name, section_name = segments[0], segments[1], segments[2]
    if tree_name == REPAIR_AND_DIAGNOSIS:
        return CANONICAL_SECTION_OF.get((parent_name, section_name), (parent_name, section_name))
    return (f"{tree_name} / {parent_name}", section_name)


def _kept_tokens(text: str) -> set[str]:
    kept = set()
    for token in _SECTION_TOKEN.findall(text):
        word = token.casefold()
        if len(word) < 3 or word in SECTION_TERM_STOPWORDS:
            continue
        kept.add(word)
    return kept


def family_words() -> set[str]:
    """Words that name a whole branch, even when a child folder repeats them."""
    words = set()
    for parent, aliases in PARENT_ALIASES.items():
        words.update(alias.casefold() for alias in aliases)
        words.update(_kept_tokens(parent))
    return words


def section_term_groups(name: str, parent: str,
                        path: tuple[str, ...] | list[str] | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split a section's route words into its own name and its parent folder.

    A family word such as "brake" or "engine" stays a parent match even when the
    child title repeats it. Otherwise Parking Brake would hide the hydraulic brakes.
    """
    path_tuple = tuple(path or (parent, name))
    own_terms = {alias.casefold() for alias in NAME_ALIASES.get(path_tuple, ())}
    own_terms.update(_kept_tokens(name))
    own_terms -= family_words()
    parent_terms = {alias.casefold() for alias in PARENT_ALIASES.get(parent, ())}
    parent_terms.update(_kept_tokens(parent))
    parent_terms -= own_terms
    return tuple(sorted(own_terms)), tuple(sorted(parent_terms))


def section_search_terms(name: str, parent: str, path: tuple[str, ...] | list[str] | None = None) -> tuple[str, ...]:
    """Own-name words for this layer-2 section. Parent words are not included."""
    own_terms, _parent_terms = section_term_groups(name, parent, path)
    return own_terms


def term_in_text(term: str, folded: str) -> bool:
    """Match a section term, allowing a short Turkish suffix on the last word."""
    parts = term.casefold().split()
    if not parts:
        return False
    last = re.escape(parts[-1])
    prefix = r"\s+".join(re.escape(part) for part in parts[:-1])
    if prefix:
        prefix += r"\s+"
    pattern = rf"(?<!\w){prefix}{last}(?:y?[ıiuü]|n[ıiuü]|s[ıiuü]|[dt][ae]n|[dt][ae])?(?!\w)"
    return re.search(pattern, folded) is not None


def section_label(section: dict) -> str:
    """Human-readable layer-2 name, including its parent folder."""
    parent = section.get("parent") or ""
    name = section.get("name") or ""
    if parent and name:
        return f"{parent} / {name}"
    return name or section.get("id", "")


def _covered_by_longer_phrase(term: str, longer_terms: set[str]) -> bool:
    """A leftover title word must not own a match that a longer phrase already covers."""
    if " " in term or "-" in term:
        return False
    return any(term_in_text(term, longer.casefold()) for longer in longer_terms)


def section_matches(question: str, sections) -> dict:
    """Prefer a child's own words over its parent folder.

    A single title word that is only the start of a longer matched phrase does not
    count. ``air`` must not hide ``air conditioning``, and ``manual`` must not hide
    ``manual transmission``. Stored ``aliases`` are ignored: the catalog uses that
    field for twin-folder objects.
    """
    from .models import normalize
    folded = normalize(question).casefold()
    hits: list[tuple[str, str, str]] = []
    for section in sections or ():
        path = section.get("path") or (section.get("parent", ""), section.get("name", ""))
        name = section.get("name") or (path[1] if len(path) > 1 else "")
        parent = section.get("parent") or (path[0] if path else "")
        own_terms, parent_terms = section_term_groups(name, parent, path)
        for term in own_terms:
            if term_in_text(term, folded):
                hits.append((section["id"], "own", term))
        for term in parent_terms:
            if term_in_text(term, folded):
                hits.append((section["id"], "parent", term))
    longer_terms = {term for _section_id, _kind, term in hits if " " in term or "-" in term}
    hits = [hit for hit in hits if not _covered_by_longer_phrase(hit[2], longer_terms)]
    own_hits = [section_id for section_id, kind, _term in hits if kind == "own"]
    parent_hits = [section_id for section_id, kind, _term in hits if kind == "parent"]
    own_ids = list(dict.fromkeys(own_hits))
    selected = own_ids or list(dict.fromkeys(parent_hits))
    return {"section_ids": selected, "specific_section_ids": own_ids}


def matching_section_ids(question: str, sections) -> list[str]:
    """Choose layer-2 sections by their own names, then by the parent folder."""
    return section_matches(question, sections)["section_ids"]


class _FullTreeParser(HTMLParser):
    """Collect layer-2 folder order and the single path of every page link."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, ...] | None] = []
        self._current: tuple[str, ...] | None = None
        self._capture_page_id: str | None = None
        self._capture_path: tuple[str, ...] | None = None
        self._capture_parts: list[str] = []
        self.folder_order: list[tuple[str, ...]] = []
        self._folders_seen: set[tuple[str, ...]] = set()
        self.placements: list[tuple[str, tuple[tuple[str, ...], ...]]] = []
        self.page_titles: dict[str, str] = {}
        self.titles: dict[tuple[str, ...], list[str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        if tag == "a" and attributes.get("name"):
            self._current = lemon_path_segments(attributes["name"])
            if len(self._current) == 2 and self._current not in self._folders_seen:
                self._folders_seen.add(self._current)
                self.folder_order.append(self._current)
            return
        if tag == "ul":
            self._stack.append(self._current)
            return
        if tag != "a":
            return
        match = _PAGE_HREF.search(attributes.get("href", ""))
        if match is None:
            return
        ancestors = tuple(item for item in self._stack if item)
        page_id = match.group(1)
        self.placements.append((page_id, ancestors))
        self._capture_page_id = page_id
        self._capture_path = ancestors[1] if len(ancestors) >= 2 else None
        self._capture_parts = []

    def handle_data(self, data: str) -> None:
        if self._capture_page_id is not None:
            self._capture_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "ul" and self._stack:
            self._stack.pop()
            return
        if tag != "a" or self._capture_page_id is None:
            return
        title = " ".join("".join(self._capture_parts).split())
        self.page_titles[self._capture_page_id] = title
        if self._capture_path is not None:
            self.titles.setdefault(self._capture_path, []).append(title)
        self._capture_page_id = None
        self._capture_path = None
        self._capture_parts = []


def _path_sort_key(path: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(segment.casefold() for segment in path)


def _require_known_paths(folder_paths: set[tuple[str, ...]]) -> None:
    missing = [path for pair in TWIN_PAIRS for path in pair if path not in folder_paths]
    missing.extend(path for path in SEPARATE_ROOTS if path not in folder_paths)
    if missing:
        rendered = ", ".join(" / ".join(path) for path in missing)
        raise ValueError(f"Beklenen klasör tam ağaçta yok: {rendered}")


def _alias_targets(
        folder_paths: set[tuple[str, ...]], order_index: dict[tuple[str, ...], int]
) -> dict[tuple[str, ...], tuple[str, ...]]:
    alias_of: dict[tuple[str, ...], tuple[str, ...]] = {}
    for left, right in TWIN_PAIRS:
        if left not in folder_paths or right not in folder_paths:
            continue
        canonical, alias = sorted((left, right), key=lambda path: order_index[path])
        alias_of[alias] = canonical
    for path in SEPARATE_ROOTS:
        if path in alias_of:
            raise ValueError(f"Ayrı kalması gereken klasör alias oldu: {' / '.join(path)}")
    return alias_of


def page_section_links(html: str) -> dict:
    """Map each full-tree page to its canonical layer-2 section.

    Pages above layer 2 stay unassigned. Twin folders share the canonical section,
    so a later mirror does not become its own root.
    """
    if not isinstance(html, str) or not html.strip():
        raise ValueError("Lemon tam ağaç HTML'i boş olamaz.")
    parser = _FullTreeParser()
    parser.feed(html)
    parser.close()
    folder_paths = {path for path in parser.folder_order if len(path) == 2}
    for _page_id, ancestors in parser.placements:
        if len(ancestors) >= 2 and len(ancestors[1]) == 2:
            folder_paths.add(ancestors[1])
    order_index = {path: index for index, path in enumerate(parser.folder_order)}
    for path in folder_paths:
        order_index.setdefault(path, len(order_index))
    alias_of = _alias_targets(folder_paths, order_index)
    sections = []
    for path in sorted((path for path in folder_paths if path not in alias_of), key=_path_sort_key):
        sections.append({
            "id": section_id(path),
            "name": path[1],
            "parent": path[0],
            "path": list(path),
            "aliases": list(section_search_terms(path[1], path[0], path)),
        })
    links = []
    seen_pages: set[str] = set()
    unassigned = 0
    for page_id, ancestors in parser.placements:
        if page_id in seen_pages:
            continue
        seen_pages.add(page_id)
        if len(ancestors) < 2 or len(ancestors[1]) != 2:
            unassigned += 1
            continue
        canonical = alias_of.get(ancestors[1], ancestors[1])
        links.append({"source": f"pages/{page_id}.html", "section_id": section_id(canonical)})
    return {"sections": sections, "links": links, "unassigned_pages": unassigned}


def _place_pages(
        placements: list[tuple[str, tuple[tuple[str, ...], ...]]],
        alias_of: dict[tuple[str, ...], tuple[str, ...]],
        page_titles: dict[str, str],
) -> tuple[dict[tuple[str, ...], list[str]], list[dict[str, object]]]:
    pages_by_root: dict[tuple[str, ...], list[str]] = {}
    unassigned: list[dict[str, object]] = []
    seen_page_ids: set[str] = set()
    for page_id, ancestors in placements:
        if page_id in seen_page_ids:
            raise ValueError(f"Sayfa birden fazla yerde: {page_id}")
        seen_page_ids.add(page_id)
        if len(ancestors) < 2:
            deepest = list(ancestors[-1]) if ancestors else []
            unassigned.append({
                "page_id": page_id,
                "title": page_titles.get(page_id, ""),
                "path": deepest,
            })
            continue
        root_path = ancestors[1]
        if len(root_path) != 2:
            raise ValueError(f"Sayfa {page_id} kat-2 klasöre bağlı değil.")
        pages_by_root.setdefault(alias_of.get(root_path, root_path), []).append(page_id)
    unassigned.sort(key=lambda item: int(str(item["page_id"])))
    return pages_by_root, unassigned


def build_section_catalog(
        html: str, *, source: str = FULL_TREE_RELATIVE.as_posix(), require_twin_pairs: bool = False
) -> dict:
    """Return layer-2 roots, their aliases, and the page ids that belong to each."""
    if not isinstance(html, str) or not html.strip():
        raise ValueError("Lemon tam ağaç HTML'i boş olamaz.")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Katalog kaynağı boş olamaz.")
    parser = _FullTreeParser()
    parser.feed(html)
    parser.close()

    folder_paths = set(parser.folder_order)
    for _page_id, ancestors in parser.placements:
        if len(ancestors) >= 2 and len(ancestors[1]) == 2:
            folder_paths.add(ancestors[1])
    if require_twin_pairs:
        _require_known_paths(folder_paths)

    order_index = {path: index for index, path in enumerate(parser.folder_order)}
    for path in folder_paths:
        order_index.setdefault(path, len(order_index))
    alias_of = _alias_targets(folder_paths, order_index)

    pages_by_root, unassigned = _place_pages(parser.placements, alias_of, parser.page_titles)
    for path in folder_paths:
        if path not in alias_of:
            pages_by_root.setdefault(path, [])

    sections = []
    for path in sorted(pages_by_root, key=_path_sort_key):
        page_ids = sorted(pages_by_root[path], key=int)
        aliases = []
        for alias_path, canonical_path in alias_of.items():
            if canonical_path != path:
                continue
            aliases.append({
                "name": alias_path[1],
                "parent": alias_path[0],
                "path": list(alias_path),
                "structure_match": (
                    Counter(parser.titles.get(path, [])) == Counter(parser.titles.get(alias_path, []))
                ),
            })
        aliases.sort(key=lambda item: _path_sort_key(tuple(item["path"])))
        sections.append({
            "id": section_id(path),
            "name": path[1],
            "parent": path[0],
            "path": list(path),
            "aliases": aliases,
            "page_count": len(page_ids),
            "page_ids": page_ids,
        })

    section_ids = [section["id"] for section in sections]
    if len(section_ids) != len(set(section_ids)):
        raise ValueError("Bölüm kimlikleri benzersiz değil.")
    assigned_page_count = sum(section["page_count"] for section in sections)
    if assigned_page_count + len(unassigned) != len(parser.placements):
        raise ValueError("Sayfa yerleşimi katalogla eşleşmiyor.")
    return {
        "schema_version": 1,
        "manual": "Repair and Diagnosis",
        "layer": 2,
        "source": source,
        "layer_decision": {
            "root_layer": 2,
            "canonical_rule": (
                "İkiz çift tek köktür. Tam ağaçta önce gelen yol kanoniktir; "
                "sonra gelen yol alias olarak kalır."
            ),
            "rejected_layers": {
                "1": "16 üst bölüm. Yalnız Engine Performance 12364 sayfa tutar.",
                "3": "751 konu. Çoğu prosedür klasörü veya DTC sayfa dilimidir.",
            },
            "excluded": (
                "Labor Times ayrı bir ağaçtır ve Corolla LE için işçilik süresi içermez; "
                "kök katmanı değildir."
            ),
            "twin_pairs": [{"paths": [list(left), list(right)]} for left, right in TWIN_PAIRS],
            "kept_separate": [list(path) for path in SEPARATE_ROOTS],
        },
        "summary": {
            "layer2_folder_count": len(folder_paths),
            "section_count": len(sections),
            "alias_count": len(alias_of),
            "alias_structure_match_count": sum(
                1 for section in sections for alias in section["aliases"] if alias["structure_match"]
            ),
            "assigned_page_count": assigned_page_count,
            "unassigned_page_count": len(unassigned),
            "page_count": assigned_page_count + len(unassigned),
        },
        "sections": sections,
        "unassigned_pages": unassigned,
    }


def write_section_catalog(catalog: dict, output: Path) -> None:
    """Write the catalog as UTF-8 JSON with stable, readable key order."""
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json_dumps(catalog),
        encoding="utf-8",
    )


def json_dumps(catalog: dict) -> str:
    return json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
