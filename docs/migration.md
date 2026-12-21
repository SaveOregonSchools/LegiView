# Migrate an existing legislative archive

This checklist is for a coordinated change window after deployment approval.
Use [the installation guide](linux_nginx.md) for the service, secrets and
registration steps. Never apply the fresh-host storage setup over a live installation.

## 1. Record a baseline

- Record the deployed revision, service user, group and unit overrides, dependencies,
  permissions, archive readers, backups, schedules, every route to the old backend,
  public and internal listeners and existing network restrictions. Check the live
  UserMgr registry including pending invitations, the port map and active applications.
  Verify that `legiview` and `/legiview/` are free or already belong to this app.
  Preserve the independent LegiView Search registration, permissions and index.
- Reconcile the service environment and SQLite `app_settings` with the effective
  project root, database path, archive root, mount, ownership marker and ACLs.
  Check the schema history and immutable migration checksums. This change introduces
  no SQL migration. If the database predates schema 6, review the separate
  [scope upgrade](../README.md#v03-upgrade-note) before proceeding.
- Record run IDs, states, saved selections, counters and checkpoints. Record session
  counts, provenance and representative registered file paths, sizes and any existing
  hashes. Check free space. Keep this inventory and all configurations private.
- Build the candidate and test it in isolation on fixtures. Prepare the new private
  environment, proxy, socket, credentials, authorization checks and previous release
  offline. Keep a single archive and a single active writer.

## 2. Back up and prove recovery

1. Close incoming mutations and review active work. Request pause when appropriate
   and wait for transfers to quiesce. Do not cancel jobs to prepare for migration.
   Stop the old service, its socket if present and any independent writer schedules.
   Check that the writer has exited. Prevent socket reactivation.
2. Save a new private, versioned backup of the complete data directory, including
   SQLite sidecars, and the corresponding archive tree, including dotfiles,
   historical versions, ownership marker and existing ACLs. Use a verified snapshot
   or an offline copy to independent storage. Never use a destructive mirror or a
   copy of the main database file taken while writes are active.
3. Preserve the prior release, dependencies, private environment, service units,
   proxy includes, listener configuration and access policy. Record ownership and
   modes. Protect service keys separately. Follow
   [UserMgr backup and restore](https://github.com/SaveOregonSchools/UserMgr/blob/main/docs/operations.md#5-back-up-and-restore)
   for a consistent encrypted manager backup with its database key stored separately.
   Coordinate any manager maintenance with the owners of all protected apps.
4. Restore **into a separate isolated directory**. Verify the manifest, SQLite
   `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, migrations, settings,
   run ledger, sampled versions, marker and ACLs. Keep external source access
   disabled. Do not point a restored database containing saved absolute paths at
   live storage. Correct any mismatch before cutover.

## 3. Cut over with access closed

- Block the old LegiView path and any alternate ingress before issuing scoped
  cookies. Only after verifying the new boundary, keep old GET/HEAD bookmarks
  as redirects to the fixed protected origin, preserving path and query. Reject
  writes at old routes. Keep the existing host and network restrictions.
- Switch code and the virtual environment while keeping the effective storage paths,
  collection settings and OS identity. Move service settings into the private service
  environment. Retire any stale project `.env` outside the release after backing it
  up. Never replace an existing archive with an empty path. Require the existing
  database and marker before first startup. For migrated services, add
  `ExecStartPre=/usr/bin/test -s /absolute/path/to/database` and
  `ExecStartPre=/usr/bin/test -s /absolute/archive/.legiview-archive-root` in a
  private service drop-in using the verified effective paths.
- Follow [protected setup](linux_nginx.md). Merge only this app's manager settings.
  Coordinate the manager restart with a health and session check for existing apps.
  Start one protected service. Test the restricted listener before granting access.
  Register once, approve, and assign only explicitly approved test roles.
- Compare the original archive, metadata and run ledger. Active work interrupted at
  shutdown remains recoverable. In protected mode queued work is held for an
  authorized Admin to resume. Review the same IDs and frozen scope. Do not launch
  a new backfill or bulk download as a smoke test.
- Verify anonymous, unassigned, User and Admin behavior, direct backend denial,
  path-scoped cookies, role menu and account links, grants, static assets,
  document validation, filters, streamed CSV, safe old bookmarks, and all
  sibling app routes and access controls. Check the system log without copying
  credentials or user data to the repository. Reopen only intended access.
  Test revocation, outages and job changes on disposable data.

## 4. Roll back safely

If any access, data, recovery or sibling check fails, close both LegiView entry
points. Stop the service and socket and preserve the current state for diagnosis.
Restore the prior code, dependencies, unit and configuration as a coordinated
set. Keep the current consistent archive and database for a code-only rollback.
Do not serve a release lacking role checks to protected users. Keep ingress closed
until equivalent controls are verified or an explicitly authorized rollback to the
previous access model has been approved.

Remove only newly introduced mappings or listeners after checking for intervening
changes. Preserve other apps, grants, accounts and sessions. Do not roll back the
shared manager database for an application failure. If data recovery is actually
needed, separately preserve all newer changes and restore the matched, tested
database and archive set together under operator review. Reconcile new records,
verify integrity and repeat the baseline and access checks before reopening.
