# Protected Ubuntu installation

Use this procedure for a **fresh** protected installation. Existing archives require
the [migration, backup and rollback checklist](migration.md) first. Preserve private
network restrictions. Never start a candidate server with production data for a test.

Use a supported Python 3.11+ environment for LegiView, a separate working UserMgr
installation with the four-header session interface, and a reviewed client wheel.
The example uses the fictional manager origin `https://manager.example.invalid`
and a dedicated private HTTPS listener on the same host at port `7443`.
Substitute your verified values consistently. See the [UserMgr integration guide](https://github.com/SaveOregonSchools/UserMgr/blob/main/docs/integration.md),
[Nginx authorization module](https://nginx.org/en/docs/http/ngx_http_auth_request_module.html)
and [Gunicorn deployment guide](https://docs.gunicorn.org/en/stable/deploy.html).

## 1. Prepare the host and test a clean release

These fresh-host commands assume an administrator shell, a private server, an
existing correctly restricted Nginx installation and a reviewed release. Install
Nginx separately if needed. Keep access closed until authorization checks pass.

```sh
apt update
apt install --yes ca-certificates curl git iproute2 python3 python3-venv
nginx -V 2>&1 | grep -- --with-http_auth_request_module
useradd --system --home-dir /opt/legiview --shell /usr/sbin/nologin legiview
umask 0022
git clone --branch main https://github.com/SaveOregonSchools/LegiView /opt/legiview
cd /opt/legiview
git rev-parse HEAD
# Verify this is the reviewed revision before continuing.
python3 -m venv .venv
export USERMGR_CLIENT_URL=file:///private/wheels/usermgr_client-1.0.0-py3-none-any.whl
.venv/bin/python -m pip install '.[server,test]' -r requirements-usermgr.txt
.venv/bin/python -m pip check
.venv/bin/python -c 'from usermgr_client import Revalidator, register_app, trusted_session'
sudo -u legiview .venv/bin/python -B -m pytest -q -p no:cacheprovider
```

Build the client with `python -m pip wheel --no-deps --wheel-dir /private/wheels /path/to/build-copy-of-UserMgr`
in a separate build environment. Verify the artifact and use its actual file URI.
Keep the manager application, database and encryption key out of the LegiView
environment. The [test instructions](access.md#verification) cover the separate
encrypted manager and proxy exercise.

## 2. Prepare private configuration

Keep code, the virtual environment and units root-owned. The service needs write
access to its own data and archive, including the parent directory of the SQLite
file for its lock and sidecars. The unit protects home directories. Use locations
outside them.

```sh
cd /opt/legiview
install -d -o legiview -g legiview -m 0750 data archive
install -d -o root -g legiview -m 0750 /etc/legiview
install -d -o root -g root -m 0700 /etc/nginx/legiview
install -o root -g root -m 0600 deploy/legiview.env.example /etc/legiview/service.env
```

Edit the private service file. Match `USERMGR_ORIGIN`, `LEGIVIEW_ORIGIN` and the
single hostname in `LEGIVIEW_TRUSTED_HOSTS`. Omit paths, trailing slashes and
default port 443. Keep `LEGIVIEW_ACCESS_MODE=usermgr`, `LEGIVIEW_URL_PREFIX=/legiview`,
proxy trust and secure cookies enabled, and debugging disabled. Replace
`LEGIVIEW_SECRET_KEY` with an independent persistent random value generated
with `secrets.token_hex(32)`. Keep TLS key logging disabled.

Use the following once in a private root shell for the new **ingress** key.
The app and Nginx need the same value. Never print the installed include or
publish a full `nginx -T` dump.

```sh
umask 0077
python3 - <<'PY'
from pathlib import Path
import secrets, shutil
key = secrets.token_urlsafe(32)
path = Path('/etc/legiview/proxy.key')
with path.open('x') as f:
    f.write(key + '\n')
shutil.chown(path, user='legiview', group='legiview')
with open('/etc/nginx/legiview/proxy-key.conf', 'x') as f:
    f.write(f'proxy_set_header X-LegiView-Proxy "{key}";\n')
PY
umask 0022
```

Generate a **different** recheck credential in a new private directory with
mode 0700 using the manager's server environment. This is an operator action,
separate from app startup.

```sh
python -m usermgr recheck-key legiview /private/new/legiview-recheck.key
install -o legiview -g legiview -m 0600 /private/new/legiview-recheck.key /etc/legiview/recheck.key
```

Protect the original through the approved secret store. Merge the printed
`legiview` digest into `USERMGR_RECHECK_HASHES` and the mapping
`"/legiview/":7443` into `USERMGR_APP_PORTS` on UserMgr. Preserve every existing
entry. Use single quotes around each complete JSON object in a systemd environment
file. Changing cookie modes affects other applications. Coordinate the manager
restart, preserve the live encrypted database and verify sibling access and
existing logins before continuing.

## 3. Restrict the backend and configure HTTPS

The [socket](../deploy/legiview.socket) gives only root and the trusted Nginx
group access to the listener. Match the actual worker group. Never add the
proxy account to the archive group. The [service](../deploy/legiview.service)
runs one Gunicorn worker with threads, one mutation lock and one dispatcher.
Do not use reload, preloading, overlapping processes or a second TCP listener.

```sh
cd /opt/legiview
install -m 0644 deploy/legiview.socket deploy/legiview.service /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/legiview.socket /etc/systemd/system/legiview.service
systemctl daemon-reload
systemctl enable --now legiview.socket legiview.service
systemctl status legiview.socket legiview.service
ss -lx | grep legiview
```

Adapt [legiview.nginx.conf](../deploy/legiview.nginx.conf) in a private copy loaded
once under `http {}`. It assumes TLS termination on a private loopback address.
Set the certificate, exact authority including the app port, manager authority
and internal UserMgr destination. For an existing private TLS terminator, use
its protected loopback hop with strict peer, HTTPS and public Host checks and
retain all installation-specific access controls. Do not trust a public forwarded
header or expose the internal check, secret include or Unix socket.

Keep `location ^~ /legiview/` protected including the root, files, assets, exports
and health. Keep the trailing slash on the socket proxy target and
`X-Forwarded-Prefix /legiview`. The auth subrequest receives the original URI and
browser cookie. Only verified identity headers, an allowlisted signed app cookie
and necessary request headers reach LegiView. Never pass raw Authorization,
SSO cookies or caller-supplied identity to the app. Disable caching and logging
of query strings, credentials and headers. Audit sibling origins and remove old
backend routes **before** granting access. Cookies can cross HTTPS ports.

Validate with `nginx -t` before a controlled reload. Use the manager's actual
HTTPS origin from the backend to check certificate trust and recheck reachability.
Keep the candidate listener restricted to approved testers.

## 4. Register, verify and grant

1. In UserMgr's App registry verify that ID `legiview`, display name **LegiView**
   and path `/legiview/` are available. Leave LegiView Search unchanged. Invite the
   exact ID and path. If already registered, verify the existing record instead.
2. In a private terminal run the standard client within the invitation window.

   ```sh
   /opt/legiview/.venv/bin/python -m usermgr_client \
     --origin https://manager.example.invalid --app-id legiview --name LegiView --path /legiview/
   ```

   Enter the one-time token only at the hidden prompt. Check the registry before
   retrying an uncertain submission. Approve the correct pending record with no
   grants. The service never registers itself.
3. Test anonymous requests, an unassigned login, and separate User and Admin
   grants against the [matrix](access.md). Anonymous browser navigation should
   redirect to the manager launch page. Anonymous API, file, static and CSV
   requests must stay denied. Check prefix-safe links, role display, account,
   sign-out and loss of access. Test disruptive failures and operations only in
   isolation. Verify a sibling grant gives no LegiView access.
4. Confirm `/legiview/health` through the authorized Admin path. Review
   `journalctl -u legiview.service` privately. Assign only explicitly authorized
   grants after sign-off. Maintain existing network restrictions.

## Service maintenance

Stop both `legiview.socket` and `legiview.service` during offline maintenance to
prevent reactivation. Quiesce work first. Preserve the environment, credentials,
archive marker, paths and ownership across release changes. Follow the
[migration checklist](migration.md) for upgrades and rollback. Keep the
single-writer lock and existing recovery controls intact.
