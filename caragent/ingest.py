"""Read explicit Toyota manifests, PDFs and Lemon HTML without guessing metadata."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit, unquote, quote, urlunsplit
from urllib.robotparser import RobotFileParser
import json
import threading
import time

from bs4 import BeautifulSoup
import httpx
from pypdf import PdfReader

from .config import ROOT
from .lemon_sections import ABOVE_LAYER2_SECTION_ID, article_section_path, section_id
from .models import Manual, Page, Vehicle, normalize, stable_id

DEFAULT_LEMON_URL = "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/"
USER_AGENT = "CARAGENT/0.1 (Toyota manual research; bounded crawler)"


@dataclass(frozen=True)
class CrawlConfig:
    timeout: float = 45.0
    retries: int = 2
    backoff: float = 1.0
    cache_ttl: float = 86_400.0
    concurrency: int = 1
    refresh_cache: bool = False

    def __post_init__(self):
        if self.timeout <= 0 or not 0 <= self.retries <= 10 or self.backoff < 0:
            raise ValueError("Timeout pozitif, retry 0–10 ve backoff negatif olmayan bir değer olmalı.")
        if self.cache_ttl < 0 or not 1 <= self.concurrency <= 16:
            raise ValueError("Cache süresi negatif olamaz; eşzamanlı istek sayısı 1–16 olmalı.")


class _RequestPacer:
    def __init__(self, delay: float):
        self.delay = delay
        self.next_request = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            pause = self.next_request - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            self.next_request = time.monotonic() + self.delay


def cache_is_fresh(path: Path, ttl: float, refresh=False, now=None) -> bool:
    if refresh or ttl == 0 or not path.exists():
        return False
    now = time.time() if now is None else now
    return now - path.stat().st_mtime <= ttl


def request_with_retries(client, url: str, timeout: float, retries: int, backoff: float,
                         pacer=None, allowed_statuses=()):
    """Return (response, attempts); retry transport errors, 429 and 5xx responses."""
    last_error = None
    for attempt in range(retries + 1):
        if pacer:
            pacer.wait()
        try:
            response = client.get(url, timeout=timeout)
            if response.status_code in allowed_statuses or 200 <= response.status_code < 400:
                return response, attempt + 1
            if response.status_code != 429 and response.status_code < 500:
                response.raise_for_status()
            last_error = httpx.HTTPStatusError(
                f"retryable HTTP status {response.status_code}",
                request=response.request, response=response
            )
        except httpx.HTTPError as exc:
            if (isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code != 429
                    and exc.response.status_code < 500):
                exc.caragent_attempts = attempt + 1
                raise
            last_error = exc
        if attempt < retries and backoff:
            time.sleep(backoff * (2 ** attempt))
    assert last_error is not None
    last_error.caragent_attempts = retries + 1
    raise last_error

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


def in_scope(url: str, root: str) -> bool:
    p, r = urlsplit(canonical_url(url)), urlsplit(canonical_url(root))
    return p.scheme == "https" and p.netloc == r.netloc and p.path.startswith(r.path)


def is_crawlable_directory(url: str, root: str) -> bool:
    """Follow model-local directories while avoiding the duplicate single-page export."""
    path = unquote(urlsplit(url).path)
    return (in_scope(url, root) and path.endswith("/")
            and "/Repair and Diagnosis (Single Page)/" not in path)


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
    soup = BeautifulSoup(html, "html.parser")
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


def manifest_locations(output: Path) -> tuple[Path, Path, Path | None]:
    """Return the layer-2 bundle directory, its index, and a monolith path to retire.

    A ``toyota-corolla-le-2024.json`` argument becomes the directory
    ``toyota-corolla-le-2024`` so each layer-2 section can be rewritten alone.
    """
    if output.suffix.lower() == ".json" and output.name.lower() != "index.json":
        bundle = output.with_suffix("")
        return bundle, bundle / "index.json", output
    if output.name.lower() == "index.json":
        return output.parent, output, None
    return output, output / "index.json", None


def safe_bundle_file(bundle: Path, relative: str) -> Path:
    """Resolve a section file and refuse paths that leave the bundle directory."""
    if not isinstance(relative, str) or not relative or relative.startswith(("/", "\\")):
        raise ValueError("Bölüm dosya yolu geçersiz: " + str(relative))
    parts = Path(relative).parts
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Bölüm dosya yolu klasörün dışına çıkamaz: " + relative)
    bundle_root = bundle.resolve()
    target = bundle_root.joinpath(*parts)
    if target != bundle_root and bundle_root not in target.parents:
        raise ValueError("Bölüm dosya yolu klasörün dışına çıkamaz: " + relative)
    return target


def section_record(path: tuple[str, str] | None) -> dict:
    """Describe the JSON file that stores one canonical layer-2 section."""
    if path is None:
        return {
            "id": ABOVE_LAYER2_SECTION_ID,
            "parent": "",
            "name": "",
            "path": [],
            "file": ABOVE_LAYER2_SECTION_ID + ".json",
        }
    identifier = section_id(path)
    return {
        "id": identifier,
        "parent": path[0],
        "name": path[1],
        "path": [path[0], path[1]],
        "file": identifier + ".json",
    }


def write_json_file(path: Path, payload: dict) -> None:
    """Atomically replace one JSON file so a crash cannot leave a partial document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)


