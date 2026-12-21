"""Single-process Gunicorn configuration for LegiView.

LegiView intentionally owns one exclusive SQLite/archive mutation lock and one
in-process durable-run dispatcher.  More than one worker process is therefore
invalid; concurrency belongs in threads and LegiView's bounded source workers.
"""

from __future__ import annotations

import os


def _web_threads() -> int:
    try:
        value = int(os.environ.get("LEGIVIEW_WEB_THREADS", "4"))
    except ValueError as exc:
        raise RuntimeError("LEGIVIEW_WEB_THREADS must be an integer") from exc
    if not 1 <= value <= 16:
        raise RuntimeError("LEGIVIEW_WEB_THREADS must be between 1 and 16")
    return value


if os.environ.get("LEGIVIEW_ACCESS_MODE") != "usermgr":
    raise RuntimeError("The service requires LEGIVIEW_ACCESS_MODE=usermgr")

# The companion socket unit supplies the listener to Gunicorn. Never fall
# back to TCP if the service is started outside systemd.
bind = "unix:/run/legiview.sock"
umask = 0o077
workers = 1
threads = _web_threads()
worker_class = "gthread"
preload_app = False
accesslog = None
errorlog = "-"
capture_output = True
timeout = 120
graceful_timeout = 30
