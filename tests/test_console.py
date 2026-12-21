"""Offline Research Console and optional browser regression checks."""

import os
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup
import pytest

from olis_archive import create_app
from olis_archive.services.archive_queries import ArchiveQueries
from test_phase2_web import _seed_scope, _seed_document


@pytest.fixture
def console(tmp_path):
    app = create_app({
        "TESTING": True, "START_WORKER": False, "LEGIVIEW_ACCESS_MODE": "standalone",
        "PROJECT_ROOT": tmp_path, "DATABASE_PATH": tmp_path / "data/test.sqlite3",
        "ARCHIVE_ROOT": tmp_path / "archive",
    })
    try:
        runtime = app.extensions["legiview"]["runtime"]
        run_id, bill = _seed_scope(runtime)
        _seed_document(runtime, bill, "1", title="Statement on Senate Bill 1501", position="Support")
        _seed_document(runtime, bill, "2", document_kind="committee_presentation",
                       title="Committee presentation")
        yield app.test_client()
    finally:
        assert app.extensions["legiview"]["shutdown"]()


def test_module_links_icons_and_deferred_summary(console, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(ArchiveQueries, "dashboard_stats", lambda *_: pytest.fail("Unexpected full summary"))
        home = BeautifulSoup(console.get("/").data, "html.parser")
    assert home.select_one("h1").text == "Research Console"
    assert "Standalone" in home.select_one(".masthead").text
    assert not home.select(".user-menu, #archive-summary")
    links = home.select(".module-button")
    assert len(links) == len({a["href"] for a in links}) == 17
    assert int(home.select_one('[data-filter="all"] span').text) == len(links)
    assert home.select_one('a[href="/documents?kind=legacy_testimony"]')
    sprite = ElementTree.fromstring(console.get("/static/icons.svg").data)
    symbols = {s.get("id") for s in sprite}
    for link in links:
        response = console.get(link["href"])
        assert response.status_code == 200
        page = BeautifulSoup(response.data, "html.parser")
        assert len(page.select("h1")) == 1
        for icon in page.select("use"):
            assert icon["href"].split("#")[1] in symbols
        for form in page.select('form[method="post"]'):
            assert len(form.select('input[name="_csrf_token"]')) == 1
    assert b'id="archive-summary"' in console.get("/?summary=1").data


def test_finished_download_totals_do_not_rescan_items(console, monkeypatch):
    runs = console.application.extensions["legiview"]["runtime"].collection.runs
    run_id = runs.create_run(
        "download_archive", session_keys=["2026R1"],
        scope={"preflight": {"pending_or_missing": 5}},
    )
    assert runs.claim_run(run_id)
    runs.finish_run(run_id, summary={"item_counts": {"completed": 3, "skipped": 2}})
    monkeypatch.setattr(ArchiveQueries, "_all", lambda *_: pytest.fail("Recounted finished items"))
    for url in ("/", "/runs"):
        doc = BeautifulSoup(console.get(url).data, "html.parser")
        assert "3 / 5" in doc.find("a", href=f"/runs/{run_id}").find_parent("tr").text


@pytest.mark.skipif(os.getenv("LEGIVIEW_TEST_BROWSER") != "1", reason="Opt in with LEGIVIEW_TEST_BROWSER=1")
def test_responsive_console(console):
    from playwright.sync_api import sync_playwright

    # Intercept all traffic. This test never opens a listener or permits upstream access.
    pages = {
        "home": "/", "summary": "/?summary=1#archive-summary",
        "bills": "/bills", "measure": "/bills/1", "document": "/documents/1",
        "documents": "/documents", "sessions": "/session-status", "inventory": "/inventory-backfill",
        "download": "/download-archive", "runs": "/runs", "run": "/runs/1",
        "settings": "/settings", "operations": "/operations", "retry": "/retry-failures",
        "help": "/help", "target": "/collect/bill", "session": "/collect/session",
    }
    errors = []

    def dispatch(route):
        url = urlsplit(route.request.url)
        if url.netloc != "localhost" or route.request.method != "GET":
            errors.append(route.request.url)
            route.abort()
            return
        response = console.get(url.path + ("?" + url.query if url.query else ""))
        try:
            if response.status_code != 200:
                errors.append((url.path, response.status_code))
            route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)
        finally:
            response.close()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("LEGIVIEW_CHROMIUM"))
        try:
            page = browser.new_page()
            page.route("**/*", dispatch)
            page.on("pageerror", lambda error: errors.append(str(error)))
            for width in (1440, 390, 320, 768, 1024):
                page.set_viewport_size({"width": width, "height": 900})
                for name, path in pages.items():
                    page.goto("http://localhost" + path)
                    assert page.locator("h1").count() == 1, name
                    assert page.evaluate("document.documentElement.scrollWidth") <= width, (name, width)
                    output = os.getenv("LEGIVIEW_SCREENSHOTS")
                    if output:
                        page.screenshot(path=str(Path(output) / f"{name}-{width}.png"))
                page.goto("http://localhost/")
                if width < 840:
                    page.locator(".category-picker").select_option("operations")
                else:
                    page.locator('[data-filter="operations"]').click()
                assert page.locator(".module-button:visible").count() == 3
                page.locator('[data-view="list"]').click()
                assert page.locator(".module-columns.list-view").count() == 1
                page.keyboard.press("/")
                page.keyboard.type("testimony")
                assert page.locator("#reset-directory").is_visible()
                page.locator("#reset-directory").click()
                page.locator("#module-search").fill("legacy testimony")
                assert page.locator(".module-button:visible").count() == 1
                page.keyboard.press("Enter")
                page.wait_for_url("**/documents?kind=legacy_testimony", timeout=3000)
                page.goto("http://localhost/")
                assert page.locator(".module-columns.list-view").count() == 1
                page.locator('[data-view="grid"]').click()
            assert not errors
        finally:
            browser.close()


