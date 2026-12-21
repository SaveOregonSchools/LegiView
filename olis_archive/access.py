"""Web access boundary. No local accounts, grants or reusable login tokens."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
from time import monotonic
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from flask import Flask, abort, g, has_request_context, render_template, request, session
from werkzeug.exceptions import HTTPException
from werkzeug.wsgi import ClosingIterator

from .deployment import WebDeploymentConfig


APP_ID = "legiview"
MOUNT = "/legiview"
COOKIE = "legiview_session"
USER_READ = frozenset({
    "home", "bills", "bill_detail", "documents", "document_detail", "document_file",
    "session_status", "export_sessions", "export_documents", "help_page", "static",
})
ADMIN_READ = frozenset({
    "runs", "run_detail", "collect_bill", "collect_session", "inventory_backfill",
    "download_archive", "retry_failures", "operations", "export_operations", "health", "settings",
})
ADMIN_POST = frozenset({
    "run_detail", "pause_run", "cancel_run", "resume_run", "collect_bill",
    "collect_session", "inventory_backfill", "download_archive", "retry_failures", "settings",
})


def _key_file(path: Path) -> str:
    if (not path.is_absolute() or not path.is_file()
            or (os.name == "posix" and path.stat().st_mode & 0o077)):
        raise ValueError
    value = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        raise ValueError
    return value


def _origin(value: str) -> str:
    if (not re.fullmatch(r"https://[a-z0-9][a-z0-9.-]*(?::[1-9][0-9]{0,4})?", value)
            or urlsplit(value).port == 443):
        raise ValueError
    return value


class Gateway:
    """The socket and independent proxy key pin the hop supplying the four headers."""

    def __init__(self, settings: Mapping[str, Any], deployment: WebDeploymentConfig):
        try:
            from usermgr_client import Revalidator, trusted_session
        except ImportError:
            raise ValueError("Install the session-aware UserMgr client for usermgr mode.") from None
        try:
            self.manager = _origin(settings["USERMGR_ORIGIN"])
            self.origin = _origin(settings["LEGIVIEW_ORIGIN"])
            host = urlsplit(self.origin).hostname
            if (urlsplit(self.manager).hostname != host or deployment.trusted_hosts != (host,)):
                raise ValueError
            self._proxy = _key_file(Path(settings["LEGIVIEW_PROXY_KEY_FILE"]))
            key = _key_file(Path(settings["LEGIVIEW_RECHECK_KEY_FILE"]))
            if len({key, self._proxy, deployment.secret_key}) != 3:
                raise ValueError
            self._parse = trusted_session
            self._checker = Revalidator(self.manager, APP_ID, key)
        except (KeyError, TypeError, ValueError, OSError):
            raise ValueError(
                "Check UserMgr and LegiView HTTPS origins, trusted hostname and separate private keys."
            ) from None

    def active(self, actor) -> bool:
        try:
            return self._checker.is_active(actor) is True
        except Exception:
            return False

    def authenticate(self):
        headers = request.headers
        peer = request.environ.get("gunicorn.socket")
        original = request.environ.get("werkzeug.proxy_fix.orig", {})
        authority = self.origin.removeprefix("https://")
        if (not hasattr(socket, "AF_UNIX") or getattr(peer, "family", None) != socket.AF_UNIX
                or not secrets.compare_digest(headers.get("X-LegiView-Proxy", "").encode(), self._proxy.encode())
                or original.get("HTTP_HOST") != authority
                or headers.get("X-Forwarded-Host") != authority
                or headers.get("X-Forwarded-Proto") != "https" or not request.is_secure
                or headers.get("X-Forwarded-Prefix") != MOUNT or request.script_root != MOUNT
                or request.host != authority or "Authorization" in headers
                or set(request.cookies) - {COOKIE} or len(request.cookies.getlist(COOKIE)) > 1):
            abort(403)
        actor = self._parse(headers, APP_ID)
        if actor is None or not self.active(actor):
            session.clear()
            abort(403)
        return actor

    def capture_job_check(self) -> Callable[[], bool]:
        # Keep only the immutable binding in memory. Never copy a request context,
        # session cookie, user ID or key into durable run data.
        actor = g.actor
        if actor.role != "Admin" or request.method != "POST":
            abort(403)
        return lambda: self.active(actor)

    def request_canceled(self) -> bool:
        # Latch a denial even if the next probe succeeds after a transient loss.
        if not g.get("access_lost") and self.active(g.actor):
            return False
        g.access_lost = True
        session.clear()
        return True

    def check_commit(self) -> None:
        if has_request_context() and self.request_canceled():
            abort(403)

    def guard_query(self, connection: sqlite3.Connection) -> None:
        if not has_request_context():
            return
        actor = g.actor
        due = monotonic() + 1

        def interrupted():
            nonlocal due
            if monotonic() < due:
                return False
            if not self.active(actor):
                g.access_lost = True
                return True
            due = monotonic() + 1
            return False

        connection.set_progress_handler(interrupted, 10000)


def configured_gateway(
    supplied: Mapping[str, Any], deployment: WebDeploymentConfig, *, debug: bool
) -> Gateway | None:
    """Validate the entire web boundary before locking or opening the archive."""
    settings = {**os.environ, **supplied}
    mode = settings.get("LEGIVIEW_ACCESS_MODE")
    if mode == "standalone":
        if deployment.trust_proxy or deployment.url_prefix != "/" or deployment.trusted_hosts:
            raise ValueError("Standalone requires direct loopback, root path and no trusted proxy hosts.")
        return None
    if mode != "usermgr":
        raise ValueError("Set LEGIVIEW_ACCESS_MODE explicitly to standalone or usermgr.")
    if (not deployment.trust_proxy or not deployment.session_cookie_secure
            or deployment.url_prefix != MOUNT or debug):
        raise ValueError(
            "UserMgr requires a trusted proxy, secure cookie, /legiview prefix and debug disabled."
        )
    return Gateway(settings, deployment)


def _local_only() -> None:
    if not re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", request.host):
        abort(400)
    if request.remote_addr not in {"127.0.0.1", "::1"} or any(
        key.lower().startswith(("x-forwarded-", "x-usermgr-", "x-legiview-", "forwarded"))
        for key in request.headers.keys()
    ):
        abort(403)


def _bind(actor) -> None:
    # A signed cookie is visible to its holder. Store no raw UUID or session ID.
    fields = (actor.user_id, actor.app_id, actor.session_id, actor.role)
    binding = sha256("\0".join(fields).encode()).hexdigest()
    if session.get("binding") != binding:
        session.clear()
        if request.method == "POST":
            abort(403, description="This form has expired. Reload to continue.")
        session["binding"] = binding


def _checked_stream(source, gateway: Gateway, actor):
    """Revalidate the header and bounded batches without a TLS call per CSV row."""
    batch = []
    size = 0
    due = monotonic() + 1
    for index, part in enumerate(source):
        batch.append(part.encode() if isinstance(part, str) else part)
        size += len(part)
        if index == 0 or len(batch) >= 256 or size >= 512 * 1024 or monotonic() >= due:
            if not gateway.active(actor):
                raise RuntimeError("Transfer interrupted. Reload and retry.")
            yield b"".join(batch)
            batch.clear()
            size = 0
            due = monotonic() + 1
    if batch:
        if not gateway.active(actor):
            raise RuntimeError("Transfer interrupted. Reload and retry.")
        yield b"".join(batch)


def install_access(app: Flask, gateway: Gateway | None) -> None:
    app.config.update(
        LEGIVIEW_ACCESS_MODE="usermgr" if gateway else "standalone",
        SESSION_COOKIE_NAME=COOKIE,
        SESSION_COOKIE_PATH=MOUNT + "/" if gateway else "/",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_DOMAIN=None,
    )
    if not gateway:
        # Werkzeug versions that split trusted names on the first colon
        # cannot compare [::1] correctly. Require exact local host literals
        # and a loopback peer in _local_only on every standalone request.
        app.config["TRUSTED_HOSTS"] = None
    else:
        app.config["DEBUG"] = False

    @app.before_request
    def authorize() -> None:
        if gateway:
            g.actor = gateway.authenticate()
            g.is_admin = g.actor.role == "Admin"
        else:
            _local_only()
            g.actor = None
            g.is_admin = True
        if gateway and request.endpoint != "static":
            _bind(g.actor)
        g.verified = True
        if request.endpoint is None:
            return  # Flask's 404/405, only after checking the caller
        if request.method in {"GET", "HEAD"}:
            if request.endpoint not in USER_READ and not (g.is_admin and request.endpoint in ADMIN_READ):
                abort(403)
        elif request.method != "POST" or not g.is_admin or request.endpoint not in ADMIN_POST:
            abort(403)
        if request.method == "POST":
            origin = request.headers.get("Origin")
            expected = gateway.origin if gateway else request.host_url.rstrip("/")
            if (gateway or origin is not None) and origin != expected:
                abort(403)
            if gateway and (request.args or request.mimetype not in {
                "application/x-www-form-urlencoded", "multipart/form-data"
            } or request.files):
                abort(400)

    @app.context_processor
    def access_context():
        return {
            "is_admin": g.get("is_admin", False),
            "role": g.actor.role if g.get("actor") else "Admin",
            "manager": gateway.manager if gateway else None,
        }

    @app.errorhandler(HTTPException)
    def page_error(error):
        messages = {
            400: "The request was invalid. Reload the page and try again.",
            403: "Your current access does not allow this action.",
            404: "The requested page or archive record is unavailable.",
            405: "This page does not support that request method.",
            413: "The submitted form was too large.",
        }
        if (not g.get("verified") or g.get("access_lost") or error.code not in messages
                or request.path.startswith(("/health", "/exports/", "/static/"))
                or request.path.endswith("/file")
                or request.accept_mimetypes.best_match(["text/html", "application/json"]) == "application/json"):
            return error
        response = error.get_response()
        message = messages[error.code]
        if error.description == "The form security token is missing or invalid.":
            message = error.description + " Reload the page and try again."
        g.html_error = True
        response.set_data(render_template("error.html", status=error.code, message=message))
        return response

    if not gateway:
        return

    @app.errorhandler(sqlite3.OperationalError)
    def database_failure(error):
        if g.get("access_lost"):
            session.clear()
            return "Access expired. Reload to continue.", 403
        raise error

    @app.after_request
    def authorized_response(response):
        actor = g.get("actor")
        if actor and (response.status_code < 400 or g.get("html_error")):
            if g.get("access_lost") or not gateway.active(actor):
                response.close()
                session.clear()
                response = app.response_class("Access expired. Reload to continue.", status=403)
            elif response.is_streamed and request.method != "HEAD" and request.endpoint != "static":
                source = response.response
                response.response = ClosingIterator(
                    _checked_stream(source, gateway, actor), getattr(source, "close", None)
                )
        response.headers.update({
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "same-origin",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
        })
        # Preserve the stricter sandbox on archived, untrusted documents.
        response.headers.setdefault(
            "Content-Security-Policy",
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'; "
            "script-src 'self'; connect-src 'self'; img-src 'self' data:",
        )
        return response