def clear_owned_sections(bundle: Path) -> None:
    """Remove section files recorded by a previous layer-2 index in this bundle."""
    index_path = bundle / "index.json"
    if not index_path.is_file():
        return
    data = json.loads(index_path.read_text(encoding="utf-8"))
    if data.get("layout") != "layer2":
        raise ValueError("Kat-2 dışı index.json silinmedi: " + str(index_path))
    for section in data.get("sections") or []:
        relative = section.get("file") if isinstance(section, dict) else None
        if not isinstance(relative, str):
            continue
        target = safe_bundle_file(bundle, relative)
        if target.is_file():
            target.unlink()
    index_path.unlink()
    for directory in sorted((item for item in bundle.rglob("*") if item.is_dir()), reverse=True):
        try:
            directory.rmdir()
        except OSError:
            continue


def resolve_manifest_path(path: Path) -> Path:
    """Accept a bundle directory, its index, a section file, or the retired monolith path.

    When both ``name.json`` and ``name/index.json`` exist, the layer-2 bundle wins.
    The monolith is the previous single-file layout and is not read again.
    """
    if path.is_dir():
        index_path = path / "index.json"
        if not index_path.is_file():
            raise ValueError("Kat-2 manifest klasöründe index.json yok: " + str(path))
        return index_path
    if path.suffix.lower() == ".json" and path.name.lower() != "index.json":
        index_path = path.with_suffix("") / "index.json"
        if index_path.is_file():
            return index_path
    if path.is_file():
        return path
    raise ValueError("Manifest bulunamadı: " + str(path))


def _load_layer2_index(index_path: Path, data: dict) -> dict:
    """Inline the manuals from each section file so callers still see one list."""
    sections = data.get("sections")
    if not isinstance(sections, list):
        raise ValueError("Kat-2 manifest sections listesi içermeli.")
    manuals = []
    bundle = index_path.parent
    for section in sections:
        if not isinstance(section, dict) or not isinstance(section.get("file"), str):
            raise ValueError("Kat-2 bölüm kaydı file alanı içermeli.")
        section_path = safe_bundle_file(bundle, section["file"])
        if not section_path.is_file():
            raise ValueError("Kat-2 bölüm dosyası yok: " + section["file"])
        section_data = json.loads(section_path.read_text(encoding="utf-8"))
        if section_data.get("schema_version") != 1 or not isinstance(section_data.get("manuals"), list):
            raise ValueError("Bölüm dosyası schema_version=1 ve manuals listesi içermeli: " + section["file"])
        recorded = section_data.get("section") if isinstance(section_data.get("section"), dict) else {}
        if recorded.get("id") != section.get("id"):
            raise ValueError("Bölüm dosyasının kimliği index ile eşleşmiyor: " + section["file"])
        manuals.extend(section_data["manuals"])
    return {**data, "manuals": manuals}


def read_manifest(path: Path) -> list[Manual]:
    path = resolve_manifest_path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError("Manifest schema_version=1 ve manuals listesi içermeli.")
    if data.get("layout") == "layer2":
        data = _load_layer2_index(path, data)
    if not isinstance(data.get("manuals"), list):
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