@pytest.mark.skipif(os.getenv("LEGIVIEW_TEST_BROWSER") != "1", reason="Opt in with LEGIVIEW_TEST_BROWSER=1")
def test_protected_menu(protected_config, proxy_headers, proxy_environment, monkeypatch):
    import usermgr_client
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(usermgr_client.Revalidator, "is_active", lambda self, actor: True)
    app = create_app(protected_config)
    client = app.test_client()
    client.environ_base.update(proxy_environment)
    origin = protected_config["LEGIVIEW_ORIGIN"]
    errors = []

    def dispatch(route):
        url = route.request.url
        if not url.startswith(origin + "/legiview/") or route.request.method != "GET":
            errors.append(url)
            route.abort()
            return
        path = url.removeprefix(origin + "/legiview")
        with client.get(path, headers=proxy_headers) as response:
            if response.status_code != 200:
                errors.append((url, response.status_code))
            route.fulfill(status=response.status_code, body=response.data, content_type=response.content_type)

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("LEGIVIEW_CHROMIUM"))
            try:
                for role, count in (("User", 9), ("Admin", 17)):
                    proxy_headers["X-UserMgr-Role"] = role
                    page = browser.new_page()
                    page.route("**/*", dispatch)
                    for width in (320, 390, 768, 901, 1280):
                        page.set_viewport_size({"width": width, "height": 760})
                        page.goto(origin + "/legiview/")
                        assert page.locator(".module-button").count() == count
                        page.locator(".user-menu summary").click()
                        menu = page.locator(".user-menu .surface")
                        assert role in menu.inner_text()
                        bounds = menu.bounding_box()
                        assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width
                        assert page.evaluate("document.documentElement.scrollWidth") <= width
                        if output := os.getenv("LEGIVIEW_SCREENSHOTS"):
                            page.screenshot(path=str(Path(output) / f"{role}-{width}.png"))
                        page.keyboard.press("Escape")
                        assert not menu.is_visible()
                    page.close()
                assert not errors
            finally:
                browser.close()
    finally:
        assert app.extensions["legiview"]["shutdown"]()
