"""Opt-in Linux test of the actual proxy, socket, encrypted UserMgr and LegiView."""

from contextlib import ExitStack, closing
from http.client import HTTPConnection, HTTPSConnection
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import Request

import pytest
from werkzeug.serving import make_server


pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.getenv("LEGIVIEW_TEST_GATEWAY") != "1",
    reason="Opt in with LEGIVIEW_TEST_GATEWAY=1 on an isolated Linux test host.",
)
ROOT = Path(__file__).resolve().parents[1]


def test_protected_gateway(monkeypatch):
    import pyotp
    from proxy.check import LOCAL, certificate, run_nginx, serve
    from usermgr import create_app
    from usermgr.apps import reserve
    from usermgr.auth import hasher
    from usermgr.store import Store, digest, keygen
    from usermgr_client import register_app

    monkeypatch.delenv("SSLKEYLOGFILE", raising=False)
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory()))
        certificate(stack, root)
        key = root / "private" / "usermgr.key"
        keygen(key)
        store = Store(root / "users" / "test.db", key)
        uid, _ = store.initialize("operator")
        password, secret = secrets.token_urlsafe(32), pyotp.random_base32()
        with store.transaction() as db:
            db.execute(
                "UPDATE users SET password=?,factor=?,invitation=NULL,expires=NULL WHERE id=?",
                (hasher.hash(password), secret, uid),
            )
            invite = reserve(db, "legiview", "/legiview/")

        def credential(name):
            path = root / name
            path.write_text(secrets.token_urlsafe(32), encoding="ascii")
            path.chmod(0o600)
            return path

        proxy, check = credential("proxy.key"), credential("recheck.key")
        (root / "proxy-key.conf").write_text(
            f'proxy_set_header X-LegiView-Proxy "{proxy.read_text()}";\n'
        )
        with ExitStack() as listeners:
            def port():
                sock = listeners.enter_context(socket.socket())
                sock.bind((LOCAL, 0))
                return sock.getsockname()[1]

            edge, app_port = port(), port()
            authority = f"{LOCAL}:{edge}"
            origin, console = "https://" + authority, f"https://{LOCAL}:{app_port}"
            monkeypatch.setenv("USERMGR_APP_PORTS", json.dumps({"/legiview/": app_port}))
            monkeypatch.setenv("USERMGR_RECHECK_HASHES", json.dumps({"legiview": digest(check.read_text())}))
            manager = make_server(LOCAL, 0, create_app(store, origin))
            upstream = serve(stack, manager)

        backend = root / "legiview.sock"
        site = (ROOT / "deploy/legiview.nginx.conf").read_text()
        site = site.replace("127.0.0.1:7443", f"{LOCAL}:{app_port}")
        site = site.replace("manager.example.invalid:7443", f"{LOCAL}:{app_port}")
        site = site.replace("server_name manager.example.invalid;", f"server_name {LOCAL};")
        site = site.replace("manager.example.invalid", authority)
        site = site.replace("127.0.0.1:5190", f"{LOCAL}:{upstream}")
        site = site.replace("/etc/nginx/usermgr/", "").replace("/etc/nginx/legiview/", "")
        site = site.replace("/run/legiview.sock", str(backend))
        (root / "site.conf").write_text(site + f"""
          server {{
            listen {authority} ssl;
            ssl_certificate fullchain.pem;
            ssl_certificate_key privkey.pem;
            location /usermgr/ {{
              proxy_pass http://{LOCAL}:{upstream};
              proxy_set_header Host $http_host;
              proxy_set_header X-Forwarded-Proto https;
            }}
            location / {{ return 404; }}
          }}
        """)
        # Use the shipped one-worker configuration and only disposable storage.
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("USERMGR_", "LEGIVIEW_", "GUNICORN_", "LISTEN_"))}
        env.update(
            LEGIVIEW_PROJECT_ROOT=str(root), LEGIVIEW_DATABASE_PATH=str(root / "data/app.db"),
            LEGIVIEW_ARCHIVE_ROOT=str(root / "archive"), LEGIVIEW_ACCESS_MODE="usermgr",
            LEGIVIEW_TRUST_PROXY="1", LEGIVIEW_SESSION_COOKIE_SECURE="1", LEGIVIEW_DEBUG="0",
            LEGIVIEW_URL_PREFIX="/legiview", LEGIVIEW_TRUSTED_HOSTS=LOCAL,
            USERMGR_ORIGIN=origin, LEGIVIEW_ORIGIN=console, LEGIVIEW_SECRET_KEY=secrets.token_hex(),
            LEGIVIEW_RECHECK_KEY_FILE=str(check), LEGIVIEW_PROXY_KEY_FILE=str(proxy),
            PYTHONDONTWRITEBYTECODE="1",
        )
        activate = shutil.which("systemd-socket-activate")
        launcher = []
        if activate:
            launcher = [activate, "-l", str(backend)]
            for name in env:
                if name.startswith("LEGIVIEW_") or name in {"USERMGR_ORIGIN", "PYTHONPATH", "SSL_CERT_FILE"}:
                    launcher.extend(["--setenv", name])
        process = stack.enter_context(subprocess.Popen(launcher + [
            sys.executable, "-B", "-m", "gunicorn", "--config", "deploy/gunicorn.conf.py",
            "--bind", "unix:" + str(backend), "app:app",
        ], cwd=ROOT, env=env))
        stack.callback(process.terminate)
        for _ in range(100):
            if backend.exists():
                break
            assert process.poll() is None
            time.sleep(0.05)
        with closing(HTTPConnection(LOCAL, timeout=10)) as direct:
            direct.sock = socket.socket(socket.AF_UNIX)
            direct.sock.settimeout(10)
            direct.sock.connect(str(backend))
            direct.request("GET", "/health", headers={
                "Host": f"{LOCAL}:{app_port}", "X-Forwarded-Host": f"{LOCAL}:{app_port}",
                "X-Forwarded-Proto": "https", "X-Forwarded-Prefix": "/legiview",
                "X-UserMgr-Role": "Admin", "X-UserMgr-Id": uid, "X-UserMgr-App": "legiview",
                "X-UserMgr-Session": secrets.token_urlsafe(32),
            })
            assert direct.getresponse().status == 403
        run_nginx(stack, root, edge)
        result = register_app(origin, "legiview", "LegiView", "/legiview/", invite)
        assert result["status"] == "pending"
        jar = CookieJar()

        def request(path, status, form=None, headers=None):
            url = (origin if path.startswith("/usermgr/") else console) + path
            req = Request(url, headers=headers or {})
            if form is not None:
                req.data = urlencode(form).encode()
                req.add_header("Content-Type", "application/x-www-form-urlencoded")
                req.add_unredirected_header("Origin", origin if url.startswith(origin + "/") else console)
            jar.add_cookie_header(req)
            with closing(HTTPSConnection(req.host, timeout=10)) as conn:
                conn.request(req.get_method(), req.selector, req.data, dict(req.header_items()))
                response = conn.getresponse()
                assert response.status == status, (path, status, response.status)
                jar.extract_cookies(response, req)
                return response.headers, response.read()

        def token(path):
            return re.search(rb'name="csrf" value="([^"]+)"', request(path, 200)[1])[1].decode()

        request("/legiview/", 403)
        request("/_legiview_check", 404)
        request("/legiview-search/", 404)
        request("/usermgr/login", 303, dict(csrf=token("/usermgr/login"), username="operator", password=password))
        request("/usermgr/login/code", 303, dict(csrf=token("/usermgr/login/code"), otp=pyotp.TOTP(secret).now()))
        csrf = token("/usermgr/")
        request("/usermgr/apps/legiview", 303, dict(csrf=csrf, action="approve"))
        launch = "/usermgr/launch/legiview"
        request(launch, 403)
        request("/legiview/", 401)
        html = {"Accept": "text/html"}
        assert request("/legiview/", 302, headers=html)[0]["Location"] == origin + launch
        request("/legiview/exports/documents.csv", 401, headers=html)
        request("/legiview/health", 401, headers=html)
        edit = "/usermgr/users/" + uid

        def grant(version, role=None):
            form = dict(csrf=csrf, action="save", version=version)
            if role:
                form.update(grant="legiview", role_legiview=role)
            request(edit, 303, form)

        grant(1, "User")
        assert request(launch, 303)[0]["Location"] == console + "/legiview/"
        spoof = {"X-UserMgr-Role": "Admin", "X-UserMgr-Id": "bogus",
                 "X-LegiView-Proxy": "spoof", "Authorization": "Bearer untrusted"}
        headers, page = request("/legiview/", 200, headers=spoof)
        assert b"Browse Measures" in page and b"Inventory Backfill" not in page
        cookie = headers["Set-Cookie"]
        assert cookie.startswith("legiview_session=")
        assert cookie.endswith("Path=/legiview/; Secure; HttpOnly; SameSite=Lax")
        assert len(headers.get_all("Set-Cookie")) == 1
        request("/legiview/static/console.css", 200)
        request("/legiview/exports/documents.csv", 200)
        request("/legiview/settings", 403, headers=spoof)
        request("/legiview/runs/1/resume", 403, {}, headers=spoof)
        grant(2, "Admin")
        request("/legiview/health", 200)
        page = request("/legiview/settings", 200)[1]
        form = dict(_csrf_token=re.search(rb'name="_csrf_token" value="([^"]+)"', page)[1].decode(),
                    archive_root="archive", request_timeout="30", inter_request_delay="0.25",
                    odata_worker_count="1", download_worker_count="2", html_request_concurrency="1",
                    minimum_free_space_gb="5")
        request("/legiview/settings", 400, {})
        assert request("/legiview/settings", 303, form)[0]["Location"].endswith("/legiview/settings")
        grant(3, "User")
        request("/legiview/settings", 403, form)
        grant(4)
        request("/legiview/", 403)
        grant(5, "Admin")
        request("/legiview/settings", 403, form)
        request("/legiview/", 200)
        request("/usermgr/logout", 303, dict(csrf=csrf))
        request("/legiview/", 401)
        manager.shutdown()
        manager.server_close()
        request("/legiview/", 500)
