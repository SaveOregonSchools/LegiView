"""Offline route, state, streaming and job checks with disposable LegiView data."""

from __future__ import annotations

import json
import secrets
import sys
import threading
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import pytest

from olis_archive import access, create_app
from olis_archive.services.archive_queries import ArchiveQueries


def token(response):
    assert response.status_code == 200
    return BeautifulSoup(response.data, "html.parser").select_one('[name="_csrf_token"]')["value"]


def test_explicit_local_mode_without_client_and_no_directory_aggregates(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "usermgr_client", None)
    config = {
        "START_WORKER": False, "TESTING": True, "DATABASE_PATH": tmp_path / "test.sqlite3",
        "ARCHIVE_ROOT": tmp_path / "archive", "PROJECT_ROOT": tmp_path,
    }
    for mode in (None, "", "local", "USERMGR"):
        with pytest.raises(ValueError, match="LEGIVIEW_ACCESS_MODE"):
            create_app({**config, "LEGIVIEW_ACCESS_MODE": mode})
    assert not config["DATABASE_PATH"].exists()
    app = create_app({**config, "LEGIVIEW_ACCESS_MODE": "standalone"})
    try:
        client = app.test_client()
        assert client.get("/settings").status_code == 200
        assert "Standalone" in client.get("/").text
        assert client.get("/", environ_overrides={"REMOTE_ADDR": "192.0.2.7"}).status_code == 403
        for name in ("Forwarded", "X-UserMgr-Role", "X-Forwarded-Host", "X-LegiView-Proxy"):
            assert client.get("/health", headers={name: "forged"}).status_code == 403
        assert client.get("/", headers={"Host": "[::2]:5055"}).status_code == 400
        assert "Documents discovered" in client.get("/?summary=1").text
        monkeypatch.setattr(ArchiveQueries, "dashboard_stats", lambda self: pytest.fail("archive scan"))
        assert client.get("/").status_code == 200
    finally:
        assert app.extensions["legiview"]["shutdown"]()


def test_no_auth_fallback_or_archive_open_on_bad_configuration(protected_config, monkeypatch):
    for change in (
        {"LEGIVIEW_ACCESS_MODE": "standalone"}, {"LEGIVIEW_TRUST_PROXY": False},
        {"LEGIVIEW_SESSION_COOKIE_SECURE": False}, {"LEGIVIEW_URL_PREFIX": "/"},
        {"LEGIVIEW_PROXY_KEY_FILE": protected_config["LEGIVIEW_RECHECK_KEY_FILE"]},
        {"LEGIVIEW_PROXY_KEY_FILE": "relative.key"},
        {"USERMGR_ORIGIN": "http://archive.test"}, {"LEGIVIEW_ORIGIN": "https://other.test"},
        {"LEGIVIEW_ORIGIN": "https://archive.test/path"}, {"DEBUG": True},
    ):
        with pytest.raises(ValueError):
            create_app({**protected_config, **change})
    monkeypatch.setitem(sys.modules, "usermgr_client", None)
    with pytest.raises(ValueError, match="client"):
        create_app(protected_config)
    assert not protected_config["DATABASE_PATH"].exists()


@pytest.fixture
def site(protected_config, proxy_environment, proxy_headers, monkeypatch):
    import usermgr_client

    status = SimpleNamespace(active=True)
    monkeypatch.setattr(usermgr_client.Revalidator, "is_active", lambda self, actor: status.active)
    app = create_app(protected_config)
    client = app.test_client()
    client.environ_base.update(proxy_environment)
    state = app.extensions["legiview"]
    try:
        yield SimpleNamespace(
            client=client, app=app, runtime=state["runtime"], workers=state["workers"], status=status,
            admin=proxy_headers, user={**proxy_headers, "X-UserMgr-Role": "User"},
        )
    finally:
        assert state["shutdown"]()


def test_all_routes_have_explicit_roles_and_methods(site):
    rules = list(site.app.url_map.iter_rules())
    assert {r.endpoint for r in rules if "GET" in r.methods} == access.USER_READ | access.ADMIN_READ
    assert {r.endpoint for r in rules if "POST" in r.methods} == access.ADMIN_POST
    for rule in rules:
        assert rule.methods <= {"GET", "HEAD", "OPTIONS", "POST"}
        path = rule.rule.replace("<int:run_id>", "1")
        if rule.endpoint in access.ADMIN_READ:
            for method in ("GET", "HEAD"):
                assert site.client.open(path, headers=site.user, method=method).status_code == 403
        if rule.endpoint in access.ADMIN_POST:
            assert site.client.post(path, headers=site.user).status_code == 403
    assert site.runtime.collection.runs.list_runs() == []
    assert site.client.options("/documents", headers=site.admin).status_code == 403
    assert site.client.post("/documents", headers=site.admin).status_code == 405
    assert site.client.delete("/settings", headers=site.admin).status_code == 405


