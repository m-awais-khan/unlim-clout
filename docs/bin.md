# Bin behavior and validation

## User behavior

- **Move to Bin** preserves file records, folder hierarchy, and Telegram messages. It does not require a Telegram connection.
- The **Bin** sidebar page supports individual and selected-item restore, permanent deletion, and Empty Bin.
- Permanent deletion requires an explicit confirmation. Deleting a folder permanently includes all its descendants, including descendants moved to the Bin earlier.
- Removing Telegram data requires an existing initialized connection plus a fresh, bounded network check. A cached connected flag is insufficient. A failed preflight returns an offline/unavailable message and retains catalog records; explicit Bin deletion never starts a connection or queues a later retry.
- The UI blocks permanent deletion when the browser reports offline, including catalog-only removals. Move to Bin and Restore remain local/offline operations. The backend still supports offline catalog-only removal of empty folders/shared references where no remote deletion is needed. A deletion batch stops on connection/server failure or uncertain outcome; earlier confirmed successes are reported separately.
- A normal folder restore restores only items moved with that folder. Previously binned items remain binned until explicitly restored.
- Restore uses the original folder if it is active; otherwise it uses My Clout. A same-name conflict blocks restoration without overwriting either item. Rename or move the active conflicting item, then retry.
- Bin items still count toward storage. There is no automatic expiration or purge.
- Replacements preserve the previous item in the Bin. If its name conflicts with the new version, resolve that conflict before restoring it.
- Safe replacements now keep the original active until the entire replacement uploads and verifies, then publish and move the original to Bin in one transaction. See `safe-replacements.md`.
- Permanent deletion preserves Telegram messages referenced by other copies, including copies in the Bin. Remote deletion errors keep catalog records for retry. Remote deletion and SQLite are separate systems; a failure partway through a multi-message deletion cannot undo messages already deleted by Telegram.
- Affected transfers must finish or be cancelled before moving/deleting their items. A prepared download whose remote transfer is complete does not block Bin actions.

## Offline deletion and cancellation — 25 October 2026

The user reported that deleting after disconnecting internet locked Bin, then
deleted files automatically when connectivity returned. The old path trusted
`is_connected` and called Pyrogram's high-level deletion method, whose retry/wait
behavior could outlive the user's offline attempt.

- Browser `offline` events close stale confirmations, abort an active deletion
  batch and show **You're offline**. Already-offline confirmation dispatches no
  request. The `online` event updates the indicator only; it never resumes an
  operation. A fresh confirmation is required after reconnecting.
- Strict Telegram deletion uses a read-only Ping/peer preflight (5-second budget),
  checks that the same ready transport is still present, then invokes the raw
  deletion with `retries=0`, `sleep_threshold=0` and a 5-second RPC budget. It does
  not use the high-level deletion method's network retries.
- Failed/cancelled strict calls abort buffered writes and detach/close the failed
  Telegram client. The HTTP purge has a 12-second overall deadline, including time
  waiting for the Bin lock. Browser request disconnection cancels that task.
  Cancellation releases the lock and retains uncommitted catalog records.
- Frontend mutations have a 20-second HTTP limit; Bin reload has a 5-second limit.
  Busy state is always released in `finally`. Offline/network/server failure stops
  remaining batch items. Progress and failure text explain what is happening.

A deletion already received by Telegram cannot be recalled. If its acknowledgement
is lost, the app retains catalog records, reports the remote result as uncertain,
and performs no automatic retry. A partial batch cannot roll back earlier
confirmed remote deletions. This fix prevents pending offline attempts from
resuming; it cannot recover content permanently deleted before the fix.

Verification: **123 backend tests** (seven new offline/cancellation regressions)
and **42 frontend tests** (five new batch regressions), frontend build, targeted
lint, design detector and whitespace checks passed. Tests cover stale connected
state, preflight expiry, transport change, lost delete acknowledgement, request
deadline/lock release, expiry behind another request, real HTTP disconnect, batch
abort, no replay after reconnect, partial results and offline restore.

A disposable browser harness simulated `navigator.onLine`/offline events and
deliberately disabled all destructive RPCs. A mid-probe interruption showed the
warning, unlocked controls, cancelled exactly one probe, dispatched zero delete
RPCs and kept both test files. Simulated reconnection produced no extra requests;
an already-offline attempt also dispatched nothing. Physical internet/VPN loss
against real Telegram remains a manual retest, not a claimed live destructive
test. Evidence is under ignored `build/verification/2026-10-25/` (offline test log,
before/after browser reports and `offline-delete-fixed-app.json`), with screenshots
`bin-offline-cancelled.png` / `bin-offline-blocked.png` in this chat's visualization
folder.

The affected test app was stopped before the fix to discard old waits. A private
SQLite snapshot was saved locally. The updated app was restarted at
`http://127.0.0.1:65340/`, API port 65332; catalog/settings digests matched and its
existing test bot reconnected without any deletion request. The snapshot contains
saved credentials; never print, share or commit it.

Live acceptance on 25 October 2026 also passed A02-04: a unique real Telegram
upload and its only copy were both binned; purging the original left the sole
binned copy's part intact. That copy restored and downloaded with a matching
SHA-256. Read-only catalog checks before purge and before restore excluded any
other reference. Evidence is under ignored
`build/verification/2026-10-25/a02-04/63a85275/`. This is single-part binned-copy
protection; multipart/folder-tree and last-reference remote deletion remain
separate checks.

