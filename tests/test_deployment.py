from __future__ import annotations

from pathlib import Path
import runpy

import pytest
from flask import Flask, redirect, url_for

from olis_archive.deployment import (
    WebDeploymentConfig,
    apply_proxy_fix,
    normalize_url_prefix,
    parse_trusted_hosts,
    validate_production_web_config,
)


def test_url_prefix_normalization_accepts_root_and_canonicalizes_subpaths():
    assert normalize_url_prefix("") == "/"
    assert normalize_url_prefix("/") == "/"
    assert normalize_url_prefix(" legiview/ ") == "/legiview"
    assert normalize_url_prefix("//tools//legiview//") == "/tools/legiview"


@pytest.mark.parametrize(
    "value",
    (
        "https://example.test/legiview",
        "/legiview?mode=1",
        "/legiview#fragment",
        r"\legiview",
        "/../legiview",
    ),
)
def test_url_prefix_rejects_values_that_are_not_safe_path_prefixes(value: str):
    with pytest.raises(ValueError, match="URL path"):
        normalize_url_prefix(value)


def test_trusted_hosts_are_explicit_deduplicated_hostnames():
    assert parse_trusted_hosts("Archive.Local, archive.local, 10.0.0.8") == (
        "archive.local",
        "10.0.0.8",
    )
    with pytest.raises(ValueError, match="hostnames"):
        parse_trusted_hosts("https://archive.local")
    with pytest.raises(ValueError, match="exact hostnames"):
        parse_trusted_hosts(".example.com")
    with pytest.raises(ValueError, match="exact hostnames"):
        parse_trusted_hosts("*.example.com")


def test_proxy_mode_requires_a_persistent_secret():
    with pytest.raises(ValueError, match="LEGIVIEW_SECRET_KEY"):
        validate_production_web_config(
            {
                "LEGIVIEW_TRUST_PROXY": True,
                "LEGIVIEW_SECRET_KEY_CONFIGURED": False,
                "LEGIVIEW_TRUSTED_HOSTS_CONFIGURED": False,
                "LEGIVIEW_BIND_HOST": "127.0.0.1",
            }
        )
    validate_production_web_config(
        {
            "LEGIVIEW_TRUST_PROXY": False,
            "LEGIVIEW_SECRET_KEY_CONFIGURED": False,
        }
    )


def test_proxy_mode_requires_explicit_hosts_and_loopback_bind():
    with pytest.raises(ValueError, match="LEGIVIEW_TRUSTED_HOSTS"):
        validate_production_web_config(
            {
                "LEGIVIEW_TRUST_PROXY": True,
                "LEGIVIEW_SECRET_KEY_CONFIGURED": True,
                "LEGIVIEW_TRUSTED_HOSTS_CONFIGURED": False,
                "LEGIVIEW_BIND_HOST": "127.0.0.1",
            }
        )
    with pytest.raises(ValueError, match="loopback"):
        validate_production_web_config(
            {
                "LEGIVIEW_TRUST_PROXY": True,
                "LEGIVIEW_SECRET_KEY_CONFIGURED": True,
                "LEGIVIEW_TRUSTED_HOSTS_CONFIGURED": True,
                "LEGIVIEW_BIND_HOST": "0.0.0.0",
            }
        )


def test_web_deployment_config_scopes_cookie_and_keeps_explicit_hosts():
    deployment = WebDeploymentConfig(
        url_prefix="/legiview",
        trust_proxy=True,
        trusted_hosts=("archive.local",),
        secret_key="fixture-secret",
    )

    values = deployment.flask_config(bind_host="127.0.0.1")

    assert values["APPLICATION_ROOT"] == "/legiview"
    assert values["SESSION_COOKIE_NAME"] == "legiview_session"
    assert values["SESSION_COOKIE_PATH"] == "/legiview"
    assert values["TRUSTED_HOSTS"] == ["archive.local"]

    direct = WebDeploymentConfig().flask_config(bind_host="127.0.0.1")
    assert direct["TRUSTED_HOSTS"] == ["localhost", "127.0.0.1", "[::1]"]