def test_unclassified_endpoint_is_closed_by_default(site):
    site.app.add_url_rule("/new", "new", lambda: "private", methods=["GET", "POST"])
    for headers in (site.admin, site.user):
        assert site.client.get("/new", headers=headers).status_code == 403
        assert site.client.post("/new", headers=headers).status_code == 403


def test_only_approved_proxy_and_current_grant_can_reach_backend(site):
    assert site.app.test_client().get("/", headers=site.admin).status_code == 403
    for path in ("/", "/static/app.css", "/health", "/exports/documents.csv", "/documents/1/file"):
        assert site.client.get(path).status_code == 403
        for key in ("X-LegiView-Proxy", "X-UserMgr-Id", "X-UserMgr-App", "X-UserMgr-Role",
                    "X-UserMgr-Session", "X-Forwarded-Proto", "X-Forwarded-Host"):
            headers = dict(site.admin)
            del headers[key]
            assert site.client.get(path, headers=headers).status_code == 403
    for name, value in (
        ("X-LegiView-Proxy", secrets.token_urlsafe(32)), ("X-UserMgr-Id", "username"),
        ("X-UserMgr-App", "legiview-search"), ("X-UserMgr-Role", "Manager"),
        ("X-UserMgr-Session", "legacy"), ("Authorization", "Bearer extra"),
        ("Host", "archive.test"), ("X-Forwarded-Proto", "http"),
    ):
        assert site.client.get("/", headers={**site.admin, name: value}).status_code == 403
    site.client.set_cookie("other", "secret", domain="archive.test")
    assert site.client.get("/", headers=site.admin).status_code == 403


def test_branded_html_errors_are_only_for_verified_browsers(site):
    for path, status in (("/settings", 403), ("/documents/999", 404)):
        denied = site.client.get(path, headers=site.user)
        assert denied.status_code == status and "Return to modules" in denied.text
        assert "Return to modules" not in site.client.get(path).text
    for path in ("/health", "/exports/operations.csv", "/documents/999/file"):
        assert "Return to modules" not in site.client.get(path, headers=site.user).text


def test_post_requires_exact_origin_token_and_current_binding(site):
    path = "/collect/bill"
    csrf = token(site.client.get(path, headers=site.admin))
    fields = {"session_key": "2026R1", "bill_id": "SB1501", "_csrf_token": csrf}
    for origin in ("https://archive.test", "", "null", "https://archive.test:7434"):
        headers = {**site.admin, "Origin": origin}
        assert site.client.post(path, headers=headers, data=fields).status_code == 403
    for bad in ("wrong", "á", [csrf, csrf]):
        data = {**fields, "_csrf_token": bad}
        assert site.client.post(path, headers=site.admin, data=data).status_code == 400
    assert site.client.post(path + "?bill_id=HJR11", headers=site.admin, data=fields).status_code == 400
    for key, value in (
        ("X-UserMgr-Session", secrets.token_urlsafe(32)),
        ("X-UserMgr-Id", "cd108e9b-26a4-4eb5-8ebb-b06adad1692d"),
    ):
        fields["_csrf_token"] = token(site.client.get(path, headers=site.admin))
        headers = {**site.admin, key: value}
        assert site.client.post(path, headers=headers, data=fields).status_code == 403
    assert site.runtime.collection.runs.list_runs() == []


def test_loss_at_commit_rolls_back_and_does_not_enqueue(site, monkeypatch):
    import usermgr_client

    path = "/collect/bill"
    fields = {"session_key": "2026R1", "bill_id": "SB1501",
              "_csrf_token": token(site.client.get(path, headers=site.admin))}
    checks = iter((True, False))
    monkeypatch.setattr(usermgr_client.Revalidator, "is_active", lambda self, actor: next(checks))
    assert site.client.post(path, headers=site.admin, data=fields).status_code == 403
    assert site.runtime.collection.runs.list_runs() == []
    assert site.workers.snapshot()["queued"] == 0


def test_long_sql_read_is_interrupted_on_access_loss(site, monkeypatch):
    # Advance only the guard's clock to force its first progress callback.
    ticks = iter(range(10000))
    monkeypatch.setattr(access, "monotonic", lambda: next(ticks))

    def totals(queries):
        with queries.database.connection() as connection:
            site.status.active = False
            connection.execute("""
                WITH RECURSIVE n(v) AS (VALUES(1) UNION ALL SELECT v+1 FROM n WHERE v<10000)
                SELECT SUM(v) FROM n
            """).fetchone()
            pytest.fail("The unauthorized query finished")

    monkeypatch.setattr(ArchiveQueries, "dashboard_stats", totals)
    assert site.client.get("/?summary=1", headers=site.user).status_code == 403


