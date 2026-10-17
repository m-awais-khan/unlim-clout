# Bin behavior and validation

## User behavior

- **Move to Bin** preserves file records, folder hierarchy, and Telegram messages. It does not require a Telegram connection.
- The **Bin** sidebar page supports individual and selected-item restore, permanent deletion, and Empty Bin.
- Permanent deletion requires an explicit confirmation. Deleting a folder permanently includes all its descendants, including descendants moved to the Bin earlier.
- A normal folder restore restores only items moved with that folder. Previously binned items remain binned until explicitly restored.
- Restore uses the original folder if it is active; otherwise it uses My Clout. A same-name conflict blocks restoration without overwriting either item. Rename or move the active conflicting item, then retry.
- Bin items still count toward storage. There is no automatic expiration or purge.
- Replacements preserve the previous item in the Bin. If its name conflicts with the new version, resolve that conflict before restoring it.
- Permanent deletion preserves Telegram messages referenced by other copies, including copies in the Bin. Remote deletion errors keep catalog records for retry. Remote deletion and SQLite are separate systems; a failure partway through a multi-message deletion cannot undo messages already deleted by Telegram.
- Affected transfers must finish or be cancelled before moving/deleting their items. A prepared download whose remote transfer is complete does not block Bin actions.

## Compatibility

Startup adds nullable `trashed_at` and `trash_batch_id` columns to existing SQLite catalogs. The additive migration is repeatable and existing records remain active.

Active folder browsing, uniqueness checks, rename, move, copy, upload destinations, downloads, and Drive operations exclude Bin entries. Backup format 1.1 includes Bin metadata; this version still imports older 1.0 backups without it. Use this version or later to restore a backup containing Bin data; older app versions do not understand the new fields. The pre-existing broader restore-atomicity issue remains a separate backlog item.

## Repeatable tests

From the repository root on Windows:

```powershell
rtk proxy backend\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
rtk npm run build --prefix frontend
rtk npm run lint --prefix frontend
```

The regression suite uses temporary SQLite files, a localhost HTTP server, mocked Telegram/Drive calls, and no developer `.env` loading. Existing runtime dependencies and Python's standard `unittest` are sufficient. Local loopback access must be allowed; Windows asyncio may hang while creating its socket pair in a network-restricted sandbox.

Coverage includes soft deletion, hierarchy and deletion batches, restore conflicts and fallback, explicit purge, shared messages, remote failure, active transfers, active and trashed API access, existing-schema migration, backup round trips, old backups, malformed Bin metadata, upload/download regression, Drive completion, and foreign-key-safe cleanup.

For an isolated browser preview:

```powershell
rtk proxy backend\.venv\Scripts\python.exe -u backend/tests/preview_bin.py
```

In a second terminal, set `VITE_API_BASE` to the printed `ISOLATED_API` URL and run the frontend dev server. The normal application continues to use `http://localhost:8000/api` when that variable is unset. The preview creates only disposable sample records and mocks Telegram deletion.

## Validation recorded on 17 October 2026

- All 31 automated backend regression tests pass.
- Frontend production build passes.
- Changed Bin, sidebar, and confirmation components pass targeted lint without warnings.
- Browser: navigation, individual restore, reappearance in My Clout, soft delete confirmation and persistence, bulk restore, empty state, and cancel of permanent-deletion confirmation verified against disposable data.
- Narrow-window table keeps readable filenames with horizontal scrolling.
- No real Telegram/Drive transfers or deletion, desktop installer rebuild, or production catalog migration was performed. Repository-wide pre-existing lint and Python deprecation warnings remain outside this change.
