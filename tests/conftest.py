from pathlib import Path
import secrets
import socket
from types import SimpleNamespace

import pytest


@pytest.fixture
def fixture_dir() -> Path:
    return Path(__file__).parent / "fixtures"


@pytest.fixture
def protected_config(tmp_path, monkeypatch):
    """Synthetic Unix socket, hostname and private keys. No real services."""
    pytest.importorskip("usermgr_client", reason="Install the reviewed UserMgr client")
    monkeypatch.delenv("SSLKEYLOGFILE", raising=False)
    if not hasattr(socket, "AF_UNIX"):
        monkeypatch.setattr(socket, "AF_UNIX", 1, raising=False)
    proxy, recheck = tmp_path / "proxy.key", tmp_path / "recheck.key"
    for path in (proxy, recheck):
        path.write_text(secrets.token_urlsafe(32), encoding="ascii")
        path.chmod(0o600)
    return {
        "TESTING": True,
        "START_WORKER": False,
        "PROJECT_ROOT": tmp_path,
        "DATABASE_PATH": tmp_path / "data" / "legiview.sqlite3",
        "ARCHIVE_ROOT": tmp_path / "archive",
        "MINIMUM_FREE_SPACE_BYTES": 0,
        "INTER_REQUEST_DELAY": 0,
        "LEGIVIEW_ACCESS_MODE": "usermgr",
        "LEGIVIEW_SECRET_KEY": secrets.token_hex(32),
        "LEGIVIEW_TRUST_PROXY": True,
        "LEGIVIEW_URL_PREFIX": "/legiview",
        "LEGIVIEW_TRUSTED_HOSTS": ["archive.test"],
        "LEGIVIEW_SESSION_COOKIE_SECURE": True,
        "USERMGR_ORIGIN": "https://archive.test",
        "LEGIVIEW_ORIGIN": "https://archive.test:7433",
        "LEGIVIEW_PROXY_KEY_FILE": proxy,
        "LEGIVIEW_RECHECK_KEY_FILE": recheck,
    }


@pytest.fixture
def proxy_headers(protected_config):
    return {
        "Host": "archive.test:7433",
        "X-Forwarded-For": "192.0.2.25",
        "X-Forwarded-Host": "archive.test:7433",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Prefix": "/legiview",
        "Origin": protected_config["LEGIVIEW_ORIGIN"],
        "X-LegiView-Proxy": protected_config["LEGIVIEW_PROXY_KEY_FILE"].read_text("ascii"),
        "X-UserMgr-App": "legiview",
        "X-UserMgr-Role": "Admin",
        "X-UserMgr-Id": "42fa78ba-715c-4803-ba78-d96bc2bb60d9",
        "X-UserMgr-Session": secrets.token_urlsafe(32),
    }


@pytest.fixture
def proxy_environment(protected_config):
    return {"gunicorn.socket": SimpleNamespace(family=socket.AF_UNIX)}

