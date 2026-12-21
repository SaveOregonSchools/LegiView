"""Exercise both Flask apps, the real client and an isolated SQLCipher store.

Requires the UserMgr server source and dependencies in addition to its client.
The only transports here are in-process Flask test clients.
"""

from io import BytesIO
import re
import secrets
from types import SimpleNamespace

import pytest

from olis_archive import create_app

pytest.importorskip("sqlcipher3", reason="Requires the separate UserMgr server dependencies")
usermgr = pytest.importorskip("usermgr", reason="Requires the separate UserMgr server")
import pyotp
import usermgr_client
from usermgr import auth, recheck
from usermgr.store import Store, digest, keygen


HOST = "archive.test"
MANAGER = "https://" + HOST
APP_PATH = "/legiview/"


def submit(client, route, **data):
    cookie = client.get_cookie(usermgr.SCOPED_COOKIE, domain=HOST, path="/usermgr/")
    return client.post(
        "/usermgr/" + route, headers={"Origin": MANAGER},
        data={"csrf": digest("form/" + cookie.value), **data},
    )


def invitation(response):
    assert response.status_code == 200
    return re.search(r'<code class="secret">([^<]+)', response.text)[1]


def enroll(client, username, code):
    assert client.get("/usermgr/activate").status_code == 200
    assert submit(client, "activate", username=username, code=code).status_code == 303
    page = client.get("/usermgr/setup?two_step=1")
    factor = pyotp.TOTP(re.search(r'id="factor">([^<]+)', page.text)[1])
    password = secrets.token_urlsafe(24)
    response = submit(client, "setup", password=password, repeat=password, otp=factor.now())
    assert response.status_code == 303
    return password, factor


def check(browser):
    # A dedicated app port receives only the matching path cookie. The
    # internal check runs at the manager origin with the exact original URI.
    cookie = browser.get_cookie(usermgr.SCOPED_COOKIE, domain=HOST, path=APP_PATH)
    return browser.application.test_client(use_cookies=False).get(
        "/internal/check/legiview",
        headers={"X-Original-URI": APP_PATH,
                 "Cookie": f"{usermgr.SCOPED_COOKIE}={cookie.value if cookie else ''}"},
    )


def identity(browser):
    response = check(browser)
    assert response.status_code == 204
    return {name: value for name, value in response.headers if name.startswith("X-UserMgr-")}


@pytest.fixture
def sites(protected_config, proxy_environment, tmp_path, monkeypatch):
    key = tmp_path / "keys" / "master.key"
    keygen(key)
    store = Store(tmp_path / "accounts" / "test.db", key)
    _, code = store.initialize("operator")
    service_key = tmp_path / "credentials" / "app.key"
    monkeypatch.setenv("USERMGR_RECHECK_HASHES", recheck.issue_key("legiview", service_key))
    monkeypatch.setenv("USERMGR_APP_PORTS", '{"/legiview/":7433,"/legiview-search/":7434}')
    manager = usermgr.create_app(store, MANAGER)
    manager.config.update(TESTING=True, SERVER_NAME=HOST, PREFERRED_URL_SCHEME="https")

    class LocalTransport:
        unavailable = False

        def __init__(self, host, port, *, timeout, context):
            assert (host, port) == (HOST, 443) and timeout and context.check_hostname

        def request(self, method, path, body, headers):
            if self.unavailable:
                raise TimeoutError
            assert method == "POST" and path in ("/usermgr/api/register", "/usermgr/api/revalidate")
            result = manager.test_client(use_cookies=False).post(path, headers=headers, data=body)
            self.response = SimpleNamespace(
                status=result.status_code, getheader=result.headers.get, read=BytesIO(result.data).read,
            )

        def getresponse(self):
            return self.response

        def close(self):
            pass

    monkeypatch.setattr(usermgr_client, "HTTPSConnection", LocalTransport)
    operator = manager.test_client()
    enroll(operator, "operator", code)
    app = create_app({**protected_config, "LEGIVIEW_RECHECK_KEY_FILE": service_key})
    console = app.test_client()
    console.environ_base.update(proxy_environment)
    try:
        yield manager, operator, console, LocalTransport
    finally:
        assert app.extensions["legiview"]["shutdown"]()


def test_registration_login_grant_changes_and_logout(sites, proxy_headers, monkeypatch):
    manager, operator, console, transport = sites
    token = invitation(submit(operator, "apps", method="token", app_id="legiview", path=APP_PATH))
    assert usermgr_client.register_app(MANAGER, "legiview", "LegiView", APP_PATH, token) == {
        "app_id": "legiview", "name": "LegiView", "path": APP_PATH, "status": "pending",
    }
    with pytest.raises(usermgr_client.RegistrationError):
        usermgr_client.register_app(MANAGER, "legiview", "LegiView", APP_PATH, token)
    assert check(operator).status_code == 403
    assert submit(operator, "apps/legiview", action="approve").status_code == 303
    assert operator.get("/usermgr/launch/legiview").status_code == 403
    first, second = manager.test_client(), manager.test_client()
    assert check(first).status_code == 401
    invite = invitation(submit(operator, "users/new", username="reader", grant="legiview"))
    password, factor = enroll(first, "reader", invite)
    assert first.get("/usermgr/launch/legiview").location == MANAGER + ":7433/legiview/"
    initial = identity(first)
    assert initial["X-UserMgr-Role"] == "User"
    assert first.get_cookie(usermgr.SCOPED_COOKIE, domain=HOST, path="/legiview-search/") is None

    def visit(actor, path="/"):
        return console.get(path, headers={**proxy_headers, **actor})

    assert visit(initial).status_code == 200
    assert visit(initial, "/settings").status_code == 403
    assert visit({**initial, "X-UserMgr-Role": "Admin"}, "/settings").status_code == 403
    assert second.get("/usermgr/login").status_code == 200
    later = auth.now() + 30
    monkeypatch.setattr(auth, "now", lambda: later)
    challenge = submit(second, "login", username="reader", password=password, app="legiview")
    assert challenge.location == "/usermgr/login/code"
    assert check(second).status_code == 401
    assert submit(second, "login/code", otp=factor.at(later)).status_code == 303
    current = identity(second)
    assert initial["X-UserMgr-Id"] == current["X-UserMgr-Id"]
    assert initial["X-UserMgr-Session"] != current["X-UserMgr-Session"]
    assert first.get("/usermgr/signout").status_code == 200
    assert submit(first, "logout").status_code == 303
    assert check(first).status_code == 401 and visit(initial).status_code == 403
    assert visit(current).status_code == 200
    edit = "users/" + current["X-UserMgr-Id"]
    promote = submit(operator, edit, version=2, action="save", grant="legiview", role_legiview="Admin")
    assert promote.status_code == 303
    admin = identity(second)
    assert visit(current).status_code == 403 and visit(admin, "/settings").status_code == 200
    transport.unavailable = True
    assert visit(admin, "/health").status_code == 403
    transport.unavailable = False
    assert submit(operator, edit, version=3, action="save").status_code == 303
    assert check(second).status_code == 403 and visit(admin).status_code == 403
    assert submit(operator, edit, version=4, action="save", grant="legiview").status_code == 303
    restored = identity(second)
    assert visit(restored).status_code == 200 and visit(current).status_code == 403
    monkeypatch.setattr(recheck, "now", lambda: later + usermgr.IDLE + 1)
    assert visit(restored).status_code == 403