class Layer2ManifestWriter:
    """Store a crawl as one JSON file per canonical layer-2 section.

    Each new article rewrites only its own section file and the small index.
    The previous monolith is removed after the first successful section write.
    """

    def __init__(self, output: Path):
        self.bundle, self.index_path, self.legacy_path = manifest_locations(output)
        self.grouped: dict[str, dict] = {}
        self._prepared = False

    def __len__(self) -> int:
        return sum(len(bucket["manuals"]) for bucket in self.grouped.values())

    def prepare(self) -> None:
        if self._prepared:
            return
        self.bundle.mkdir(parents=True, exist_ok=True)
        clear_owned_sections(self.bundle)
        self._prepared = True

    def retire_legacy(self) -> None:
        if self.legacy_path is not None and self.legacy_path.is_file():
            self.legacy_path.unlink()

    def add(self, manual: dict, crawl: dict) -> str:
        """Append one article and rewrite only the section file that owns it."""
        self.prepare()
        section_identifier = self._append(manual)
        self.write_section(section_identifier)
        self.write_index(crawl)
        self.retire_legacy()
        return section_identifier

    def write_manuals(self, manuals: list[dict], crawl: dict) -> None:
        """Rewrite every section once. Used when an existing monolith is split."""
        self.prepare()
        for manual in manuals:
            self._append(manual)
        for section_identifier in self.grouped:
            self.write_section(section_identifier)
        self.write_index(crawl)
        self.retire_legacy()

    def _append(self, manual: dict) -> str:
        source = manual.get("key") or manual.get("source") or ""
        record = section_record(article_section_path(str(source)))
        bucket = self.grouped.get(record["id"])
        if bucket is None:
            bucket = {"section": record, "manuals": []}
            self.grouped[record["id"]] = bucket
        bucket["manuals"].append(manual)
        return record["id"]

    def write_section(self, section_identifier: str) -> None:
        bucket = self.grouped[section_identifier]
        section = bucket["section"]
        payload = {
            "schema_version": 1,
            "layout": "layer2-section",
            "section": {
                "id": section["id"],
                "parent": section["parent"],
                "name": section["name"],
                "path": list(section["path"]),
            },
            "manuals": bucket["manuals"],
        }
        write_json_file(safe_bundle_file(self.bundle, section["file"]), payload)

    def write_index(self, crawl: dict) -> None:
        sections = []
        manual_count = 0
        for section_identifier in sorted(self.grouped):
            bucket = self.grouped[section_identifier]
            count = len(bucket["manuals"])
            manual_count += count
            sections.append({**bucket["section"], "manual_count": count})
        write_json_file(self.index_path, {
            "schema_version": 1,
            "layout": "layer2",
            "layer": 2,
            "crawl": crawl,
            "summary": {"section_count": len(sections), "manual_count": manual_count},
            "sections": sections,
        })