def test_proxy_fix_honors_one_forwarded_prefix_and_direct_mode_ignores_it():
    def build(enabled: bool) -> Flask:
        app = Flask(__name__)
        app.secret_key = "fixture"

        @app.get("/")
        def index():
            return f'<a href="{url_for("next_page")}">next</a>'

        @app.get("/next")
        def next_page():
            return redirect(url_for("index"))

        apply_proxy_fix(app, enabled=enabled)
        return app

    headers = {
        "X-Forwarded-For": "192.0.2.10",
        "X-Forwarded-Host": "archive.local",
        "X-Forwarded-Proto": "http",
        "X-Forwarded-Prefix": "/legiview",
    }
    proxied = build(True).test_client()
    assert 'href="/legiview/next"' in proxied.get("/", headers=headers).text
    response = proxied.get("/next", headers=headers)
    assert response.headers["Location"] == "/legiview/"

    direct = build(False).test_client()
    assert 'href="/next"' in direct.get("/", headers=headers).text


def test_service_only_runs_protected_single_process_on_unix_socket(monkeypatch):
    deploy = Path(__file__).parents[1] / "deploy"
    config = str(deploy / "gunicorn.conf.py")
    for mode in ("", "standalone", "unknown"):
        monkeypatch.setenv("LEGIVIEW_ACCESS_MODE", mode)
        with pytest.raises(RuntimeError, match="usermgr"):
            runpy.run_path(config)
    monkeypatch.setenv("LEGIVIEW_ACCESS_MODE", "usermgr")
    monkeypatch.setenv("LEGIVIEW_WEB_THREADS", "4")
    values = runpy.run_path(config)
    assert values["bind"] == "unix:/run/legiview.sock"
    assert values["workers"] == 1 and not values["preload_app"]
    assert values["threads"] == 4 and values["worker_class"] == "gthread"
    assert values["accesslog"] is None
    monkeypatch.setenv("LEGIVIEW_WEB_THREADS", "0")
    with pytest.raises(RuntimeError, match="LEGIVIEW_WEB_THREADS"):
        runpy.run_path(config)


def test_socket_service_and_proxy_use_consistent_boundaries():
    deploy = Path(__file__).parents[1] / "deploy"
    unit = (deploy / "legiview.service").read_text(encoding="utf-8")
    listener = (deploy / "legiview.socket").read_text(encoding="utf-8")
    environment = (deploy / "legiview.env.example").read_text(encoding="utf-8")
    proxy = (deploy / "legiview.nginx.conf").read_text(encoding="utf-8")
    assert "User=legiview" in unit and "Group=legiview" in unit
    assert "WorkingDirectory=/opt/legiview" in unit
    assert "EnvironmentFile=/etc/legiview/service.env" in unit
    assert "Requires=legiview.socket" in unit
    assert "ListenStream=/run/legiview.sock" in listener
    assert "SocketGroup=www-data" in listener and "SocketMode=0660" in listener
    assert "LEGIVIEW_ACCESS_MODE=usermgr" in environment
    assert "LEGIVIEW_SESSION_COOKIE_SECURE=1" in environment
    assert "LEGIVIEW_URL_PREFIX=/legiview" in environment
    assert "proxy_pass http://unix:/run/legiview.sock:/;" in proxy
    assert "auth_request /_legiview_check;" in proxy
    assert "/internal/check/legiview;" in proxy
    assert "proxy_set_header Cookie $legiview_request_cookie;" in proxy
    assert "proxy_hide_header Set-Cookie;" in proxy
    assert "proxy_set_header X-Forwarded-Prefix /legiview;" in proxy
    assert "legiview-search" not in proxy
    assert "brad" not in (unit + listener + environment + proxy).casefold()