def test_refresh_preference_and_messages_do_not_cross_logins(site):
    run_id = site.runtime.collection.create_collect_bill_run("2026R1", "SB1501")
    path = f"/runs/{run_id}"
    csrf = token(site.client.get(path, headers=site.admin))
    fields = {"_csrf_token": csrf, "refresh_seconds": "613"}
    assert site.client.post(path, data=fields, headers=site.admin).status_code == 303
    assert 'data-refresh-seconds="613"' in site.client.get(path, headers=site.admin).text
    other = {**site.admin, "X-UserMgr-Session": secrets.token_urlsafe(32)}
    fresh = site.client.get(path, headers=other)
    assert 'data-refresh-seconds="15"' in fresh.text and token(fresh) != csrf
    assert site.client.post(path, data=fields, headers=other).status_code == 400
    frozen = site.runtime.collection.runs.get_run(run_id)["config_snapshot_json"]
    for header in ("X-UserMgr-Id", "X-UserMgr-Session", "X-LegiView-Proxy"):
        assert site.admin[header] not in frozen


def _seed(runtime):
    runtime.storage.upsert_session({
        "session_key": "2026R1", "source_session_id": "2026R1",
        "session_name": "Fixture Regular Session", "session_year": 2026,
    })
    bill = runtime.storage.upsert_bill({
        "session_key": "2026R1", "measure_id": "example", "measure_prefix": "SB",
        "measure_number": "1501", "bill_title": "Example Title",
    })
    document = runtime.storage.upsert_document({
        "bill_id": bill, "document_kind": "public_testimony", "source_entity_type": "PublicTestimony",
        "source_id": "1234", "title": "Example Testimony", "submitter": "Test Speaker",
        "canonical_download_url": "https://olis.oregonlegislature.gov/liz/2026R1/Downloads/1234",
    })
    relative = "2026R1/SB1501/public_testimony/1234/example.pdf"
    path = runtime.config.archive_root / relative
    path.parent.mkdir(parents=True)
    payload = b"%PDF-1.4\n" + b"% Example\n" * 100000 + b"trailer<</Root 1 0 R>>\n%%EOF\n"
    path.write_bytes(payload)
    runtime.storage.complete_document_download(
        document, local_relative_path=relative, downloaded_bytes=len(payload),
        mime_type="application/pdf", local_filename=path.name, remote_filename=path.name,
        advertised_bytes=len(payload), validation_status="valid", http_status=200,
    )
    return bill, document, relative, payload


def test_reader_browses_shared_archive_without_operational_data(site):
    bill, doc, relative, payload = _seed(site.runtime)
    for path in ("/", "/?summary=1", "/help", "/session-status", "/bills?q=SB1501",
                 f"/bills/{bill}", "/documents?submitter=Speaker", f"/documents/{doc}"):
        page = site.client.get(path, headers=site.user)
        assert page.status_code == 200 and "no-store" in page.headers["Cache-Control"]
        assert "https://archive.test/usermgr/account" in page.text
        assert "https://archive.test/usermgr/signout" in page.text
        assert relative not in page.text and "Disk free" not in page.text
        for admin_link in ("/settings", "/runs", "/inventory-backfill", "/collect/", "/operations"):
            assert f'href="/legiview{admin_link}' not in page.text
    for path in ("/exports/sessions.csv", "/exports/documents.csv?kind=public_testimony"):
        with site.client.get(path, headers=site.user) as export:
            assert export.status_code == 200 and "local_relative_path" not in export.text
            if "documents" in path:
                assert "Test Speaker" in export.text
    with site.client.get("/exports/documents.csv", headers=site.admin) as export:
        assert relative in export.text
    with site.client.get(f"/documents/{doc}/file", headers=site.user) as result:
        assert result.data == payload and result.headers["Content-Security-Policy"] == "sandbox"
    assert site.client.get("/health", headers=site.admin).get_json()["status"] == "ok"
    assert "Inventory Backfill" in site.client.get("/", headers=site.admin).text


@pytest.mark.parametrize("path", ["/exports/documents.csv", "/documents/1/file"])
def test_revalidation_interrupts_downloads_between_batches(site, path):
    _seed(site.runtime)
    with site.client.get(path, headers=site.user) as response:
        assert response.status_code == 200
        chunks = iter(response.response)
        assert next(chunks)
        site.status.active = False
        with pytest.raises(RuntimeError, match="Transfer interrupted"):
            next(chunks)


def _wait_for(condition):
    deadline = monotonic() + 5
    while not condition():
        assert monotonic() < deadline, "Timed out waiting for fixture worker"
        sleep(0.02)