def crawl_lemon(root=DEFAULT_LEMON_URL, max_pages=12, max_requests=80, delay=1.0,
                output: Path | None = None, *, timeout=45.0, retries=2, backoff=1.0,
                cache_ttl=86_400.0, refresh_cache=False, concurrency=1) -> dict:
    """Bounded, resumable crawl with polite pacing, retries and an expiring cache."""
    started = time.monotonic()
    config = CrawlConfig(timeout, retries, backoff, cache_ttl, concurrency, refresh_cache)
    root = canonical_url(root)
    parsed = urlsplit(root)
    parts = unquote(parsed.path).strip("/").split("/")
    if (parsed.scheme != "https" or parsed.netloc != "lemon-manuals.la"
            or len(parts) < 3 or parts[0] != "Toyota" or not parts[1].isdigit()):
        raise ValueError("Lemon URL bir Toyota/model-yılı/model veya kılavuz dizini olmalı.")
    if not root.endswith("/"):
        root += "/"
    if not 0 <= max_pages <= 100_000 or not 0 <= max_requests <= 500_000 or delay < 0.5:
        raise ValueError("Sayfa 0–100000, istek 0–500000, bekleme en az 0.5 saniye olmalı; 0 sınırsızdır.")
    vehicle = Vehicle(parts[2], int(parts[1]), "Lemon dataset (market unspecified)")
    output = output or ROOT / "data" / "processed" / "toyota-lemon.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    cache = ROOT / "data" / "raw" / "lemon"
    cache.mkdir(parents=True, exist_ok=True)
    writer = Layer2ManifestWriter(output)
    queue, seen, errors = [root], set(), []
    fetched = cache_hits = stale_cache_hits = retry_count = 0
    pacer = _RequestPacer(delay)

    def crawl_state(complete=False) -> dict:
        return {"root": root, "complete": complete, "visited": len(seen), "errors": len(errors)}

    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=False) as client:
        robots = RobotFileParser()
        response, _ = request_with_retries(client, "https://lemon-manuals.la/robots.txt",
                                           config.timeout, config.retries, config.backoff,
                                           allowed_statuses=(404,))
        if response.status_code == 200:
            robots.parse(response.text.splitlines())
        elif response.status_code == 404:
            robots.parse([])
        else:
            raise ValueError(f"robots.txt kontrol edilemedi ({response.status_code}); tarama yapılmadı.")
        requested_delay = robots.crawl_delay(USER_AGENT) or robots.crawl_delay("*") or 0
        delay = max(delay, requested_delay)
        pacer.delay = delay

        def fetch(url):
            file = cache / (stable_id(url) + ".html")
            if cache_is_fresh(file, config.cache_ttl, config.refresh_cache):
                try:
                    return file.read_text(encoding="utf-8"), 0, "fresh", None
                except OSError as exc:
                    return None, 0, None, exc
            try:
                res, attempts = request_with_retries(client, url, config.timeout, config.retries,
                                                     config.backoff, pacer)
                if "text/html" not in res.headers.get("content-type", "") or len(res.content) > 10_000_000:
                    raise ValueError("HTML dışı veya çok büyük içerik")
                file.write_text(res.text, encoding="utf-8")
                return res.text, attempts, None, None
            except (httpx.HTTPError, ValueError, OSError) as exc:
                attempts = getattr(exc, "caragent_attempts", config.retries + 1)
                permanent_http_error = (isinstance(exc, httpx.HTTPStatusError)
                                        and exc.response.status_code != 429
                                        and exc.response.status_code < 500)
                if permanent_http_error:
                    return None, attempts, None, exc
                if file.exists():
                    try:
                        return file.read_text(encoding="utf-8"), attempts, "stale", exc
                    except OSError:
                        pass
                return None, attempts, None, exc

        def process(url):
            html, attempts, cache_state, warning = fetch(url)
            if html is None:
                return url, None, [], attempts, cache_state, warning
            try:
                page, links = parse_html(html, url)
                return url, page, links, attempts, cache_state, warning
            except (ValueError, OSError) as exc:
                return url, None, [], attempts, cache_state, exc

        while (queue and (max_pages == 0 or len(writer) < max_pages)
               and (max_requests == 0 or len(seen) < max_requests)):
            batch = []
            batch_limit = config.concurrency
            if max_requests:
                batch_limit = min(batch_limit, max_requests - len(seen))
            if max_pages:
                batch_limit = min(batch_limit, max_pages - len(writer))
            while queue and len(batch) < batch_limit:
                url = queue.pop()
                if url in seen or not is_crawlable_directory(url, root):
                    continue
                seen.add(url)
                if not robots.can_fetch(USER_AGENT, url):
                    errors.append({"url": url, "error": "robots.txt disallows"})
                    continue
                batch.append(url)
            if not batch:
                continue
            executor = None
            if config.concurrency == 1:
                results = map(process, batch)
            else:
                executor = ThreadPoolExecutor(max_workers=config.concurrency)
                results = executor.map(process, batch)
            try:
                for url, page, links, attempts, cache_state, warning in results:
                    fetched += attempts
                    retry_count += max(0, attempts - 1)
                    cache_hits += int(cache_state == "fresh")
                    stale_cache_hits += int(cache_state == "stale")
                    if warning:
                        errors.append({"url": url, "error": str(warning),
                                       "stale_cache_used": cache_state == "stale"})
                    if page:
                        writer.add({"key": url, "title": page.title, "vehicle": asdict(vehicle),
                                    "language": "en", "source": url, "pages": [asdict(page)]},
                                   crawl_state())
                        total = str(max_pages) if max_pages else "all"
                        print(f"[{len(writer)}/{total}] {page.title}", flush=True)
                    # Lemon overview pages can contain useful text and child directories.
                    # Persist the text above and still traverse every in-scope child.
                    children = [link for link in links
                                if is_crawlable_directory(link, root) and link not in seen]
                    queue.extend(reversed(children))
            finally:
                if executor:
                    executor.shutdown(wait=True)
    complete = not queue and not errors
    if len(writer):
        writer.write_index(crawl_state(complete))
    manifest_path = writer.index_path if writer.index_path.is_file() else output
    report = {"root": root, "complete": complete,
              "articles": len(writer), "visited": len(seen), "network_requests": fetched,
              "retries": retry_count, "cache_hits": cache_hits, "stale_cache_hits": stale_cache_hits,
              "error_rate": round(len(errors) / len(seen), 4) if seen else 0.0,
              "elapsed_seconds": round(time.monotonic() - started, 3),
              "remaining_links": len(queue), "limited": bool(queue), "errors": errors,
              "settings": {"max_pages": max_pages, "max_requests": max_requests, "delay": delay,
                           "timeout": config.timeout, "retries": config.retries,
                           "backoff": config.backoff, "cache_ttl": config.cache_ttl,
                           "refresh_cache": config.refresh_cache, "concurrency": config.concurrency},
              "manifest": str(manifest_path)}
    (ROOT / "data" / "crawl-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if not len(writer):
        raise ValueError("Metin sayfası alınamadı. data/crawl-report.json dosyasını inceleyin.")
    return report