Controlled live A02-05 acceptance on 25 October 2026 passed two multipart
deletion orders (original first / original last): two unique real uploads,
three chunks each, and three copies of each. Six nonfinal purges made zero
remote deletion calls and preserved every chunk, including when only a binned
reference remained. Both sole survivors restored/downloaded with matching
hashes. Each final-reference purge made one acknowledged three-message delete;
direct Telegram queries confirmed all six chunks absent afterward. The isolated
harness used a 64 KiB process-local split threshold with unchanged production
operations; the normal 1,984 MiB boundary was not tested. Evidence:
`build/verification/2026-10-25/a02-05/live-a02-05-report.json` and phase reports.

## Selection

Bin rows support the same mouse selection gestures as My Clout: click a file or
folder row to select it, Ctrl-click (Cmd-click on macOS) to add/remove individual
rows, and Shift-click to select a contiguous range. The range anchor stays fixed
while extending or shrinking a range. Ctrl/Cmd+Shift adds a range to the selection.
Dragging a selection rectangle across rows also works, using the existing file
view's marquee behavior. Clicking empty Bin space clears the selection.

Only the **Select all** checkbox remains in the Name heading; individual rows
have no checkboxes. It shows a mixed state for partial selection. Enabled Bin
buttons and the top checkbox use the hand cursor; disabled controls use the
default cursor. Selected rows use the existing blue highlight. Focus a row and press
Enter or Space to select it. Restore/Delete controls do not toggle row selection;
deletion still requires confirmation, and cancelling keeps the selection.
Press **Delete** with selected Bin rows to open the same permanent-deletion
confirmation as Delete selected. It never deletes immediately. No selection,
held-key repeats, Ctrl/Cmd/Alt+Delete, text fields, action buttons and an already
open dialog do not start another deletion prompt. Select all followed by Delete
also opens confirmation for the complete selection.
Refresh and completed actions reset selection/anchor to prevent stale targets.

Up/Down moves focus and selects the adjacent row. Shift+Up/Down extends or shrinks
a range from the original anchor, including when reversing direction across it.
Keyboard selection continues from the focused mouse endpoint and scrolls
that row into view. Ctrl/Cmd+Shift adds to an existing selection. Arrow handling is
scoped to Bin; text fields, action buttons, dialogs and busy/loading states keep
their normal behavior. Focus and anchor reset when the list is refreshed.

Verified on 25 October 2026: all **37 frontend tests** passed, including fourteen
selection regressions; production frontend build, targeted lint, design detector
and whitespace checks passed. A disposable browser catalog with mocked Telegram
verified plain/Ctrl/Shift clicks, range shrinking, Select
all, keyboard activation, mouse dragging, blank-space clearing, deletion-dialog
cancellation and restoring exactly the three selected records. No real user
catalog or Telegram content was changed. This does not complete START-08's broader
data-safety tests or installed-desktop verification.

The arrow-key follow-up also verified repeated Shift+Down, Shift+Up shrinking,
reversal across the anchor, plain Down, first/last boundaries,
keyboard continuation after Shift-click and unchanged selection behind a delete
dialog. Evidence: `bin-keyboard-selection.png` in this chat's visualization folder
and local `build/verification/2026-10-25/bin-keyboard-report.json`.

The subsequent checkbox/cursor refinement verified that exactly one checkbox
remains, Select all selects/clears every row, partial selection shows a mixed
state, all 17 enabled Bin buttons and the remaining checkbox compute to the
pointer cursor, and disabled buttons compute to the default cursor. Row click,
Ctrl-click and Shift+Down selection passed with the simplified table. The same
37 frontend tests, targeted lint, design detector and whitespace check passed;
Vite compiled and served the updated JSX during browser verification. No new
installer was built. Evidence: `bin-header-checkbox.png` and local
`build/verification/2026-10-25/bin-header-checkbox-report.json`.

The Delete-key follow-up passed in the disposable browser: a mixed file/folder
selection opened the two-item confirmation; Select all opened the six-item
confirmation; no selection opened nothing; pressing Delete in the dialog did not
confirm it; Cancel retained the selection; Delete in Search edited text normally.
All six fixture records remained in Bin, and no permanent deletion was confirmed.
The existing 37 frontend tests, targeted lint, design detector and whitespace
check passed. Evidence: `bin-delete-key-confirmation.png` and local
`build/verification/2026-10-25/bin-delete-key-report.json`.

## Compatibility

Startup adds nullable `trashed_at` and `trash_batch_id` columns to existing SQLite catalogs. The additive migration is repeatable and existing records remain active.

Active folder browsing, uniqueness checks, rename, move, copy, upload destinations, downloads, and Drive operations exclude Bin entries. Backup format 1.1 includes Bin metadata; this version still imports older 1.0 backups without it. Use this version or later to restore a backup containing Bin data; older app versions do not understand the new fields. Catalog and settings restore is now atomic; see `backup-restore.md` for behaviour and validation.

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

- All 52 automated backend regression tests pass, including disconnected and uninitialized clients, offline folder preservation, retry after reconnecting, and unchanged best-effort upload cleanup.
- Frontend production build passes.
- Changed Bin, sidebar, and confirmation components pass targeted lint without warnings.
- Browser: navigation, individual restore, reappearance in My Clout, soft delete confirmation and persistence, bulk restore, empty state, and cancel of permanent-deletion confirmation verified against disposable data.
- The offline connection reminder and its Set up Telegram button were verified in the disposable browser preview; the button opens Settings. No browser warnings/errors were captured in this check. Actual offline deletion rejection and connected retry were verified through the API regression tests.
- Narrow-window table keeps readable filenames with horizontal scrolling.
- No real Telegram/Drive transfers or deletion, desktop installer rebuild, or production catalog migration was performed. Repository-wide pre-existing lint and Python deprecation warnings remain outside this change.