def test_queued_and_running_work_require_live_grant_and_authorized_resume(site, monkeypatch):
    collection = site.runtime.collection
    started = threading.Event()

    def fake_execute(run_id, *, _already_claimed):
        assert _already_claimed
        started.set()
        _wait_for(lambda: collection.runs.should_abort_active_work(run_id))

    monkeypatch.setattr(collection, "execute_run", fake_execute)
    path = "/collect/bill"
    csrf = token(site.client.get(path, headers=site.admin))
    fields = {"session_key": "2026R1", "bill_id": "SB1501", "_csrf_token": csrf}
    assert site.client.post(path, headers=site.admin, data=fields).status_code == 303
    original = collection.runs.get_run(1)["requested_scope_json"]
    site.status.active = False
    site.workers.start(enqueue_existing=False)
    _wait_for(lambda: collection.runs.status(1) == "paused")
    assert not started.is_set()
    site.status.active = True
    assert site.client.post("/runs/1/resume", data=fields, headers=site.user).status_code == 403
    assert site.client.post("/runs/1/resume", data=fields, headers=site.admin).status_code == 403
    fields["_csrf_token"] = token(site.client.get(path, headers=site.admin))
    assert site.client.post("/runs/1/resume", data=fields, headers=site.admin).status_code == 303
    assert started.wait(3)
    site.status.active = False
    _wait_for(lambda: site.workers.snapshot()["active"] == 0)
    assert collection.runs.status(1) == "paused"
    assert collection.runs.get_run(1)["requested_scope_json"] == original


def test_protected_restart_holds_unbound_queue_and_recovers_active_run(site, protected_config, monkeypatch):
    collection = site.runtime.collection
    executed = []
    monkeypatch.setattr(type(collection), "execute_run", lambda self, run_id, **kw: executed.append(run_id))
    pending = collection.create_collect_bill_run("2026R1", "SB1501")
    running = collection.create_collect_bill_run("2026R1", "SB1502")
    assert collection.runs.claim_run(running)
    assert site.app.extensions["legiview"]["shutdown"]()
    app = create_app({**protected_config, "START_WORKER": True})
    state = app.extensions["legiview"]
    try:
        runs = state["runtime"].collection.runs
        assert runs.status(pending) == "paused" and runs.status(running) == "interrupted"
        assert not executed
        assert state["workers"].snapshot()["queued"] == state["workers"].snapshot()["active"] == 0
    finally:
        assert state["shutdown"]()


@pytest.mark.parametrize("action", ("start", "resolve"))
def test_sync_catalogue_rechecks_before_following_continuation(site, action):
    path = "/inventory-backfill"
    csrf = token(site.client.get(path, headers=site.admin))
    collection = site.runtime.collection
    calls = []

    def transport(url, headers, timeout):
        calls.append(url)
        site.status.active = False
        return 200, {}, b'{"value": [], "@odata.nextLink":"LegislativeSessions?page=2"}', url

    collection.odata.transport = transport
    result = site.client.post(path, data={"_csrf_token": csrf, "action": action}, headers=site.admin)
    assert result.status_code == 403 and len(calls) == 1
    assert collection.runs.list_runs() == []


def test_live_authorization_loss_during_real_session_collector_backoff(site):
    collection = site.runtime.collection
    calls = []
    started = threading.Event()
    waits = []

    def transport(url, headers, timeout):
        entity = urlsplit(url).path.rsplit("/", 1)[-1]
        calls.append(entity)
        if entity == "LegislativeSessions":
            data = {"value": [{"SessionKey": "2026R1", "SessionName": "Fixture",
                               "BeginDate": "2026-02-02T00:00:00"}]}
            return 200, {}, json.dumps(data).encode(), url
        assert entity == "Measures"
        return 429, {"Retry-After": "3600"}, b"", url

    def wait(seconds):
        waits.append(seconds)
        started.set()
        sleep(min(seconds, 0.1))

    collection.odata.transport = transport
    collection.odata.sleep = wait
    site.workers.start(enqueue_existing=False)
    path = "/collect/session"
    csrf = token(site.client.get(path, headers=site.admin))
    result = site.client.post(path, headers=site.admin, data={"session_key": "2026R1", "_csrf_token": csrf})
    assert result.status_code == 303 and started.wait(3)
    site.status.active = False
    _wait_for(lambda: site.workers.snapshot()["active"] == 0)
    run = collection.runs.get_run(1)
    assert run["status"] == "paused" and "authorization" in run["current_activity"]
    assert calls == ["LegislativeSessions", "Measures"] and max(waits) <= 0.25
    assert collection.runs.errors(1) == []
