# Research Console and permissions

LegiView has a single shared archive. Pick an explicit web mode before starting the app.
An invalid or missing mode stops startup before opening the database.

| Mode | Intended use | Capabilities |
| --- | --- | --- |
| `standalone` | Trusted personal computer, direct loopback only | Full console, no login or UserMgr installation. Anyone who can access that listener can administer the archive. |
| `usermgr` | Restricted proxy and HTTPS | UserMgr is the only identity provider. Require a valid session and a separate, active grant for `legiview`. |

The standalone example uses `127.0.0.1:5055`, prefix `/` and no forwarded headers.
Leave proxy trust off and public trusted hosts unset. Never publish the desktop
listener, forward it or use it for outage recovery. Protected installations use
[the server configuration](linux_nginx.md). Both modes validate form CSRF tokens.

## Web permissions

The [route policy](../olis_archive/access.py) checks the endpoint and HTTP method
before invoking a handler. Routes below omit the protected `/legiview` prefix.
GET permissions include HEAD. New routes are closed until explicitly listed.

| Resource | User | Admin |
| --- | --- | --- |
| `/`, `/?summary=1`, `/help`, `/static/*` | Read research directory, totals, sources, assets | Also see operations, recent runs and disk free |
| `/session-status`, `/bills`, `/bills/<id>`, `/documents`, `/documents/<id>` | Read and filter the shared archive | Also see administrative controls and diagnostics |
| `/documents/<id>/file` | View a registered, validated file | Same |
| `/exports/sessions.csv`, `/exports/documents.csv` | Read data and provenance, omit local paths | Full existing exports |
| `/operations`, `/exports/operations.csv`, `/health`, `/runs` | Denied | Read operational data |
| `/inventory-backfill`, `/download-archive`, `/collect/bill`, `/collect/session`, `/retry-failures`, `/settings`, `/runs/<id>` | Denied | GET and POST, including discovery, preview, launch, settings and refresh preference |
| `/runs/<id>/pause`, `/runs/<id>/cancel`, `/runs/<id>/resume` | Denied | POST only |

An Admin grant in another app or UserMgr management authority alone grants no
LegiView access. LegiView Search has a separate registration, path, index and grant.
Keep the operating-system account, CLI, archive and SQLite files private. Local CLI
maintenance retains its existing OS permissions and exclusive writer lock.
Do not expose CLI commands through a proxy, scheduled UI or user shell.

## Identity and work

UserMgr supplies the verified UUID, application, role and login/grant session ID.
The proxy takes them only from its internal check. The app checks the Unix socket,
ingress secret, public origin and prefix, parses the four headers with the
standard client and revalidates the grant over verified HTTPS. External clients
cannot choose the forwarded identity. Sign-in, MFA, account changes and sign-out
remain in UserMgr. Sign out ends the current browser login across apps.

The narrow signed application cookie carries a digest of the binding, temporary
form state, messages and the run refresh preference. Changed identities or grants
clear stale state and invalidate prior forms. Protected POSTs require the exact
application Origin and a single valid form token. Rechecks protect writes, long
queries, active jobs and streaming exports or files. Discard partial transfers on
failure. A completed operation cannot be undone by a later revocation.
See [recovery behavior](recovery.md).

There are no personal saved searches, annotations, collections or investigations to
migrate or provision. Each authorized reader sees the same legislative records.
The directory remembers list/grid mode only on a standalone browser. The protected
console stores no personal workspace in browser storage. If personal storage is added,
use verified UUID ownership and CFOR's provisioning history checks before enabling it.
Never infer ownership from display names or recreate missing historical data.

The home page lists at most eight recent runs for Admins. Completed bulk downloads
reuse their recorded final item counts. Active jobs and older runs without a final
breakdown use the live ledger. Request exact archive-wide totals through
**Archive Summary**. The module search runs in the browser.
Filtering, pagination, archive validation and streamed CSV exports use the existing
services. The visual components follow CFOR revision `80daf58` and IRS990 revision
`fdc55e0`. The Capitol panorama is original to LegiView.

## Verification

Run tests in clean disposable environments with no installation-specific `.env`
or source-service credentials. The ordinary suite requires no UserMgr client.
Install the reviewed client to enable protected tests. The encrypted interoperability
test additionally needs a matching UserMgr source tree and its server dependencies.
The reference tested here is UserMgr `cbc8611`.

```sh
python -B -m pytest -p no:cacheprovider -q
# In a disposable browser-test environment with Playwright and Chromium installed
LEGIVIEW_TEST_BROWSER=1 python -B -m pytest -q tests/test_console.py
```

Set `LEGIVIEW_CHROMIUM` to a headless Chromium executable if needed. Set
`LEGIVIEW_SCREENSHOTS` to a private output directory for visual review. Browser
requests are routed to a Flask test client with fixture data and no external network.

For Linux integration use a separate Python 3.14 test environment with the
dependencies from both projects (use LegiView's Gunicorn constraint in place of
the UserMgr server pin). The manager test app uses Werkzeug. Install OpenSSL
and Nginx with TLS and auth_request support. Set `USERMGR_NGINX_BIN` if needed.
Use an unprivileged account and the reviewed UserMgr tree with its proxy test helpers.

```sh
unset SSLKEYLOGFILE
export PYTHONPATH=/path/to/reviewed/UserMgr
LEGIVIEW_TEST_GATEWAY=1 python -B -m pytest -p no:cacheprovider -q \
  tests/test_access.py tests/test_usermgr_interop.py tests/test_linux_gateway.py
```

This exercises disposable encrypted accounts, registration, MFA, SSO, temporary
HTTPS origins and certificate, real Nginx and Gunicorn, cookie filtering, roles,
session changes, logout and outage. It uses temporary storage and loopback listeners,
without installing system units or changing the system trust store. The operational
tests use fixtures and simulated transfers. Never use a production database, key,
invitation, login or archive to run this suite.
