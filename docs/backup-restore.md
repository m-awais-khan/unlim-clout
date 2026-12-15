# Atomic backup restore

Implemented and validated on 18 October 2026.

## What changes

The old importer committed the catalog deletion, folders, files and parts separately, then wrote `settings.json`. A late failure could leave a partial catalog or credentials for the wrong channel.

The importer now validates the full archive before changing storage. It checks supported versions, any supplied catalog checksum, required record lists, types, unique IDs, active-name conflicts, parent/file references, folder cycles, timestamps, Bin metadata, part ordering, credentials and supported settings. An explicitly empty catalog is valid; a backup missing its record lists is rejected.

Catalog replacement, transfer-history removal and settings persistence share one SQLite transaction and one commit. Any pre-commit exception rolls back the entire replacement. Other connections keep seeing the prior committed data. Active local/Drive transfers and in-progress Telegram connection setup block restore. The restore uses the same lock as copy/Bin operations. Export reads a single database snapshot.

After a successful commit, the old Telegram client is detached and stopped, credentials are applied, and connection status is reset. Reconnection is separate from restore success; the existing UI starts it after receiving the successful response. A Telegram outage cannot undo or misreport a completed database restore. Saved credentials take precedence over old `.env` values, including after restarting the process. Saved bots use distinct session names, preventing accidental reuse of another bot's authorized Pyrogram session. No remote Telegram messages are deleted by restore.

Errors appear inside the restore confirmation dialog. After success, stale clipboard selections and item menus are cleared because restored records can reuse old IDs.

## Settings compatibility

`application_settings` is an additive SQLite table created at startup. Until settings are saved or restored, the existing `settings.json` remains the fallback. New settings saves and restores use SQLite as the authoritative store. The legacy JSON file is left untouched, and local settings omitted by the backup retain their current values. Worker URL and staging directory retain the previous import policy: local values are preserved.

Backups in formats 1.0 and 1.1 remain supported. Legacy archives without a checksum remain accepted but undergo structural validation. The existing checksum covers catalog data, not credentials; it detects corruption, not authenticity.

Older application binaries do not read SQLite settings. Use this updated version with the updated catalog; use a `.clout` export to transfer settings instead of expecting the legacy JSON file to stay synchronized. Successful restore intentionally replaces the current catalog; rollback protects failed restores, not undoing a successfully confirmed import.

## Verification

- 70 backend tests passed using temporary SQLite databases and mocked Telegram/Drive services.
- Failure injection: file-part inserts, initial settings insertion, settings updates and final commit all preserve the previous folders, files, parts, completed-job history, settings and in-memory credentials.
- A child process forcibly exits immediately before commit. The next connection recovers the previous catalog and settings. A separate fresh-process test reads the successfully restored catalog and credentials even with stale environment variables.
- Validation rejects 22 malformed archive variants without changing the previous state.
- Foreign-key enforcement, child-first folder archives, legacy parts without IDs, Bin round trips, legacy backup support, normal settings saves, isolated bot sessions and active-transfer rejection are covered.
- 13 frontend clipboard regression tests passed, and the frontend production build passed. SettingsModal lint completes with its pre-existing warnings.
- Browser verification used the disposable preview and `backend/tests/fixtures/invalid_restore.clout`: the checksum error appears inside the confirmation dialog; after cancelling and refreshing, sample files remain visible. Successful and mid-failure restores were tested through the isolated HTTP API.
- No real catalog was restored, no real Telegram/Drive operations were performed, and no desktop installer was rebuilt.

Run from the repository root:

```powershell
rtk proxy backend\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
rtk npm test --prefix frontend
rtk npm run build --prefix frontend
```
