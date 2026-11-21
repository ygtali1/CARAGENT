"""Tests for the disabled URL crawler kept in caragent.crawl_url."""
import json
import os

import httpx
import pytest

from caragent.crawl_url import (CrawlConfig, cache_is_fresh, in_scope, is_crawlable_directory,
                                request_with_retries)
from caragent.ingest import canonical_url


def test_crawler_scope_does_not_escape_toyota_variant():
    root = "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/"
    assert in_scope(root + "Oil/#test", root)
    assert not in_scope("https://lemon-manuals.la/Honda/2024/", root)
    assert not in_scope("https://evil.test/Toyota/2024/Corolla%20LE/", root)
    assert not in_scope("http://lemon-manuals.la/Toyota/2024/Corolla%20LE/", root)
    assert not in_scope("https://lemon-manuals.la/Toyota/2024/Corolla%20LEX/", root)
    assert not in_scope(root + "%2e%2e/%2e%2e/%2e%2e/Honda/", root)
    assert canonical_url(root + "Oil/#one") == canonical_url(root + "Oil/#two")


def test_vehicle_root_covers_all_manual_sections_without_duplicate_export():
    root = "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/"
    assert is_crawlable_directory(root + "Repair%20and%20Diagnosis/", root)
    assert is_crawlable_directory(root + "Labor%20Times/", root)
    assert not is_crawlable_directory(root + "Repair%20and%20Diagnosis%20%28Single%20Page%29/", root)
    assert not is_crawlable_directory("https://lemon-manuals.la/Toyota/2024/Camry/", root)


def test_unlimited_vehicle_crawl_parses_all_sections_and_marks_manifest_complete(monkeypatch, tmp_path):
    root = "https://lemon-manuals.la/Toyota/2024/Corolla%20LE/"
    pages = {
        root: '<div class="main"><h1>Corolla LE</h1><ul>'
              '<li><a href="Repair%20and%20Diagnosis/">Repair</a></li>'
              '<li><a href="Labor%20Times/">Labor</a></li>'
              '<li><a href="Repair%20and%20Diagnosis%20%28Single%20Page%29/">Duplicate</a></li>'
              '</ul></div>',
        root + "Repair%20and%20Diagnosis/": '<div class="main"><h1>Repair</h1><ul>'
              '<li><a href="Engine/">Engine</a></li></ul></div>',
        root + "Labor%20Times/": '<div class="main"><h1>Labor overview</h1>'
              '<div>Labor time overview contains useful text and also links to detailed sections.</div>'
              '<a href="Brakes/">Brakes</a></div>',
        root + "Repair%20and%20Diagnosis/Engine/": '<div class="main"><h1>Engine article</h1>'
              '<div>Engine oil inspection fixture with enough text to become a parsed manual page.</div></div>',
        root + "Labor%20Times/Brakes/": '<div class="main"><h1>Brake labor article</h1>'
              '<div>Brake labor time fixture with enough text to become another parsed manual page.</div></div>',
    }

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, timeout):
            request = httpx.Request("GET", url)
            if url.endswith("/robots.txt"):
                return httpx.Response(200, request=request,
                                      text="User-agent: *\nAllow: /",
                                      headers={"content-type": "text/plain"})
            return httpx.Response(200, request=request, text=pages[url],
                                  headers={"content-type": "text/html"})

    monkeypatch.setattr("caragent.crawl_url.ROOT", tmp_path)
    monkeypatch.setattr("caragent.crawl_url.httpx.Client", lambda **kwargs: Client())
    monkeypatch.setattr("caragent.crawl_url.time.sleep", lambda _: None)
    output_path = tmp_path / "processed" / "complete.json"
    from caragent.crawl_url import crawl_lemon
    report = crawl_lemon(root, max_pages=0, max_requests=0, delay=0.5, output=output_path)
    manifest = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["complete"] is True and report["articles"] == 3
    assert manifest["crawl"]["complete"] is True
    assert {manual["title"] for manual in manifest["manuals"]} == {
        "Engine article", "Labor overview", "Brake labor article"
    }


def test_cache_ttl_refresh_and_crawl_config_validation(tmp_path):
    cached = tmp_path / "page.html"
    cached.write_text("fixture", encoding="utf-8")
    os.utime(cached, (100, 100))
    assert cache_is_fresh(cached, 20, now=110)
    assert not cache_is_fresh(cached, 5, now=110)
    assert not cache_is_fresh(cached, 20, refresh=True, now=110)
    with pytest.raises(ValueError, match="eşzamanlı"):
        CrawlConfig(concurrency=17)


@pytest.mark.parametrize("retry_status", [429, 503])
def test_retry_uses_exponential_attempt_budget(monkeypatch, retry_status):
    calls = []

    class Client:
        def get(self, url, timeout):
            calls.append((url, timeout))
            request = httpx.Request("GET", url)
            status = retry_status if len(calls) < 3 else 200
            return httpx.Response(status, request=request, text="ok")

    monkeypatch.setattr("caragent.crawl_url.time.sleep", lambda _: None)
    response, attempts = request_with_retries(Client(), "https://example.test", 3, 2, 0.1)
    assert response.status_code == 200 and attempts == 3 and len(calls) == 3


def test_retry_does_not_repeat_permanent_client_error():
    class Client:
        calls = 0

        def get(self, url, timeout):
            self.calls += 1
            return httpx.Response(404, request=httpx.Request("GET", url))

    client = Client()
    with pytest.raises(httpx.HTTPStatusError) as caught:
        request_with_retries(client, "https://example.test/missing", 3, 2, 0)
    assert client.calls == 1 and caught.value.caragent_attempts == 1
